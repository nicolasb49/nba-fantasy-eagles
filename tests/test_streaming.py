"""Small synthetic slates and point-in-time ESPN contract fixtures."""
from dataclasses import replace
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit
import unittest

from streaming.espn import NBA_TIME, Matchup, acquisition_budget, read_matchup
from streaming.optimizer import Day, Player, Problem, optimize
from streaming.planner import _events_by_player, build_report, matchup_days

NOW = datetime(2026, 12, 4, 10, tzinfo=NBA_TIME)


def slate(count):
    return tuple(Day((NOW + timedelta(days=d)).date(),
                     NOW + timedelta(days=d, hours=8), True, {}) for d in range(count))


def player(pid, values, *, status="FREEAGENT", slots=(0,), pos=1, locked=False,
           slot=0, protected=False, release=NOW):
    return Player(pid, f"Fixture {pid}", status, frozenset(slots), pos, slot if status == "ROSTER" else None,
                  protected, not locked, release,
                  {day.date: value for day, value in zip(slate(len(values)), values)}, {})


def matchup(**kwargs):
    base = Matchup(7, 46, 42, 48, 46,
                   {"acquisitionSettings": {"matchupAcquisitionLimit": 3 / 7,
                                            "matchupLimitPerScoringPeriod": True,
                                            "acquisitionLimit": -1}},
                   {}, 2, 19, 0, frozenset(), False)
    return replace(base, **kwargs)


class EspnTests(unittest.TestCase):
    def test_healthy_ir_blocks_moves_across_the_planning_window(self):
        roster = {1: {"lineupSlotId": 13, "playerPoolEntry": {"player": {"injuryStatus": "ACTIVE"}}}}
        days = matchup_days(matchup(roster=roster), [], NOW, {"lineupLocktimeType": "INDIVIDUAL_GAME"})
        self.assertTrue(days)
        self.assertFalse(any(day.can_move for day in days))

    def test_requests_exact_matchup_boundaries_and_usage(self):
        requests = []
        def schedule(number):
            return {"matchupPeriodId": number, "away": {"teamId": 2},
                    "home": {"teamId": 5, "rosterForCurrentScoringPeriod": {},
                             "pointsByScoringPeriod": {"42": 20, "46": 10}}}

        def get(url, headers):
            period = parse_qs(urlsplit(url).query).get("scoringPeriodId")
            if period:
                day = int(period[0])
                requests.append(day)
                return {"scoringPeriodId": day, "schedule": [schedule(7 if 42 <= day <= 48 else 8)]}
            return {
                "id": 99, "seasonId": 2027, "scoringPeriodId": 46, "schedule": [schedule(7)],
                "status": {"currentMatchupPeriod": 7, "firstScoringPeriod": 1,
                           "finalScoringPeriod": 167, "latestScoringPeriod": 46,
                           "transactionScoringPeriod": 46},
                "settings": matchup().settings,
                "transactions": [{"teamId": 5, "isPending": True,
                                  "items": [{"type": "ADD", "playerId": 42}]}],
                "teams": [{"id": 5, "isTransactionLocked": False,
                           "transactionCounter": {"acquisitions": 19,
                                                  "matchupAcquisitionTotals": {"7": 2}},
                           "roster": {"entries": []}}],
            }

        result = read_matchup(2027, 99, 5, NOW, get, {})
        self.assertEqual(requests, [41, 47, 48, 49])
        self.assertEqual((result.first_day, result.current_day, result.last_day), (42, 46, 48))
        self.assertEqual(result.pending_players, {42})
        self.assertEqual(acquisition_budget(result).remaining, 1)
        self.assertEqual(acquisition_budget(result).usable, 0)

        def empty_activity(url, headers):
            query = parse_qs(urlsplit(url).query)
            if query.get("view") == ["mTransactions2"]:
                self.assertEqual(query["scoringPeriodId"], ["46"])
                return {"id": 99, "seasonId": 2027, "scoringPeriodId": 46}
            response = get(url, headers)
            response.pop("transactions", None)
            return response

        result = read_matchup(2027, 99, 5, NOW, empty_activity, {})
        self.assertEqual(result.pending_players, frozenset())
        self.assertEqual(acquisition_budget(result).usable, 1)

    def test_short_and_long_matchups_and_season_cap(self):
        settings = {"acquisitionSettings": {**matchup().settings["acquisitionSettings"],
                                            "acquisitionLimit": 20}}
        short = acquisition_budget(matchup(first_day=43, settings=settings))
        self.assertEqual((short.matchup_limit, short.remaining), (3, 1))
        long = acquisition_budget(matchup(first_day=35, settings=settings))
        self.assertEqual((long.matchup_limit, long.remaining), (6, 1))

    def test_planning_limit_is_a_total_and_preserves_pending_and_season_caps(self):
        state = matchup(used=1, pending_adds=1)
        for limit in (2, 3, 4):
            budget = acquisition_budget(state, limit)
            self.assertEqual((budget.matchup_limit, budget.settings_limit), (limit, 3))
            self.assertEqual((budget.remaining, budget.usable), (limit - 1, limit - 2))
        capped = replace(state, settings={"acquisitionSettings": {
            **state.settings["acquisitionSettings"], "acquisitionLimit": 20}})
        self.assertEqual(acquisition_budget(capped, 4).usable, 0)

    def test_day_locks_keep_played_starter_and_stop_roster_moves(self):
        earlier = NOW - timedelta(hours=1)
        roster = {1: {"lineupSlotId": 0, "playerPoolEntry": {"player": {"proTeamId": 2}}},
                  2: {"lineupSlotId": 1, "playerPoolEntry": {"player": {"proTeamId": 5}}}}
        games = [{"tipoff": earlier, "home_id": 2, "away_id": 3}]
        dated = matchup_days(matchup(roster=roster), games, NOW,
                             {"lineupLocktimeType": "INDIVIDUAL_GAME"})
        self.assertFalse(dated[0].can_move)
        self.assertEqual(dated[0].frozen, {1: 0})
        self.assertTrue(dated[1].can_move)

    def test_daily_export_uses_only_unstarted_fixtures_and_current_nba_team(self):
        tip = NOW + timedelta(hours=4)
        games = [{"game_id": 9, "tipoff": tip, "status": "STATUS_SCHEDULED",
                  "home_id": 2, "away_id": 3}]
        rows = [{"game_id": 9, "tipoff": tip.isoformat(), "player_id": 1,
                 "nba_team_id": 2, "points": 30, "play_probability": .8}]
        self.assertEqual(_events_by_player(rows, slate(1), NOW, games, {1: 3}), ({}, {}))
        self.assertEqual(_events_by_player(rows, slate(1), tip, games, {1: 2}), ({}, {}))
        self.assertEqual(_events_by_player(rows, slate(1), NOW, games, {1: 2})[0][1][NOW.date()], 30)


