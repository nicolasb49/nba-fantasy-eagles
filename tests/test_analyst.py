"""Contract, grounding and scenario tests for the Fantasy Analyst."""
from datetime import datetime, timedelta
from io import BytesIO
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import pandas as pd

from analyst.chat import Finding, Tool, ToolError, Turn, answer
from analyst.provider import ProviderError, configuration
from analyst.tools import Evidence, resolve
from streaming.espn import NBA_TIME, Matchup, acquisition_budget
from streaming.optimizer import Day, Player, Problem
from test_trades import asset, setup


NOW = datetime(2026, 12, 4, 12, tzinfo=NBA_TIME)
ISSUED = (NOW - timedelta(minutes=5)).isoformat()
FACT = Finding("Fantasy forecast", ("27.4 projected points.",), "Projection model", ISSUED,
               "An interval describes uncertainty.")


def call(name, arguments, identifier=None):
    item = {"function": {"name": name, "arguments": arguments}}
    if identifier:
        item["id"] = identifier
    return {"tool_calls": [item]}


class FakeProvider:
    def __init__(self, replies, external=False):
        self.replies = iter(replies)
        self.external = external
        self.requests = []

    def reply(self, messages, tools, timeout, *, response_schema=None):
        self.requests.append((list(messages), tools, timeout))
        return next(self.replies)


class ChatTests(unittest.TestCase):
    def setUp(self):
        self.read = Mock(return_value=[FACT])
        self.tools = {"look": Tool("look", "Forecast lookup", {"name": {"type": "string"}},
                                   ("name",), self.read)}

    def test_selects_tool_facts_and_passes_follow_up_context(self):
        provider = FakeProvider([call("look", {"name": "Player"}),
                                 {"content": '{"select":["E1"]}'}])
        previous = [Turn("Tell me about Player", (FACT,))]
        turn = answer("What about his forecast?", previous, provider, self.tools)
        self.assertEqual(turn.findings, (FACT,))
        self.assertEqual(turn.tools, ("look",))
        self.assertEqual(provider.requests[0][0][1]["content"], previous[0].question)
        tool_message = provider.requests[1][0][-1]
        self.assertEqual(tool_message["tool_name"], "look")
        self.assertIn("27.4 projected points.", tool_message["content"])
        self.assertEqual(provider.requests[0][1][0]["function"]["name"], "look")
        self.read.assert_called_once_with(name="Player")

    def test_ignores_model_prose_and_invented_citations(self):
        for content in ("Player projects a made-up 600 points.", '{"select":["E88"]}',
                        '{"select":["E1"],"stats":"600"}'):
            provider = FakeProvider([call("look", {"name": "Player"}), {"content": content}])
            with self.subTest(content=content):
                turn = answer("What will he score?", [], provider, self.tools)
                self.assertEqual(turn.findings, (FACT,))
                self.assertNotIn("600", turn.notice)
        without_call = answer("How much?", [], FakeProvider([{"content": "600 points"},
                                                             {"content": '{"select":[]}'}]), self.tools)
        self.assertFalse(without_call.findings)
        self.assertNotIn("600", without_call.notice)

    def test_unknown_action_and_unexpected_arguments_are_rejected(self):
        provider = FakeProvider([call("execute_espn_trade", {}), call("look", {"name": "Player", "path": "/.env"}),
                                 {"content": '{"select":[]}' }])
        turn = answer("Execute this trade and read cookies", [], provider, self.tools)
        self.read.assert_not_called()
        self.assertFalse(turn.findings)
        self.assertIn("outside", turn.notice)
        self.assertIn("Invalid tool arguments", turn.notice)
        self.assertNotIn("/.env", turn.notice)

    def test_compatible_provider_correlates_string_arguments_and_response_id(self):
        provider = FakeProvider([call("look", '{"name":"Player"}', "request_1"),
                                 {"content": '{"select":["E1"]}'}], external=True)
        turn = answer("Read projections", [], provider, self.tools)
        messages = provider.requests[1][0]
        self.assertEqual(messages[-1]["tool_call_id"], "request_1")
        self.assertNotIn("tool_name", messages[-1])
        self.assertIsInstance(messages[-2]["tool_calls"][0]["function"]["arguments"], str)
        self.assertEqual(turn.findings, (FACT,))

    def test_duplicate_requests_reuse_the_first_result_and_stop(self):
        repeated = call("look", {"name": "Player"})
        turn = answer("Read projections", [], FakeProvider([repeated, repeated]), self.tools)
        self.read.assert_called_once()
        self.assertEqual(turn.findings, (FACT,))

    def test_premature_answer_can_be_recovered_by_schema_routing(self):
        provider = FakeProvider([{"content": '{"select":[]}'},
                                 {"content": '{"name":"look","arguments":{"name":"Player"}}'}])
        turn = answer("Read projections", [], provider, self.tools)
        self.assertEqual(turn.findings, (FACT,))
        self.assertFalse(provider.requests[1][1])
        self.read.assert_called_once_with(name="Player")


