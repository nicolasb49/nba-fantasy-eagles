import unittest

import numpy as np
import pandas as pd

from forecast.opportunity import (
    InjuryHistory, PRESSURE, SUSTAINABLE, TEMPORARY, Report, TeamRotation,
    allocate, injury_watch, known_stints, prepare_boxes,
)
from forecast.opportunity_backtest import OpportunityModel
from foundation import store


def fixture(missing=(), receiver_rise=False):
    games, players = [], []
    for day in range(1, 16):
        tipoff = f"2026-11-{day:02d}T23:00:00+00:00"
        game = dict(game_id=day, day=day, tipoff=tipoff, season=2027, final=1,
                    status="STATUS_FINAL", home_id=1, away_id=2)
        games.append(game)
        for pid, role in ((1, 36), (2, 19), (3, 29), (4, 17), (5, 25)):
            minutes = role
            if pid == 1 and day in missing:
                minutes = 0
            if pid == 2 and (day in missing or receiver_rise and day > 10):
                minutes = 28
            players.append(dict(game_id=day, day=day, season=2027, tipoff=tipoff,
                                player_id=pid, player=f"Player {pid}", team_id=1,
                                dnp=int(minutes == 0), minutes=minutes, fp=minutes,
                                fga=minutes * .4, fta=0, ast=1 if minutes else 0,
                                turnovers=0))
    return prepare_boxes(pd.DataFrame(players)), pd.DataFrame(games)


class InjuryHistoryTests(unittest.TestCase):
    def setUp(self):
        self.db = store.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executemany("INSERT INTO injury_snapshots VALUES (?, ?, ?, 2027)", [
            (1, "2026-11-16T08:00:00+00:00", "2026-11-16T07:45:00+00:00"),
            (2, "2026-11-16T10:00:00+00:00", "2026-11-16T09:50:00+00:00"),
        ])
        self.db.executemany("INSERT INTO injuries VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [
            (1, "a", 1, "Player 1", 1, "Out", "2026-11-16T07:30:00+00:00", "ESPN detail"),
            (1, "future", 2, "Player 2", 1, "Out", "2026-11-16T09:30:00+00:00", None),
        ])

    def test_selects_one_observed_edition_and_omits_stale_and_future_data(self):
        history = InjuryHistory(self.db)
        reports, stamp = history.as_of(2027, pd.Timestamp("2026-11-16T09:00Z"))
        self.assertEqual(list(reports), [1])
        self.assertEqual(reports[1].detail, "ESPN detail")
        self.assertEqual(stamp, "2026-11-16T08:00:00+00:00")
        self.assertEqual(history.as_of(2027, pd.Timestamp("2026-11-16T08:00Z")), ({}, None))
        self.assertEqual(history.as_of(2027, pd.Timestamp("2026-11-16T11:00Z"))[0], {})
        self.assertEqual(history.as_of(2027, pd.Timestamp("2026-11-18T16:00Z")), ({}, None))
        self.assertEqual(history.as_of(2026, pd.Timestamp("2026-11-16T09:00Z")), ({}, None))

    def test_real_reports_only_enter_replay_after_observation(self):
        boxes, games = fixture()
        calendar = pd.concat([games, pd.DataFrame([{
            **games.iloc[-1].to_dict(), "game_id": 16, "day": 16,
            "tipoff": "2026-11-16T09:00:00+00:00"}])], ignore_index=True)
        model = OpportunityModel(boxes, calendar, InjuryHistory(self.db))
        metrics = model.reported_game_check()
        self.assertEqual(metrics["reported_player_games"], 1)
        self.assertEqual(metrics["by_status"]["out"]["played_rate"], 0)
        self.assertEqual(metrics["availability_brier"], 0)
        self.assertEqual(metrics["recent_participation_brier"], 1)

    def test_fantasy_tag_clearance_and_stale_designations(self):
        boxes, games = fixture()
        model = OpportunityModel(boxes, games, InjuryHistory(self.db))
        pool = pd.DataFrame({"player_id": [1, 2, 3], "injury_status": ["ACTIVE", "OUT", "ACTIVE"],
                             "player": ["Player 1", "Player 2", "Player 3"]})
        cutoff = pd.Timestamp("2026-11-16T09:00Z")
        reports, _ = model.live_reports(2027, cutoff, pool, "2026-11-16T08:15Z", {3})
        self.assertEqual(reports[1].source, "ESPN injury feed")
        self.assertEqual(reports[2].source, "ESPN fantasy designation")
        self.assertEqual(reports[3].source, "ESPN fantasy clearance")
        reports, _ = model.live_reports(2027, cutoff, pool, "2026-11-13T08:15Z", {3})
        self.assertEqual(list(reports), [1])


