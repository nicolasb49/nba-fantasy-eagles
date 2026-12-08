import csv
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import pandas as pd

from forecast.model_cache import refresh_models
from foundation import store
from learning.__main__ import refresh
from learning.alerts import record_alerts, signals
from learning.digest import DEFAULT_ZONE, daily_summary, markdown
from learning.history import archive, connect, reconcile
from learning.metrics import drift, evaluate
from streaming.preferences import matchup_limit


class LearningHistoryTests(unittest.TestCase):
    def setUp(self):
        self.db = store.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        connect(self.db)
        self.scoring = {"scoringType": "H2H_POINTS", "scoringItems": [{"statId": 0, "points": 2}]}
        with self.db:
            self.db.execute("""
                INSERT INTO league_snapshots VALUES (1,'2026-11-01T13:00:00+00:00',1,2027,5,1,'{}',?)
            """, (json.dumps(self.scoring),))
            self.db.execute("INSERT INTO fantasy_players VALUES (1,20,'Dropped','ROSTER',0,'[]','ACTIVE')")
            self.db.executemany("INSERT INTO games VALUES (?,2027,?,1,'A',2,'B',?, ?,1,?,?)", [
                (50, "2026-11-02T00:00:00+00:00", "STATUS_FINAL", 1, "2026-11-02", "2026-11-02"),
                (51, "2026-11-08T00:00:00+00:00", "STATUS_SCHEDULED", 0, "2026-11-01", None),
                (52, "2026-11-11T00:00:00+00:00", "STATUS_SCHEDULED", 0, "2026-11-01", None),
            ])
            self.db.execute("INSERT INTO player_games(game_id,player_id,player,team_id,dnp,pts) "
                            "VALUES (50,10,'Added',1,0,20),(50,20,'Dropped',2,0,11)")
        self.report = {"forecast_at": "2026-11-01T10:00:00-05:00", "league_snapshot_id": 1,
                       "summary": {"watchlist": [], "ranked_adds": [], "recommendations": [
                           {"player_id": 10, "player": "Added", "drop_player_id": 20,
                            "replaces": "Dropped", "type": "long_term",
                            "expected_gain_7d": 20., "expected_gain_14d": 22.}
                       ]}}

    def issue(self, stamp=None, invalid=False):
        if stamp:
            self.report["forecast_at"] = stamp
        common = {"forecast_at": self.report["forecast_at"], "league_snapshot_id": 1}
        players = [{**common, "player_id": pid, "player": name, "team_id": team, "horizon": horizon,
                    "forecast": points, "lower80": points - 10, "upper80": points + 10,
                    "games": (2 if horizon == 7 else 3) + invalid, "injury_status": "ACTIVE"}
                   for pid, name, team, points in ((10, "Added", 1, 40.), (20, "Dropped", 2, 20.))
                   for horizon in (7, 14)]
        games = [{**common, "player_id": pid, "nba_team_id": team, "game_id": gid,
                  "tipoff": tipoff, "play_probability": probability, "points": 20.}
                 for pid, team, probability in ((10, 1, .8), (20, 2, .5))
                 for gid, tipoff in ((50, "2026-11-02T00:00:00+00:00"), (51, "2026-11-08T00:00:00+00:00"),
                                     (52, "2026-11-11T00:00:00+00:00"))]
        with TemporaryDirectory() as temp:
            path = Path(temp)
            (path / "evaluation.json").write_text(json.dumps({
                "model": {"version": "version-1", "assessment": {"status": "initialized"}}}))
            (path / "injury_watch.csv").write_text("player_id,status\n")
            for filename, rows in (("players.csv", players), ("daily_games.csv", games)):
                with (path / filename).open("w", newline="") as stream:
                    writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
                    writer.writeheader()
                    writer.writerows(rows)
            return archive(self.db, path, self.report)

    def test_archive_retry_and_exact_fixture_validation(self):
        self.assertEqual(self.issue(), 1)
        self.assertEqual(self.issue(), 0)
        with self.assertRaisesRegex(ValueError, "frozen game count"):
            self.issue("2026-11-01T11:00:00-05:00", invalid=True)
        self.assertEqual(self.db.execute("SELECT count(*) FROM learning_runs").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM learning_predictions").fetchone()[0], 4)
        self.assertEqual(self.db.execute("SELECT count(*) FROM learning_alerts").fetchone()[0], 1)
        self.issue("2026-11-01T11:00:00-05:00")
        self.assertEqual(self.db.execute("SELECT count(*) FROM learning_alerts").fetchone()[0], 1)

    def test_unsettled_outcomes_reschedules_scoring_corrections_and_gains(self):
        self.issue()
        before_end = datetime.fromisoformat("2026-11-08T02:00:00+00:00")
        reconcile(self.db, before_end)
        self.assertEqual(self.db.execute(
            "SELECT count(*) FROM learning_predictions WHERE evaluated_at IS NOT NULL").fetchone()[0], 0)
        seven_days = datetime.fromisoformat("2026-11-08T12:00:00+00:00")
        reconcile(self.db, seven_days)
        self.assertEqual(evaluate(self.db, date(2026, 11, 8))["horizons"][7]["mature_unresolved"], 2)
        with self.db:
            # Original opportunities moved beyond both windows and contribute zero.
            self.db.execute("UPDATE games SET tipoff='2026-11-22T00:00:00+00:00' WHERE game_id=51")
            self.db.execute("UPDATE games SET status='STATUS_CANCELED' WHERE game_id=52")
            different_rules = {"scoringType": "H2H_POINTS", "scoringItems": [{"statId": 0, "points": 5}]}
            self.db.execute("""
                INSERT INTO league_snapshots VALUES (2,'2026-11-07T13:00:00+00:00',1,2027,5,7,'{}',?)
            """, (json.dumps(different_rules),))
        reconcile(self.db, seven_days)
        outcome = evaluate(self.db, date(2026, 11, 8))["horizons"][7]
        self.assertEqual(outcome["mean_observed_gain"], 18.)
        self.assertEqual(outcome["gain_mae"], 2.)
        self.assertAlmostEqual(outcome["calibration"]["availability_brier"], (.2**2 + .5**2) / 2)
        self.assertEqual(outcome["calibration"]["coverage80"], 1.)
        with self.db:
            self.db.execute("UPDATE player_games SET pts=21 WHERE player_id=10")
        reconcile(self.db, seven_days + timedelta(days=1))
        self.assertEqual(evaluate(self.db, date(2026, 11, 9))["horizons"][7]["mean_observed_gain"], 20.)
        reconcile(self.db, seven_days + timedelta(days=7))
        self.assertEqual(evaluate(self.db, date(2026, 11, 15))["horizons"][14]["mean_observed_gain"], 20.)

    def test_unresolved_identity_prevents_false_zero_and_dnp_scores_zero(self):
        self.issue()
        with self.db:
            self.db.execute("UPDATE games SET status='STATUS_FINAL', final=1, box_fetched_at='yes' WHERE game_id=51")
            self.db.execute("INSERT INTO unresolved_box_entries VALUES (51,1,1,'{}')")
            self.db.execute("INSERT INTO player_games(game_id,player_id,player,team_id,dnp) "
                            "VALUES (51,20,'Dropped',2,1)")
        reconcile(self.db, datetime.fromisoformat("2026-11-08T12:00:00+00:00"))
        scores = dict(self.db.execute("SELECT player_id, actual FROM learning_predictions WHERE horizon=7"))
        self.assertEqual(scores, {10: None, 20: 22.})

    def test_digest_uses_berlin_day(self):
        self.issue()
        midnight = datetime.fromisoformat("2026-11-01T23:15:00+00:00")
        summary = daily_summary(self.db, midnight, DEFAULT_ZONE)
        self.assertEqual(summary["date"], "2026-11-02")
        self.assertTrue(summary["stale"])
        self.assertEqual(summary["alerts"], [])
        self.assertIn("Added for Dropped", markdown(summary))

    def test_digest_detects_a_newer_roster_even_on_the_same_day(self):
        self.issue()
        now = datetime.fromisoformat("2026-11-01T15:40:00+00:00")
        self.assertFalse(daily_summary(self.db, now, DEFAULT_ZONE)["stale"])
        with self.db:
            self.db.execute("""
                INSERT INTO league_snapshots VALUES (2,'2026-11-01T15:30:00+00:00',1,2027,5,1,'{}',?)
            """, (json.dumps(self.scoring),))
        summary = daily_summary(self.db, now, DEFAULT_ZONE)
        self.assertTrue(summary["stale"])
        self.assertIn("Last published option", markdown(summary))

    def test_alert_transitions_and_cooldown(self):
        self.issue()
        issued = datetime.fromisoformat(self.report["forecast_at"])
        states = ("out", "out", None, "active", "out")
        with self.db:
            for index, state in enumerate(states, 1):
                new_stamp = issued + timedelta(hours=index)
                current = {"injury": {"20": [state, state]} if state else {}}
                cursor = self.db.execute("""
                    INSERT INTO learning_runs VALUES (NULL,?,'2026-11-01',1,'version-1','{}','{}',?)
                """, (new_stamp.isoformat(), json.dumps(current)))
                record_alerts(self.db, cursor.lastrowid, new_stamp, current)
        self.assertEqual([row[0] for row in self.db.execute(
            "SELECT message FROM learning_alerts WHERE kind='injury' ORDER BY id")], ["out", "active"])

    def test_emerging_rotation_and_unprojected_injury_signals(self):
        self.report["summary"]["watchlist"] = [{"player_id": 10}]
        available = {"player": "Added", "emerging_candidate": "True", "forecast": "75",
                     "opportunity": "temporary vacancy", "games": "4", "role_shift": "role increase",
                     "delta_minutes": "5.5"}
        injury = {"player_id": "20", "player": "Dropped", "status": "Questionable"}
        current = signals({"10": available}, [injury], [(20, "Dropped", "ACTIVE")], self.report)
        self.assertEqual(current["emerging"]["10"][0], "temporary vacancy")
        self.assertEqual(current["rotation"]["10"][0], "role increase")
        self.assertEqual(current["injury"]["20"][0], "uncertain")

    def test_significant_recommendation_gain_changes_accumulate(self):
        self.issue()
        move = self.report["summary"]["recommendations"][0]
        for hour, gain in ((11, 27.), (12, 31.), (13, 31.)):
            move["expected_gain_7d"] = gain
            self.issue(f"2026-11-01T{hour}:00:00-05:00")
        self.assertEqual([json.loads(row[0])[3] for row in self.db.execute(
            "SELECT signal FROM learning_alerts WHERE kind='recommendation' ORDER BY id")], [20., 31.])


class LearningModelTests(unittest.TestCase):
    def test_drift_requires_enough_separated_dates(self):
        first = date(2026, 10, 1)
        rows = [{"local_day": (first + timedelta(days=day)).isoformat(), "points": 20., "actual": actual,
                 "games": 1, "lower80": 15., "upper80": 25., "brier_sum": 0., "brier_games": 1}
                for day, actual in [(i, 19.) for i in range(4)] + [(i, 35.) for i in range(20, 24)]
                for _ in range(50)]
        self.assertEqual(drift(rows[:250], 14)["flags"], [])
        self.assertEqual(drift(rows, 14)["flags"], ["Live MAE increased", "80% interval coverage fell"])

    def test_model_reuse_gate_and_promotion(self):
        now = datetime(2026, 11, 28, tzinfo=timezone.utc)
        starting = {"version": "incumbent", "decision": {"status": "initialized"}, "last_assessed": 50,
                    "last_tested_origin": 30, "models": {7: {}, 14: {}}, "evaluation": {}}
        origins = [31, 38, 45]
        dataset = Mock(return_value=pd.DataFrame(
            [{"day": day, "horizon": horizon, "games": 1, "pace": 1, "target": 20., "live": False}
             for horizon in (7, 14) for day in (origins + [52] if horizon == 7 else origins)
             for _ in range(70)]))
        score = Mock(return_value=(None, {"test_baseline_mae": 10., "coverage": 1.}))
        predict = lambda rows, _: rows.assign(forecast=34., uncertainty_half_width=15.)
        for day, assess in ((80, False), (60, True)):
            bundle, _ = refresh_models(starting, day, now, assess, dataset, score, predict, None)
            self.assertIs(bundle, starting)
        dataset.assert_not_called()
        with patch("forecast.model_cache.MIN_TEST_ROWS", 220):
            bundle, decision = refresh_models(starting, 80, now, True, dataset, score, predict, None)
            self.assertEqual(decision["status"], "retained")
            self.assertEqual(bundle["version"], "incumbent")
        bundle, decision = refresh_models(starting, 80, now, True, dataset, score, predict, None)
        self.assertEqual(decision["status"], "promoted")
        self.assertEqual(bundle["version"], now.isoformat())
        self.assertEqual(bundle["last_tested_origin"], 45)
        self.assertEqual([row["rows"] for row in decision["comparison"].values()], [210, 210])


class IntegratedRefreshTests(unittest.TestCase):
    def test_saves_budget_only_for_the_matchup_used_in_both_published_plans(self):
        with TemporaryDirectory() as work:
            folder = Path(work)
            db_path = folder / "fantasy.sqlite"
            db = store.connect(db_path)
            with db:
                db.execute("""
                    INSERT INTO league_snapshots VALUES (1,'2026-11-01T13:00:00+00:00',1,2027,5,1,'{}','{}')
                """)
            db.close()
            issued = datetime.now(timezone.utc).isoformat()
            identity = {"forecast_at": issued, "league_snapshot_id": 1}
            matchup = {"matchup": 8, "acquisitions": {"matchup_limit": 2, "budget_for_new_moves": 1},
                       "strategy": "hold", "plans": {"hold": {
                           "days": [], "incremental_points": 0, "matchup": {"win_gain_pp": 0}}}}
            wrong_budget = True

            def produce(module, *flags):
                if module == "foundation":
                    return
                path = Path(flags[flags.index("--out") + 1])
                if module == "forecast":
                    path.mkdir()
                elif module == "recommendations":
                    path.write_text(json.dumps({**identity, "league": {"league_id": 1, "team_id": 5, "season": 2027}}))
                elif module == "matchup":
                    self.assertEqual(flags[-4:], ("--planning-limit", 2, "--expected-matchup", 8))
                    stream = {**identity, **matchup}
                    if wrong_budget:
                        stream["acquisitions"] = {"matchup_limit": 3}
                    Path(flags[flags.index("--streaming-out") + 1]).write_text(json.dumps(stream))
                    path.write_text(json.dumps({**identity, "generated_at": issued, "current": matchup}))
                else:
                    path.write_text(json.dumps(identity))

            args = SimpleNamespace(data_dir=folder, skip_sync=False, assess_retraining=False, reports=False,
                                   planning_limit=2, expected_matchup=8)
            with (patch("learning.__main__.run_step", side_effect=produce),
                  patch("learning.__main__.archive"),
                  patch("learning.__main__.markdown", return_value="digest")):
                with self.assertRaisesRegex(ValueError, "verify both plans"):
                    refresh(args)
                self.assertEqual(matchup_limit(db_path, 1, 2027, 5, 8), 3)
                self.assertFalse((folder / "streaming.json").exists())
                wrong_budget = False
                self.assertEqual(refresh(args), [])
            self.assertEqual(matchup_limit(db_path, 1, 2027, 5, 8), 2)
            self.assertEqual(matchup_limit(db_path, 1, 2027, 5, 9), 3)
            self.assertEqual(matchup_limit(db_path, 1, 2027, 4, 8), 3)

    def test_stages_both_plans_together_and_keeps_mismatched_artifacts_out(self):
        with TemporaryDirectory() as work:
            folder = Path(work)
            with store.connect(folder / "fantasy.sqlite") as db:
                db.execute("""
                    INSERT INTO league_snapshots VALUES (1,'2026-11-01T13:00:00+00:00',1,2027,5,1,'{}','{}')
                """)
            db.close()
            previous = folder / "matchup.json"
            previous.write_text("previous")
            stamp = "2026-11-01T13:01:00+00:00"
            identity = {"forecast_at": stamp, "league_snapshot_id": 1}
            report = {**identity, "league": {"league_id": 1, "team_id": 5, "season": 2027}}
            calls = []

            def produce(module, *args):
                calls.append(module)
                if module == "foundation":
                    return
                path = Path(args[args.index("--out") + 1])
                if module == "forecast":
                    path.mkdir()
                    (path / "players.csv").write_text("staged")
                elif module == "recommendations":
                    path.write_text(json.dumps(report))
                elif module == "matchup":
                    Path(args[args.index("--streaming-out") + 1]).write_text(json.dumps(identity))
                    path.write_text(json.dumps({**identity, "forecast_at": "old"}))
                else:
                    path.write_text(json.dumps(identity))

            args = SimpleNamespace(data_dir=folder, skip_sync=False, assess_retraining=False, reports=False)
            with (patch("learning.__main__.run_step", side_effect=produce),
                  patch("learning.__main__.archive") as archive_run,
                  patch("learning.__main__.markdown", return_value="digest")):
                errors = refresh(args)
            self.assertEqual(calls, ["foundation", "forecast", "trades", "recommendations", "matchup"])
            archive_run.assert_called_once()
            self.assertEqual(previous.read_text(), "previous")
            self.assertEqual(json.loads((folder / "streaming.json").read_text()), identity)
            self.assertIsNone(archive_run.call_args.args[2]["roster_decision"])
            self.assertIn("matchup.json was held back", errors[0])


if __name__ == "__main__":
    unittest.main()
