import json
from datetime import datetime
import sqlite3
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from dashboard import (combine_forecasts, forecast_version, inputs_stale, league_rosters,
                       player_history, position_labels)
from foundation import store


class DashboardDataTests(unittest.TestCase):
    def test_generation_validation_does_not_mix_reports_or_fresh_rosters(self):
        frame = pd.DataFrame({"forecast_at": ["2026-12-04T10:00:00-05:00"] * 2,
                              "league_snapshot_id": [7, 7]})
        version = forecast_version(frame)
        now = datetime.fromisoformat("2026-12-04T10:45:00-05:00")
        self.assertFalse(inputs_stale(version, 7, now))
        self.assertTrue(inputs_stale(version, 8, now))
        self.assertTrue(inputs_stale(version, 7, now, ["2026-12-04T15:15:00+00:00"]))
        frame.loc[1, "league_snapshot_id"] = 8
        with self.assertRaisesRegex(ValueError, "multiple forecast runs"):
            forecast_version(frame)

    def test_league_rosters_handle_legacy_data_and_scope_entries_to_snapshot(self):
        legacy = sqlite3.connect(":memory:")
        self.addCleanup(legacy.close)
        self.assertTrue(all(frame.empty for frame in league_rosters(legacy, 1)))

        db = store.connect(":memory:")
        self.addCleanup(db.close)
        with db:
            db.executemany("""
                INSERT INTO league_snapshots VALUES (?, '2026-12-04T10:00:00+00:00', 7, 2027, 5, 9, '{}', '{}')
            """, [(1,), (2,)])
            db.executemany("INSERT INTO fantasy_teams VALUES (?, ?, ?, ?)", [
                (1, 5, "Eagles", "EGL"), (2, 5, "Eagles", "EGL"), (2, 8, "Rivals", "RIV"),
                (2, 9, "Empty Team", None),
            ])
            db.executemany("INSERT INTO fantasy_roster_entries VALUES (?, ?, ?, ?, ?, ?, ?)", [
                (1, 5, 7, "Traded player", 6, "[2, 3]", "ACTIVE"),
                (2, 8, 7, "Traded player", 13, "[2, 3]", "OUT"),
            ])
        teams, rosters = league_rosters(db, 2)
        self.assertEqual(dict(zip(teams.team_name, teams.roster_size)),
                         {"Eagles": 0, "Empty Team": 0, "Rivals": 1})
        self.assertEqual(rosters[["team_name", "lineup_slot", "positions", "injury_status"]]
                         .iloc[0].tolist(), ["Rivals", "IR", "SF, PF", "OUT"])
        self.assertEqual(league_rosters(db, 1)[1].iloc[0].team_name, "Eagles")

    def test_combine_forecasts_keeps_roster_and_two_horizons(self):
        players = pd.DataFrame([{
            "player_id": 7, "player": "Fixture", "status": "ROSTER",
            "positions_json": "[0, 5]", "injury_status": "ACTIVE",
        }])
        forecasts = pd.DataFrame([
            {"player_id": 7, "horizon": 7, "forecast": 21, "lower80": 4,
             "upper80": 38, "games": 2, "trend": "supported rise",
             "emerging_candidate": True, "injury_review": False,
             "volatility15": 4.5, "uncertainty_group": "pooled",
             "interval_method": "pooled", "uncertainty_half_width": 17},
            {"player_id": 7, "horizon": 14, "forecast": 45, "lower80": 10,
             "upper80": 80, "games": 4, "trend": "supported rise",
             "emerging_candidate": True, "injury_review": False,
             "volatility15": 5.5, "uncertainty_group": "high",
             "interval_method": "volatility-calibrated", "uncertainty_half_width": 35,
             "role_shift": "role increase", "production_shift": "production increase"},
        ])
        result = combine_forecasts(players, forecasts).iloc[0]
        self.assertEqual(result["positions"], "PG, G")
        self.assertEqual(result["points_7d"], 21)
        self.assertEqual(result["points_14d"], 45)
        self.assertTrue(result["emerging_candidate"])
        self.assertEqual(result["uncertainty_group_14d"], "high")
        self.assertEqual(result["role_shift_14d"], "role increase")

    def test_position_labels_handles_bad_json_and_unknown_slots(self):
        self.assertEqual(position_labels("[4, 99]"), "C")
        self.assertEqual(position_labels("not json"), "-")

    def test_history_uses_league_scoring_and_keeps_dnp_as_zero(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp, "fixture.sqlite")
            db = store.connect(path)
            with db:
                for game_id, date, is_dnp in (
                    (1, "2026-11-01T00:00:00+00:00", False),
                    (2, "2026-11-02T00:00:00+00:00", True),
                ):
                    db.execute("""
                        INSERT INTO games VALUES (?, 2027, ?, 1, 'H', 2, 'A',
                                                  'STATUS_FINAL', 1, 1, ?, ?)
                        """, (game_id, date, date, date))
                    stats = ([None] * 17 if is_dnp else [
                        20, 10, 2, 1, 0, 0, 1, 4, 8, 1, 4, 1, 2, 0, 2, 2, 0
                    ])
                    db.execute("INSERT INTO player_games VALUES (" + ",".join(["?"] * 23) + ")",
                               (game_id, 9, "Fixture", 1, 0, int(is_dnp), *stats))
            db.close()
            rows = player_history(path, 9, {"scoringType": "H2H_POINTS", "scoringItems": [
                {"statId": 0, "points": 1}, {"statId": 6, "points": 2}]})
        self.assertEqual(list(rows["fantasy_points"]), [14, 0])
        self.assertEqual(list(rows["rolling5"]), [14, 7])


if __name__ == "__main__":
    unittest.main()
