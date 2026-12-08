from contextlib import closing
from datetime import datetime
import sqlite3
import unittest

import pandas as pd

from forecast.injury import InjuryCalibration
from forecast.rotations import RotationFeatures
from foundation.public import injury_report
from foundation.rotation import reconstruct


def game_fixture():
    plays = []
    box = {}
    scoreboard = {1: 0, 2: 0}
    for team in scoreboard:
        players = range(10 * team + 1, 10 * team + 7)
        box[team] = {pid: (i < 5, 48 if i < 4 else 24) for i, pid in enumerate(players)}

    def event(period, clock, team, actors, kind, value=0):
        scoreboard[team] = scoreboard.get(team, 0) + value
        plays.append({"sequenceNumber": str(len(plays)), "period": {"number": period},
                      "clock": {"displayValue": clock}, "team": {"id": team},
                      "type": {"text": kind}, "participants": [{"athlete": {"id": str(pid)}} for pid in actors],
                      "shootingPlay": kind == "Jump Shot", "scoringPlay": bool(value), "scoreValue": value})

    for period in range(1, 5):
        for team in (1, 2):
            for pid in list(box[team])[:5]:
                event(period, "11:00", team, [pid], "Jump Shot", 2 if team == 1 else 0)
            event(period, "6:00", team, [10 * team + 6, 10 * team + 5], "Substitution")
        event(period, "0.0", 0, [], "End Period")
    return plays, box, (scoreboard[1], scoreboard[2])


class RotationIntelligenceTests(unittest.TestCase):
    def test_intervals_reconstruct_and_reconcile_minutes(self):
        plays, box, score = game_fixture()
        stints, swaps = reconstruct(plays[::-1], 1, 2, box, score)
        self.assertEqual(len(swaps), 8)
        self.assertEqual(sum(row[2] - row[1] for row in stints), 2880)
        self.assertEqual(sum(row[2] - row[1] for row in stints if row[4]), 360)
        self.assertEqual(sum(row[2] - row[1] for row in stints if row[5]), 0)
        self.assertEqual(sum(row[8] for row in stints), 40)
        box[1][11] = (True, 39)
        with self.assertRaisesRegex(ValueError, "could not be reconciled"):
            reconstruct(plays, 1, 2, box, score)

    def test_final_score_and_incomplete_substitutions_are_rejected(self):
        plays, box, _ = game_fixture()
        with self.assertRaisesRegex(ValueError, "final box score"):
            reconstruct(plays, 1, 2, box, (38, 0))
        next(row for row in plays if row["type"]["text"] == "Substitution")["participants"].pop()
        with self.assertRaisesRegex(ValueError, "Incomplete substitution"):
            reconstruct(plays, 1, 2, box, (40, 0))

    def test_features_use_only_prior_games_in_same_team_stint(self):
        with closing(sqlite3.connect(":memory:")) as db:
            features = RotationFeatures(db)
        features.by_player[(2027, 6, 1)] = [(day, [1800, 120, 60, 2]) for day in (96, 97, 98, 99)]
        features.by_player[(2027, 7, 1)] = [(95, [2220, 420, 120, -5])]
        rows = pd.DataFrame([{"season": 2027, "team_id": 6, "player_id": 1, "day": day} for day in (98, 99)])
        result = features.add(rows)
        self.assertEqual(list(result.pbp_games), [2, 3])
        self.assertEqual(list(result.pbp_closing_minutes), [0., 2.])
        features.replacements[(2027, 6, 1, 8)] = [(96, 10, 2), (97, 11, 1), (99, 12, 4)]
        tagged = features.corroborate(result.assign(opportunity="temporary vacancy", opportunity_driver_ids="8",
                                                   opportunity_confidence="limited", confirmed_absence_driver=True))
        self.assertEqual(list(tagged.pbp_direct_replacements), [3, 3])
        self.assertEqual(list(tagged.opportunity_confidence), ["supported", "supported"])

    def test_expected_return_comes_from_source_details(self):
        payload = {"season": {"year": 2027}, "timestamp": "2026-12-01T10:00Z",
                   "injuries": [{"id": "1", "injuries": [{"id": "a", "status": "Out",
                       "athlete": {"id": "25", "displayName": "Test Player"}, "date": "2026-12-01T08:00Z",
                       "shortComment": "Ankle injury.", "longComment": "Will be reevaluated Friday.",
                       "details": {"type": "Ankle", "returnDate": "2026-12-10"}}]}]}
        _, rows, meta = injury_report(2027, lambda _: payload, metadata=True)
        self.assertEqual(rows[0][-1], "Ankle injury. Will be reevaluated Friday.")
        self.assertEqual(meta[0][-1], "2026-12-10")
        payload["injuries"][0]["injuries"][0]["details"]["returnDate"] = "could return Friday"
        self.assertIsNone(injury_report(2027, lambda _: payload, metadata=True)[2][0][-1])

    def test_availability_needs_prior_dates_players_and_outcomes(self):
        calibration = InjuryCalibration.__new__(InjuryCalibration)
        calibration.cases = [("DTD", f"2026-12-{day:02d}T12:00:00+00:00", pid, int(pid % 2 == 0), "")
                             for day in range(1, 11) for pid in range(1, 11)]
        self.assertEqual(calibration.before(datetime.fromisoformat("2026-12-04T00:00:00+00:00")), {})
        result = calibration.before(datetime.fromisoformat("2026-12-08T00:00:00+00:00"))["day to day"]
        self.assertEqual(result["games"], 60)
        self.assertEqual(result["rate"], .5)
        report = calibration.evaluate({"day to day": .65})
        self.assertEqual(report["holdout_cases"], 30)
        self.assertLess(report["estimated_brier"], report["incumbent_brier"])
