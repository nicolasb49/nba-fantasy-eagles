"""Trade value, bidirectional lineup fit and roster feasibility tests."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest

import numpy as np
import pandas as pd

from streaming.espn import NBA_TIME
from trades.__main__ import _rules
from trades.analyzer import Analyzer, TradeError
from trades.valuation import Form, estimate_form, form_signal, player_projection, replacement_values

NOW = datetime(2026, 12, 4, 12, tzinfo=NBA_TIME)
DAYS = [(NOW.date() + timedelta(days=offset)).isoformat() for offset in range(3)]


def asset(pid, owner, pts, slot=0, position=1, **overrides):
    points = dict(zip(DAYS, pts))
    return {
        "player_id": pid, "name": f"Player {pid}", "nba_team_id": 1, "owner": owner,
        "status": "ROSTER" if owner else "FREEAGENT", "lineup_slot": slot if owner else None,
        "slots": [4 if position == 5 else 0], "default_position": position, "droppable": True,
        "locked": False, "injury_status": "ACTIVE", "forecast_quality": "Established",
        "short": dict(list(points.items())[:2]), "long": points, "risk": .2,
        "long_points": sum(pts), "short_games": 2, "long_games": len(pts),
        "healthy_role_rate": (sum(pts) / len(pts)), "espn_percent_owned": 50.,
        "long_above_replacement": sum(pts), "trade_value": 100.,
        "signal": "In line with recent production", **overrides,
    }


def setup(players, capacity=2, caps=None, **rules):
    teams = {tid: {"name": f"Team {tid}", "roster": [p["player_id"] for p in players if p["owner"] == tid],
                   "locked": False, "at_trade_limit": False, "season_adds_possible": True} for tid in (1, 2)}
    return Analyzer({"players": {p["player_id"]: p for p in players}, "teams": teams,
                     "window": {"dates": DAYS, "short_days": 2},
                     "rules": {"active_capacity": capacity, "position_caps": caps or {},
                               "starters": {0: 1, 4: 1}, "deadline_passed": False, **rules}})


class ValuationTests(unittest.TestCase):
    def test_form_separates_play_rate_and_quiet_scoring_from_role_drop(self):
        points = np.array([30.] * 20 + [20.] * 5)
        form = estimate_form(points, np.full(25, 30.), np.ones(25, dtype=bool))
        self.assertEqual(form_signal(form, "ACTIVE"), "Buy-low candidate")
        self.assertEqual(form_signal(replace(form, recent_minutes=18), "ACTIVE"),
                         "Below long-run projection")
        self.assertEqual(form_signal(form, "OUT"), "Injury-dependent value")
        points[-5:] = 50.
        peak = estimate_form(points, np.full(25, 30.), np.ones(25, dtype=bool))
        self.assertEqual(form_signal(peak, "ACTIVE"), "Sell-high candidate")
        self.assertIsNone(estimate_form(np.zeros(4), np.zeros(4), np.zeros(4, dtype=bool)))

    def test_review_excludes_games_and_ir_access_is_symmetric(self):
        form = Form(25., 20., .8, 24., 25., 25., .2, 20, 18)
        games = [(gid, (NOW + timedelta(days=offset, hours=3)).date(),
                  (NOW + timedelta(days=offset, hours=3)).isoformat())
                 for gid, offset in enumerate((0, 1, 2, 14), 1)]
        mock = SimpleNamespace(season=2027, form=lambda *args: form, future={
            (2027, 1): pd.DataFrame(games, columns=["game_id", "day", "tipoff"])})
        row = asset(1, 1, [1, 1, 1], slot=13, injury_status="DAY_TO_DAY")
        p = player_projection(row, mock, NOW.date(), NOW + timedelta(hours=24),
                              {(1, 1): (36., .8), (1, 2): (8., .4), (1, 3): (21., .75)})
        self.assertNotIn(DAYS[0], p["short"])
        self.assertEqual(p["short"][DAYS[1]], 0.)
        self.assertEqual(p["short"][DAYS[2]], 21.)
        self.assertEqual(p["activation_date"], DAYS[2])
        self.assertAlmostEqual(sum(p["long"].values()), 39.)

    def test_replacement_is_from_current_free_agents_and_trade_index_prices_role(self):
        values = {1: asset(1, None, [15, 15, 15]),
                  2: asset(2, 1, [30, 30, 30], espn_percent_owned=99.),
                  3: asset(3, None, [18, 18, 18], status="WAIVERS"),
                  4: asset(4, None, [50, 50, 50], injury_status="OUT")}
        overall, by_role = replacement_values(values)
        self.assertEqual(overall, 15)
        self.assertEqual(by_role[1], 15)
        self.assertEqual(values[2]["long_above_replacement"], 45)
        self.assertAlmostEqual(values[2]["trade_value"], 26 * 15 + .6 * 39, places=2)

    def test_config_uses_actual_review_clock_and_active_slot_cap(self):
        date = NOW.astimezone(timezone.utc) + timedelta(days=3)
        settings = {"tradeSettings": {"deadlineDate": int(date.timestamp() * 1000), "revisionHours": 24, "max": -1},
                    "scoringSettings": {"scoringType": "H2H_POINTS"},
                    "rosterSettings": {"lineupSlotCounts": {"0": 1, "4": 1, "12": 1, "13": 2},
                                       "positionLimits": {"5": 1, "1": -1}}}
        computed = _rules(settings, NOW)
        self.assertEqual(computed["active_capacity"], 3)
        self.assertEqual(computed["position_caps"], {5: 1})
        self.assertEqual(datetime.fromisoformat(computed["earliest_effective"]), NOW + timedelta(days=1))


class AnalyzerTests(unittest.TestCase):
    def test_one_for_one_fills_slots_for_both_sides(self):
        analyzer = setup([asset(1, 1, [24] * 3), asset(2, 1, [19] * 3),
                          asset(3, 2, [22] * 3, position=5), asset(4, 2, [17] * 3, position=5)])
        result = analyzer.evaluate(1, 2, [2], [4])
        self.assertEqual(result["own"]["gain"], {"short": 34., "long": 51.})
        self.assertEqual(result["other"]["gain"], {"short": 38., "long": 57.})
        self.assertEqual(result["own"]["after"]["long_starts"], 6)
        self.assertEqual(result["own"]["after"]["open_slots"].get("C", 0), 0)

    def test_uneven_package_applies_positional_cuts_and_prices_conditional_replacements(self):
        analyzer = setup([
            asset(1, 1, [25] * 3), asset(2, 1, [20] * 3), asset(5, 1, [9] * 3, position=5),
            asset(3, 2, [24] * 3, position=5), asset(4, 2, [3] * 3),
            asset(6, 2, [16] * 3, droppable=False), asset(7, None, [18] * 3),
            asset(8, None, [50] * 3, position=5, status="WAIVERS")],
            capacity=3, caps={5: 1})
        result = analyzer.evaluate(1, 2, [1, 2], [3])
        self.assertEqual(result["own"]["cuts"], [5])
        self.assertEqual(result["other"]["cuts"], [4])
        self.assertEqual(result["own"]["pickups"], [7])
        self.assertEqual(result["own"]["gain_with_pickups"]["long"] - result["own"]["gain"]["long"], 54)

    def test_held_ir_roster_can_activate_without_phantom_trade_bonus(self):
        analyzer = setup([
            asset(1, 1, [10, 10, 10]), asset(3, 1, [0, 35, 35], slot=13, activation_date=DAYS[1]),
            asset(2, 2, [0, 35, 35], slot=13, activation_date=DAYS[1]), asset(4, 2, [10, 10, 10]),
        ], capacity=1)
        baseline = analyzer.lineup(analyzer.active(1), analyzer.reserve(1))
        self.assertEqual(baseline["long"], 80)
        self.assertEqual(baseline["modeled_ir_activations"],
                         [{"player_id": 3, "date": DAYS[1], "cut": 1}])
        result = analyzer.evaluate(1, 2, [3], [2])
        self.assertEqual(result["own"]["gain"]["long"], -10)
        self.assertEqual(result["other"]["gain"]["long"], -10)

    def test_locks_and_deadline_exclude_illegal_packages(self):
        players = [asset(1, 1, [20] * 3, locked=True), asset(2, 2, [20] * 3)]
        with self.assertRaisesRegex(TradeError, "locked"):
            setup(players).evaluate(1, 2, [1], [2])
        with self.assertRaisesRegex(TradeError, "deadline"):
            setup(players, deadline_passed=True).evaluate(1, 2, [1], [2])

    def test_out_from_ir_has_a_no_return_stress_case(self):
        players = [asset(1, 1, [10, 10, 10]), asset(2, 2, [20, 20, 20]),
                   asset(3, 2, [0, 35, 35], slot=13, injury_status="OUT",
                         activation_date=DAYS[1], risk=.35)]
        result = setup(players).evaluate(1, 2, [1], [3])["own"]
        self.assertEqual(result["gain"]["long"], 40.)
        self.assertEqual(result["stress_gain"]["long"], -33.4)

    def test_market_balance_filters_a_lopsided_package_before_projecting_it(self):
        players = [asset(1, 1, [30] * 3, trade_value=400.),
                   asset(2, 1, [15] * 3, trade_value=10.),
                   asset(3, 2, [19] * 3, position=5, trade_value=100.),
                   asset(4, 2, [14] * 3, position=5, trade_value=10.)]
        records, evaluated = setup(players).suggest(1)
        self.assertLess(evaluated, 9)
        self.assertTrue(records)
        self.assertEqual(records[0]["own"]["sends"], [2])
        self.assertEqual(records[0]["own"]["receives"], [4])