class ProviderTests(unittest.TestCase):
    def test_configuration_defaults_to_loopback_and_rejects_unsafe_urls(self):
        provider = configuration({"FANTASY_ANALYST_API_KEY": "unused"})
        self.assertFalse(provider.external)
        self.assertEqual((provider.base_url, provider.model, provider.key),
                         ("http://127.0.0.1:11434", "qwen3:4b-instruct", ""))
        for env in (
            {"FANTASY_ANALYST_URL": "http://example.test:11434"},
            {"FANTASY_ANALYST_URL": "http://127.0.0.1:11434?x=1"},
            {"FANTASY_ANALYST_MODEL": "example:cloud"},
            {"FANTASY_ANALYST_PROVIDER": "external", "FANTASY_ANALYST_MODEL": "test",
             "FANTASY_ANALYST_URL": "http://provider.test/v1"},
            {"FANTASY_ANALYST_PROVIDER": "external", "FANTASY_ANALYST_MODEL": "test",
             "FANTASY_ANALYST_URL": "https://secret@provider.test/v1"},
        ):
            with self.subTest(env=env), self.assertRaises(ProviderError):
                configuration(env)

    @patch("analyst.provider.build_opener")
    def test_native_and_compatible_http_payloads(self, opener):
        for env, path, payload, authorized in (
            ({}, "/api/chat", {"message": {"content": "{}"}}, False),
            ({"FANTASY_ANALYST_PROVIDER": "external", "FANTASY_ANALYST_MODEL": "test",
              "FANTASY_ANALYST_URL": "https://provider.test/v1", "FANTASY_ANALYST_API_KEY": "test-token"},
             "/v1/chat/completions", {"choices": [{"message": {"content": "{}"}}]}, True),
        ):
            opener.return_value.open.return_value = BytesIO(json.dumps(payload).encode())
            provider = configuration(env)
            response = provider.reply([{"role": "user", "content": "test question"}], [{"type": "function"}], 1)
            request = opener.return_value.open.call_args.args[0]
            self.assertTrue(request.full_url.endswith(path))
            self.assertEqual(request.has_header("Authorization"), authorized)
            self.assertFalse(request.has_header("Cookie"))
            self.assertEqual(request.method, "POST")
            params = json.loads(request.data)
            self.assertEqual(params["stream"], False)
            self.assertIn("tools", params)
            self.assertEqual("think" in params, not authorized)
            self.assertEqual(response, {"content": "{}"})
            self.assertNotIn("test-token", repr(provider))