class RotationTests(unittest.TestCase):
    def test_new_absence_changes_both_workloads_and_counts_zero_for_next_game(self):
        boxes, games = fixture()
        rotation = TeamRotation(boxes, games, {1: Report("Out", "ESPN injury feed", "now", 1)})
        next_game, later = rotation.scenario(0, first=True), rotation.scenario(5)
        injured = rotation.summarize(1, [next_game, later], 72)
        receiver = rotation.summarize(2, [next_game, later], 38)
        self.assertIsNone(injured["next_game_play_probability"])
        self.assertIn("Listed out", injured["probability_basis"])
        self.assertEqual(injured["if_next_game_missed"], injured["forecast"])
        self.assertTrue(injured["injury_review"])
        self.assertGreater(receiver["forecast"], 38)
        self.assertGreater(receiver["teammate_minutes_delta"], 0)
        self.assertGreater(receiver["teammate_involvement_delta"], 0)
        self.assertLessEqual(next_game.minute_transfer.sum(), 36)
        self.assertTrue(np.all(next_game.minutes <= 42 * next_game.play + 1e-8))
        self.assertEqual(rotation.summarize(1, [], 0)["forecast"], 0)

    def test_recurring_vacancy_and_return_are_distinct_from_durable_role(self):
        boxes, games = fixture(missing=(11, 12, 13, 14, 15))
        rotation = TeamRotation(boxes, games, {})
        scenario = rotation.scenario(0, first=True)
        receiver = rotation.summarize(2, [scenario], 28)
        self.assertEqual(receiver["opportunity"], TEMPORARY)
        self.assertEqual(receiver["opportunity_drivers"], "Player 1")
        self.assertAlmostEqual(receiver["teammate_minutes_delta"], 0)

        report = Report("Available", "ESPN injury feed", "now", 1)
        rotation = TeamRotation(boxes, games, {1: report})
        scenario = rotation.scenario(0, first=True)
        injured = rotation.summarize(1, [scenario], 0)
        receiver = rotation.summarize(2, [scenario], 28)
        self.assertTrue(injured["returning"])
        self.assertLess(injured["next_game_workload_factor"], 1)
        self.assertEqual(receiver["opportunity"], PRESSURE)
        self.assertLess(receiver["teammate_minutes_delta"], 0)
        self.assertGreater(rotation.scenario(10).play[rotation.index[1]], .8)

        boxes, games = fixture(receiver_rise=True)
        rotation = TeamRotation(boxes, games, {})
        self.assertEqual(rotation.summarize(2, [rotation.scenario(0)], 28)["opportunity"],
                         SUSTAINABLE)

    def test_newer_box_supersedes_an_older_out_report(self):
        boxes, games = fixture(missing=(12, 13, 14))
        older = Report("Out", "ESPN injury feed", "now", 1,
                       reported_at="2026-11-14T20:00:00+00:00")
        rotation = TeamRotation(boxes, games, {1: older})
        player = rotation.summarize(1, [rotation.scenario(0)], 20)
        self.assertTrue(player["returning"])
        self.assertEqual(player["report"], "")
        self.assertGreater(player["next_game_play_probability"], .8)

    def test_filters_future_boxes_and_retains_only_the_current_team_stint(self):
        boxes, _ = fixture()
        moved = boxes.drop(columns=["stint", "involvement"]).copy()
        moved.loc[(moved.day == 11) & (moved.player_id == 1), "team_id"] = 2
        moved = prepare_boxes(moved)
        prior, _ = known_stints(moved, 2027, 15, {})
        self.assertEqual(prior.loc[prior.player_id.eq(1), "day"].tolist(), [12, 13, 14])
        prior, mismatches = known_stints(
            moved, 2027, 15, {1: Report("Questionable", "ESPN injury feed", "now", 2)})
        self.assertEqual(mismatches, {1})
        self.assertNotIn(1, set(prior.player_id))

    def test_allocation_respects_remaining_workload_and_headroom(self):
        np.testing.assert_allclose(allocate(7, np.array([3., 1., 0.]), np.array([2., 9., 9.])),
                                   [2, 5, 0])
        np.testing.assert_allclose(allocate(30, np.array([3., 1.]), np.array([2., 9.])),
                                   [2, 9])

    def test_watch_includes_reports_without_forecasts(self):
        boxes, games = fixture(missing=(11, 12, 13, 14, 15))
        rotation = TeamRotation(boxes, games, {})
        forecasts = pd.DataFrame([{
            **rotation.summarize(1, [rotation.scenario(0)], 5), "horizon": 14,
            "player_id": 1, "player": "Player 1", "team_id": 1,
        }])
        report = Report("Out", "ESPN injury feed", "now", 2, player="Unsigned fixture")
        watch = injury_watch(forecasts, {99: report}).set_index("player_id")
        self.assertEqual(watch.loc[1, "availability_evidence"], "observed absence")
        self.assertEqual(watch.loc[99, "player"], "Unsigned fixture")
        self.assertTrue(pd.isna(watch.loc[99, "next_game_play_probability"]))