class OptimizerTests(unittest.TestCase):
    def test_optimizes_sequence_and_reserves_acquisition_for_later(self):
        options = [player(1, [10, 10, 10], status="ROSTER"),
                   player(2, [25, 0, 0]), player(3, [0, 0, 35])]
        problem = Problem(tuple(options), slate(3), {0: 1}, 1, {})
        best = optimize(problem, 1)
        self.assertEqual([len(d["adds"]) for d in best["days"]], [0, 0, 1])
        self.assertEqual(best["points"], 55)
        self.assertEqual(optimize(problem, 1, first_day="now")["points"], 35)
        twice = optimize(problem, 2)
        self.assertEqual([p.id for day in twice["days"] for p in day["adds"]], [2, 3])
        self.assertEqual(twice["points"], 60)
        report = build_report(matchup(), problem, 2)
        self.assertEqual(report["plans"]["optimizer"]["incremental_points"], 25)
        self.assertEqual(report["plans"]["reserve"]["incremental_points"], 0)
        action = report["plans"]["optimizer"]["days"][-1]["actions"][0]
        self.assertEqual((action["player_id"], action["drop_player_id"]), (3, 1))
        self.assertEqual(report["plans"]["backup"]["incremental_points"], 0)
        self.assertFalse(report["transactions_executed"])

    def test_lineup_capacity_protection_and_bench_value(self):
        roster = [player(1, [32], status="ROSTER", slots=(0,), protected=True),
                  player(2, [26], status="ROSTER", slots=(1,), protected=True, slot=1),
                  player(3, [8], status="ROSTER", slots=(1,), slot=12)]
        problem = Problem(tuple([*roster, player(4, [24]), player(5, [45], slots=(1,))]),
                          slate(1), {0: 1, 1: 1}, 3, {})
        best = optimize(problem, 1)
        self.assertEqual(best["points"], 77)
        self.assertEqual([p.id for p in best["days"][0]["adds"]], [5])
        self.assertEqual([p.id for p in best["days"][0]["drops"]], [3])

    def test_locks_waiver_cutoffs_and_position_caps(self):
        ir_center = player(1, [40, 40], status="ROSTER", slot=13, pos=5, protected=True)
        guard = player(2, [9, 9], status="ROSTER", locked=True)
        later_waiver = player(3, [60, 32], status="WAIVERS", release=slate(2)[0].deadline)
        center = player(4, [90, 90], pos=5)
        ir_only = Problem((ir_center, guard, later_waiver, center), slate(2), {0: 1}, 1, {5: 1})
        self.assertEqual(optimize(ir_only, 1)["points"], 99)
        active_center = player(5, [0, 0], status="ROSTER", slot=12, pos=5, protected=True)
        problem = replace(ir_only, players=(*ir_only.players, active_center), roster_limit=2)
        self.assertEqual(optimize(problem, 1)["points"], 18)
        contingent = optimize(problem, 1, allow_waivers=True)
        self.assertEqual(contingent["points"], 41)
        self.assertEqual(contingent["days"][0]["adds"], [])
        self.assertEqual([p.id for p in contingent["days"][1]["adds"]], [3])

    def test_matches_exhaustive_reference_on_small_multiday_slates(self):
        values = [(12, 9, 10), (28, 4, 0), (0, 23, 8), (0, 8, 35)]
        days = slate(3)
        problem = Problem(tuple(player(i, v, status="ROSTER" if i == 0 else "FREEAGENT")
                                for i, v in enumerate(values)), days, {0: 1}, 1, {})

        def search(day, current, used, remaining):
            if day == len(days):
                return 0
            limit = values[current][day] + search(day + 1, current, used, remaining)
            if remaining:
                for candidate in set(range(1, len(values))) - used:
                    limit = max(limit, values[candidate][day] + search(
                        day + 1, candidate, used | {candidate}, remaining - 1))
            return limit

        for budget in (0, 1, 2, 3):
            self.assertEqual(optimize(problem, budget)["points"], search(0, 0, set(), budget))
