"""Contract and counterexample tests for head-to-head forecasting."""
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
import unittest

import numpy as np

from matchup.espn import (ScoringWindow, banked_points, next_window, remaining_game_fractions,
                          scoring_rules)
from foundation import store
from matchup.simulation import (GameProjection, Profile, historical_profiles, lineup_total,
                                outcome, scoreboard_replay, simulation_draws)
from streaming.espn import NBA_TIME
from streaming.optimizer import Day, Player, Problem, WinTarget, optimize

NOW = datetime(2026, 12, 4, 10, tzinfo=NBA_TIME)


def pairing(number, home=5, away=7, **kwargs):
    return {"matchupPeriodId": number, "home": {"teamId": home, "rosterForCurrentScoringPeriod": {}, **kwargs},
            "away": {"teamId": away}}


class MatchupSourceTests(unittest.TestCase):
    def test_live_zero_and_home_tiebreak_use_the_configured_rule(self):
        league = {
            "scoringSettings": {"scoringType": "H2H_POINTS", "homeTeamBonus": 0,
                                "matchupTieRule": "HOME",
                                "scoringItems": [{"points": .4}, {"points": -.6}]},
            "scheduleSettings": {"matchupPeriodCount": 19},
        }
        pair = pairing(7, totalPoints=12, totalPointsLive=0)
        self.assertEqual(banked_points(pair, 5), 0)
        quantum, tiebreak = scoring_rules(league, ScoringWindow(7, 42, 48, pair), 5)
        self.assertAlmostEqual(quantum, .2)
        self.assertEqual(tiebreak, 1)
        self.assertEqual(scoring_rules(league, ScoringWindow(7, 42, 48, pair), 7)[1], -1)

    def test_next_pairing_uses_espn_scoring_periods(self):
        next_pair = pairing(8, away=10)
        state = SimpleNamespace(last_day=48, final_scoring_day=100, schedule=(next_pair,))
        requested = []

        def get(url, headers):
            period = int(parse_qs(urlsplit(url).query)["scoringPeriodId"][0])
            requested.append(period)
            return {"scoringPeriodId": period, "schedule": [pairing(8 if period < 56 else 9)]}

        result = next_window(state, 2027, 99, 5, get, {})
        self.assertEqual((result.number, result.start, result.end), (8, 49, 55))
        self.assertEqual(requested, list(range(49, 57)))
        self.assertEqual(result.pairing["away"]["teamId"], 10)

    def test_live_clock_counts_only_remaining_regulation_and_overtime(self):
        games = [{"game_id": 1, "tipoff": NOW - timedelta(hours=1), "final": False},
                 {"game_id": 2, "tipoff": NOW - timedelta(hours=3), "final": False},
                 {"game_id": 3, "tipoff": NOW - timedelta(hours=4), "final": True}]

        def get(url):
            events = [{"id": gid, "competitions": [{"status": {
                "clock": clock, "period": period, "type": {"state": "in"}}}]}
                for gid, clock, period in ((1, 360, 3), (2, 120, 5))]
            return {"events": events}

        fractions = remaining_game_fractions(games, NOW, get)
        self.assertAlmostEqual(fractions[1], .375)
        self.assertAlmostEqual(fractions[2], 120 / 2880)
        self.assertNotIn(3, fractions)


