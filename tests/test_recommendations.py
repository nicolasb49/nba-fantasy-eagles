import unittest

from recommendations.__main__ import build_recommendations


def player(pid, name, status, positions, fp7, fp14, sample=15, injury="ACTIVE", report=""):
    return {
        "player_id": pid,
        "player": name,
        "status": status,
        "primary_position": next((slot + 1 for slot in positions if slot in range(5)), 1),
        "eligible_slots": positions,
        "injury_status": injury,
        "report": report,
        "forecasts": {
            7: {"forecast": str(fp7), "games": "2", "lower80": str(fp7 - 20),
                "upper80": str(fp7 + 20), "sample": str(sample), "trend": "supported rise"},
            14: {"forecast": str(fp14), "games": "4", "lower80": str(fp14 - 35),
                 "upper80": str(fp14 + 35), "sample": str(sample), "trend": "supported rise"},
        },
    }


class RecommendationTests(unittest.TestCase):
    def setUp(self):
        self.settings = {
            "acquisitionSettings": {"acquisitionType": "WAIVERS_TRADITIONAL",
                                    "acquisitionLimit": -1, "matchupAcquisitionLimit": 3,
                                    "matchupLimitPerScoringPeriod": True,
                                    "waiverProcessDays": ["SUNDAY"], "waiverProcessHour": 8,
                                    "waiverHours": 24, "isUsingAcquisitionBudget": False},
            "rosterSettings": {"lineupSlotCounts": {"0": 1, "11": 3},
                               "positionLimits": {"5": 4}},
        }
        self.snapshot = {"league_id": 1, "team_id": 5, "season": 2027, "period": 2,
                         "observed_at": "2026-12-04"}
        self.backtest = {"7": {"selected": "ridge", "models": [{"model": "ridge", "mae": 2}]},
                         "14": {"selected": "boosting", "models": [{"model": "boosting", "mae": 4}],
                                "trend_check": {"supported rise": {"rows": 10,
                                                                   "future_gain_rate": .7}}}}

    def test_selects_same_position_upgrade_and_protects_injured_roster(self):
        roster = [
            player(1, "Low scorer", "ROSTER", [0, 11], 10, 20),
            player(2, "Injured star", "ROSTER", [0, 11], 12, 24, injury="OUT", report="Out"),
        ]
        available = [
            player(3, "Better guard", "FREEAGENT", [0, 11], 30, 80),
            player(4, "Other guard", "WAIVERS", [0, 11], 20, 60),
        ]
        available[0]["forecasts"][14]["trend"] = "unconfirmed rise"
        result = build_recommendations(roster, available, self.settings, self.backtest,
                                       self.snapshot, "2026-12-04")
        add = result["summary"]["recommendations"][0]
        self.assertEqual((add["player"], add["replaces"], add["type"]),
                         ("Better guard", "Low scorer", "long_term"))
        self.assertEqual(add["expected_gain_14d"], 60)
        self.assertTrue(any("unconfirmed rise" in risk for risk in add["risks"]))
        ranked = result["summary"]["ranked_adds"]
        self.assertEqual([(item["rank"], item["player"]) for item in ranked],
                         [(1, "Better guard"), (2, "Other guard")])
        self.assertIn("Injured star", [item["player"] for item in result["summary"]["holds"]])
        self.assertFalse(result["transactions_executed"])

    def test_does_not_recommend_injured_adds_or_position_mismatches(self):
        roster = [player(1, "Center", "ROSTER", [4, 11], 10, 20)]
        available = [
            player(2, "Guard", "FREEAGENT", [0, 11], 40, 100),
            player(3, "Injured center", "WAIVERS", [4, 11], 40, 100,
                   injury="DAY_TO_DAY", report="Day-To-Day"),
        ]
        result = build_recommendations(roster, available, self.settings, self.backtest,
                                       self.snapshot, "2026-12-04")
        self.assertEqual(result["summary"]["recommendations"], [])
        self.assertEqual(len(result["summary"]["holds"]), 1)
        self.assertTrue(any(item["player"] == "Injured center"
                            for item in result["summary"]["watchlist"]))
        self.assertIn("transaction_level_backtest_available",
                      result["historical_backtest"])

    def test_season_hold_is_protected_from_a_short_horizon_drop(self):
        roster = [player(1, "Season core", "ROSTER", [0], 10, 20)]
        available = [player(2, "Streamer", "FREEAGENT", [0], 40, 35)]
        protected = [{"player_id": 1, "remaining_lineup_value": 400}]
        report = build_recommendations(roster, available, self.settings, self.backtest,
                                       self.snapshot, "2026-12-04", protected)
        self.assertEqual(report["summary"]["ranked_adds"], [])
        self.assertIn("400.0 projected usable lineup points", report["summary"]["holds"][0]["reason"])

    def test_short_term_stream_is_labeled_when_14_day_gain_reverses(self):
        roster = [player(1, "Roster guard", "ROSTER", [0, 11], 10, 100)]
        available = [player(2, "Streaming guard", "WAIVERS", [0, 11], 30, 80)]
        result = build_recommendations(roster, available, self.settings, self.backtest,
                                       self.snapshot, "2026-12-04")
        add = result["summary"]["recommendations"][0]
        self.assertEqual(add["type"], "short_term_stream")
        self.assertEqual(add["expected_gain_14d"], -20)
        self.assertTrue(any("reverses" in risk for risk in add["risks"]))

    def test_temporary_vacancy_stays_a_stream_and_explains_the_driver(self):
        roster = [player(1, "Roster guard", "ROSTER", [0], 10, 20)]
        candidate = player(2, "Replacement", "FREEAGENT", [0], 30, 80)
        candidate["forecasts"][14].update(
            opportunity="temporary vacancy", opportunity_drivers="Absent starter",
            emerging_candidate="true", injury_review="false")
        result = build_recommendations(roster, [candidate], self.settings, self.backtest,
                                       self.snapshot, "2026-12-04")
        add = result["summary"]["recommendations"][0]
        self.assertEqual(add["type"], "short_term_stream")
        self.assertIn("Absent starter", " ".join(add["risks"]))

        candidate["forecasts"][7]["forecast"] = "14"
        result = build_recommendations(roster, [candidate], self.settings, self.backtest,
                                       self.snapshot, "2026-12-04")
        self.assertEqual(result["summary"]["recommendations"], [])
        self.assertIn("Absent starter", result["summary"]["watchlist"][0]["reason"])

    def test_model_injury_review_overrides_stale_tag_and_protects_inferred_absences(self):
        absent = player(1, "Absent guard", "ROSTER", [0], 5, 10)
        cleared = player(2, "Cleared guard", "FREEAGENT", [0], 30, 80, injury="OUT")
        active = player(3, "Active guard", "ROSTER", [0], 10, 20)
        absent["forecasts"][14].update(
            injury_review="true", next_game_play_probability=".2", availability_evidence="observed absence")
        cleared["forecasts"][14]["injury_review"] = "false"
        result = build_recommendations([absent, active], [cleared], self.settings, self.backtest,
                                       self.snapshot, "2026-12-04")
        self.assertEqual(result["summary"]["recommendations"][0]["replaces"], "Active guard")
        self.assertIn("20%", result["summary"]["holds"][0]["reason"])


    def test_illegal_center_swap_and_locked_drops_are_excluded(self):
        self.settings["rosterSettings"]["positionLimits"] = {"5": 1}
        guard = player(1, "Guard", "ROSTER", [0, 4], 10, 20)
        center = {**player(2, "Roster center", "ROSTER", [4], 45, 80),
                  "primary_position": 5, "drop_blocked": True}
        candidate = {**player(3, "Free center", "FREEAGENT", [0, 4], 60, 110),
                     "primary_position": 5}
        result = build_recommendations([guard, center], [candidate], self.settings, self.backtest,
                                       self.snapshot, "2026-12-04")
        self.assertEqual(result["summary"]["ranked_adds"], [])
        self.assertTrue(any("blocks a verified drop" in row["reason"] for row in result["summary"]["holds"]))
        center["drop_blocked"] = False
        result = build_recommendations([guard, center], [candidate], self.settings, self.backtest,
                                       self.snapshot, "2026-12-04")
        self.assertEqual(result["summary"]["recommendations"][0]["drop_player_id"], 2)

    def test_healthy_ir_blocks_replacements(self):
        guard = player(1, "Guard", "ROSTER", [0], 10, 20)
        reserve = {**player(2, "Healthy reserve", "ROSTER", [0], 15, 30), "slot": 13}
        candidate = player(3, "Free guard", "FREEAGENT", [0], 60, 110)
        result = build_recommendations([guard, reserve], [candidate], self.settings, self.backtest,
                                       self.snapshot, "2026-12-04")
        self.assertEqual(result["summary"]["ranked_adds"], [])
        self.assertIn("healthy player in IR", result["league_constraints"]["note"])


if __name__ == "__main__":
    unittest.main()