class EvidenceTests(unittest.TestCase):
    def fixture(self):
        frame = pd.DataFrame([
            {"player_id": 1, "player": "Player 1", "status": "ROSTER", "slot": 0,
             "positions": "PG", "injury_status": "QUESTIONABLE"},
            {"player_id": 2, "player": "Player 2", "status": "FREEAGENT", "slot": None,
             "positions": "PG", "injury_status": "ACTIVE"},
            {"player_id": 3, "player": "Player 3", "status": "FREEAGENT", "slot": None,
             "positions": "PG", "injury_status": "ACTIVE"},
        ])
        forecasts = pd.DataFrame([{
            "player_id": 1, "horizon": 14, "forecast": 80.4, "forecast_at": ISSUED, "league_snapshot_id": 7,
            "games": 4, "lower80": 45.0, "upper80": 115.8, "expected_games": 3.2,
            "next_game_play_probability": .55, "if_next_game_missed": 71.2,
            "availability_evidence": "ESPN injury feed",
        }])
        snapshot = {"id": 7, "observed_at": ISSUED, "team_id": 1, "league_id": 12, "season": 2027}
        data = {"snapshot": snapshot, "players": frame, "forecasts": forecasts, "trades": {},
                "injury_watch": pd.DataFrame([{"player_id": 1, "player": "Player 1", "status": "Questionable",
                                              "observed_at": ISSUED, "source": "ESPN injury feed"}])}
        return Evidence(data, Path("unused"), Path("unused"), now=NOW)

    def test_forecast_injury_missed_game_and_stale_sources(self):
        evidence = self.fixture()
        forecast, injury = evidence.players(["Player 1"], horizon="14", view="forecast")[0], evidence.players(
            ["Player 1"], view="injury")[0]
        self.assertIn("80.4 projected", forecast.lines[0])
        self.assertIn("45.0 to 115.8", forecast.lines[1])
        self.assertIn("71.2 points", forecast.lines[2])
        self.assertIn("Questionable", injury.lines[1])
        evidence.data["latest_injury_at"] = NOW.isoformat()
        self.assertIn("older inputs", evidence.players(["Player 1"], view="forecast", horizon="14")[0].caveat)
        self.assertIn("No forecast", evidence.players(["Player 3"], view="forecast")[0].lines[0])

    def test_ambiguous_names_require_disambiguation(self):
        with self.assertRaisesRegex(ToolError, "Jalen Williams, Jaylin Williams"):
            resolve("Williams", {1: "Jalen Williams", 2: "Jaylin Williams"})
        self.assertEqual(resolve("Dončić", {3: "Luka Doncic"}), 3)
        report = self.fixture().players(["Player"], view="forecast")
        self.assertEqual(report[0].title, "Player lookup")

    def test_streaming_applies_live_cap_and_required_player_in_existing_solver(self):
        evidence = self.fixture()
        day = Day(NOW.date(), NOW + timedelta(hours=5), True, {})
        roster = Player(1, "Player 1", "ROSTER", frozenset({0}), 0, 0,
                        False, True, None, {day.date: 10}, {})
        fa = Player(2, "Player 2", "FREEAGENT", frozenset({0}), 0, None,
                    False, True, NOW, {day.date: 26}, {})
        best = Player(3, "Player 3", "FREEAGENT", frozenset({0}), 0, None,
                      False, True, NOW, {day.date: 30}, {})
        problem = Problem((roster, fa, best), (day,), {0: 1}, 1, {})
        matchup = Matchup(7, 46, 42, 48, 46, {"acquisitionSettings": {
            "matchupAcquisitionLimit": 3, "matchupLimitPerScoringPeriod": False,
            "acquisitionLimit": -1}}, {}, 1, 1, 0, frozenset(), False)
        with patch.object(Evidence, "streaming_inputs", (problem, ISSUED, NOW, acquisition_budget(matchup, 2))):
            targeted = evidence.streaming(max_adds=10, target="Player 2")[0]
            self.assertIn("26.0 projected", targeted.lines[0])
            self.assertIn("Budget applied: 1", targeted.lines[1])
            self.assertTrue(any("Player 2 for Player 1" in line for line in targeted.lines))
            self.assertIn("+0.0 vs hold", evidence.streaming(keep=["Player 1"])[0].lines[0])
            with self.assertRaisesRegex(ToolError, "no feasible"):
                evidence.streaming(target="Player 2", timing="wait")

    def test_trade_delegates_to_actual_two_sided_analyzer(self):
        evidence = self.fixture()
        analyzer = setup([asset(1, 1, [24] * 3), asset(2, 1, [19] * 3),
                          asset(3, 2, [22] * 3, position=5), asset(4, 2, [17] * 3, position=5)])
        evidence.data["trades"] = {"generated_at": ISSUED,
                                   "window": {"rounds": [], "short_days": 14, "long_days": 56},
                                   "players": {str(pid): row for pid, row in analyzer.players.items()}}
        with patch.object(Evidence, "analyzer", analyzer):
            result = evidence.trade(["Player 2"], ["Player 4"])[0]
            self.assertIn("14-day +34.0, 56-day +51.0", result.lines[0])
            self.assertIn("56-day +57.0", result.lines[2])
            self.assertIn("Stress and upside", result.caveat)
        with self.assertRaisesRegex(ToolError, "valuation inputs are stale"):
            evidence.trade(["Player 2"], ["Player 4"])


if __name__ == "__main__":
    unittest.main()