class SimulationTests(unittest.TestCase):
    def test_historical_profile_excludes_future_boxes_and_applies_league_weights(self):
        rules = {"scoringType": "H2H_POINTS", "scoringItems": [{"statId": 0, "points": 2}]}
        with TemporaryDirectory() as directory:
            path = Path(directory) / "history.sqlite"
            db = store.connect(path)
            self.addCleanup(db.close)
            days = range(-8, 2)
            games = [(i, 2027, (NOW + timedelta(days=offset)).isoformat(), 1, "A", 2, "B",
                      "STATUS_FINAL", 1) for i, offset in enumerate(days, 1)]
            store.save_schedule(db, 2027, games)
            for i, offset in enumerate(days, 1):
                stats = [30, 20 if offset < 0 else 90, *([0] * 15)]
                store.save_box(db, i, ([(i, 1, "Fixture", 1, 1, 0, *stats)], []))
            profiles, evaluation = historical_profiles(path, 2027, NOW, rules)
        self.assertEqual(profiles[1].mean, 40)
        self.assertEqual(evaluation["test_played_games"], 3)

    def test_scenarios_are_reproducible_share_starts_and_respect_absence(self):
        day = NOW.date()
        games = {(day, 1): GameProjection(1, "Available", 2, day, 3, 24., .75),
                 (day, 2): GameProjection(2, "Out", 2, day, 3, 0., 0.)}
        profiles = {1: Profile(32, 12)}
        one = simulation_draws(games, profiles, .5, 12000, seed=18)
        two = simulation_draws(games, profiles, .5, 12000, seed=18)
        np.testing.assert_array_equal(one[day, 1], two[day, 1])
        np.testing.assert_array_equal(one[day, 2], 0.)
        np.testing.assert_array_equal(lineup_total(one, [(day, 1), (day, 1)], 12000), one[day, 1])
        np.testing.assert_allclose(one[day, 1] / .5, np.rint(one[day, 1] / .5))
        self.assertAlmostEqual(float(np.mean(one[day, 1])), 24, delta=1.)

    def test_outcome_has_ties_and_accounts_for_points_already_scored(self):
        own = 537 + np.array([4, 5, 6])
        opp = 531 + np.array([11, 11, 11])
        self.assertAlmostEqual(outcome(own, opp)["win"], 1 / 3)
        self.assertAlmostEqual(outcome(own, opp)["tie"], 1 / 3)
        self.assertAlmostEqual(outcome(own, opp, tie_winner=1)["win"], 2 / 3)

    def test_scoreboard_replay_only_uses_earlier_rounds(self):
        schedule = []
        for week in range(1, 5):
            for _ in range(5):
                h = dict.fromkeys(map(str, range(1, 8)), 20.)
                a = dict.fromkeys(map(str, range(1, 8)), 10.)
                schedule.append({"matchupPeriodId": week, "winner": "HOME",
                                 "home": {"pointsByScoringPeriod": h},
                                 "away": {"pointsByScoringPeriod": a}})
        self.assertEqual(scoreboard_replay(schedule, 3)["matches"], 0)
        self.assertEqual(scoreboard_replay(schedule, 4)["matches"], 5)
        result = scoreboard_replay(schedule, 5)
        self.assertLess(result["brier"], .01)
        self.assertEqual(result["leader_brier"], 0.)
        self.assertEqual(result["even_brier"], .25)


class WinOptimizationTests(unittest.TestCase):
    def test_lower_expected_points_can_have_more_scenario_wins(self):
        day = Day(NOW.date(), NOW + timedelta(hours=6), True, {})
        players = tuple(Player(pid, label, status, frozenset({0}), 1, 0 if pid == 1 else None,
                               False, True, NOW, {day.date: mean}, {})
                        for pid, label, status, mean in [
                            (1, "Bench player", "ROSTER", 2.),
                            (2, "Higher floor", "FREEAGENT", 12.),
                            (3, "Higher ceiling", "FREEAGENT", 10.)])
        problem = Problem(players, (day,), {0: 1}, 1, {})
        target = WinTarget(np.full(4, 16.), {
            (day.date, 1): np.array([2, 2, 2, 2]),
            (day.date, 2): np.array([12, 12, 12, 12]),
            (day.date, 3): np.array([0, 0, 20, 20]),
        })
        ordinary = optimize(problem, 1)
        matchup = optimize(problem, 1, win_target=target)
        self.assertEqual(ordinary["days"][0]["adds"][0].id, 2)
        self.assertEqual(matchup["days"][0]["adds"][0].id, 3)
        self.assertLess(matchup["points"], ordinary["points"])

    def test_win_optimization_cannot_move_a_locked_roster(self):
        day = Day(NOW.date(), NOW - timedelta(hours=1), False, {})
        players = tuple(Player(pid, str(pid), status, frozenset({0}), 1, 0 if pid == 1 else None,
                               False, True, NOW, {day.date: mean}, {})
                        for pid, status, mean in [(1, "ROSTER", 4.), (2, "FREEAGENT", 40.)])
        problem = Problem(players, (day,), {0: 1}, 1, {})
        result = optimize(problem, 1, win_target=WinTarget(np.array([10.]), {
            (day.date, 1): np.array([4.]), (day.date, 2): np.array([40.])}))
        self.assertEqual(result["adds"], 0)
        self.assertEqual(result["points"], 4.)
