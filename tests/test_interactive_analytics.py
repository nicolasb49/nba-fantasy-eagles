from contextlib import closing
from datetime import datetime
import json
import unittest

import pandas as pd

from forecast.injury import status_conflict, wilson_interval
from forecast.injury_board import filter_injuries, injury_index, read_injury_archive, source_state
from forecast.rotation_analytics import Archive, Stint, period_start, substitution_counts, summarize
from foundation.store import connect
from recommendations.absence import rank_absence_watch, watch_actions
from web.rotations import _timeline


NOW = datetime.fromisoformat("2026-12-08T13:00:00+00:00")
TIPOFF = "2026-12-09T01:00:00+00:00"
ROSTER = [
    {"player_id": 1, "player": "Local player", "status": "ROSTER", "injury_status": "ACTIVE"},
    {"player_id": 3, "player": "Future sleeper", "status": "FREEAGENT", "injury_status": "DTD"},
]


def report(pid, status, **changes):
    return {"player_id": pid, "player": f"Player {pid}", "current": True, "status": status,
            "reported_at": "2026-12-08T10:00:00+00:00", "observed_at": "2026-12-08T11:00:00+00:00",
            "next_game": TIPOFF, **changes}


class InteractiveAnalyticsTests(unittest.TestCase):
    def test_situation_gate_and_overtime_clock(self):
        stints = [
            Stint(4, 0, 420, (1, 2, 3, 4, 5), "other", 2, 10, 9),
            Stint(4, 420, 720, (6, 2, 3, 4, 5), "closing", 1, 8, 8),
            Stint(5, 0, 300, (6, 2, 3, 4, 5), "closing", 0, 5, 0),
        ]
        swaps = [(4, 420, 6, 1), (4, 180, 2, 7), (4, 720, 1, 6)]
        self.assertEqual(substitution_counts(stints, swaps, "closing"), {(1, 6): 1})
        self.assertEqual(substitution_counts(stints, swaps, "all")[(6, 1)], 1)
        totals, filtered, closing, garbage, lineups = summarize(stints, "closing")
        self.assertEqual((totals[1], filtered[1], closing[6], garbage[6]), (420, 0, 600, 0))
        self.assertEqual(lineups[(6, 2, 3, 4, 5)], 600)
        self.assertEqual(period_start(5), 2880)
        graph = _timeline(stints, {}, list(totals), "closing")
        self.assertIn("OT1", graph["spec"]["layout"]["xaxis"]["ticktext"])
        self.assertEqual(graph["spec"]["layout"]["xaxis"]["range"], [0, 53])

    def test_archive_uses_nba_date_and_rejects_stale_box_revision(self):
        with closing(connect(":memory:")) as db:
            db.execute("""
                INSERT INTO games VALUES (9,2027,'2026-12-08T02:00:00+00:00',4,'CHI',2,'BOS',
                                          'STATUS_FINAL',1,1,'snapshot','box-v1')
            """)
            db.execute("INSERT INTO rotation_games VALUES (9,'box-v1','now','validated','https://fixture',NULL)")
            five = json.dumps([1, 2, 3, 4, 5])
            db.execute("INSERT INTO rotation_stints VALUES (9,0,1,0,720,0,0,0,?,?,101,95)", (five, five))
            db.execute("INSERT INTO rotation_substitutions VALUES (9,100,4,1,46,6,1)")
            archive = Archive(db, NOW)
            games = archive.team_games(4, "2026-12-07", "2026-12-07")
            self.assertEqual([game.id for game in games], [9])
            stints, swaps, _ = archive.read(4, games)
            self.assertEqual(stints[9][0].scored, 101)
            self.assertEqual(swaps[9], [(1, 46, 6, 1)])
            db.execute("UPDATE games SET box_fetched_at='box-v2'")
            self.assertEqual(Archive(db, NOW).games, [])

    def test_injury_scopes_conflicts_and_fixture_bound_probability(self):
        data = {
            "snapshot": {"team_id": 5, "observed_at": "2026-12-08T12:00:00+00:00"},
            "players": pd.DataFrame(ROSTER),
            "fantasy_rosters": pd.DataFrame([{"team_id": 6, "team_name": "Other", "player_id": 2,
                                              "player": "League player", "injury_status": "OUT"}]),
            "injury_reports": {1: report(1, "Out"), 2: report(2, "Out", current=False),
                               3: report(3, "Questionable"), 4: report(4, "Out", later_appearance="yesterday")},
            "forecasts": pd.DataFrame([
                {"player_id": pid, "horizon": 14, "next_game_tipoff": TIPOFF, "next_game_play_probability": .7,
                 "next_game_play_low": .6, "next_game_play_high": .8} for pid in (1, 2, 3, 4)
            ]),
        }
        board = injury_index(data, NOW)
        self.assertEqual([row["player_id"] for row in filter_injuries(board, "mine", "conflict")], [1])
        self.assertEqual([row["player_id"] for row in filter_injuries(board, "league", "outdated")], [2])
        self.assertIsNone(board[1]["probability"])
        self.assertIsNone(board[2]["probability"])
        self.assertEqual((board[3]["probability"], board[3]["low"], board[3]["high"]), (.7, .6, .8))
        self.assertTrue(board[4]["later"])
        self.assertFalse(board[4]["confirmed"])
        data["forecasts"].loc[:, "next_game_tipoff"] = "2026-12-08T11:00:00+00:00"
        self.assertIsNone(injury_index(data, NOW)[3]["probability"])
        self.assertTrue(status_conflict("Out", "DTD"))
        self.assertFalse(status_conflict("Day-To-Day", "Questionable"))
        low, high = wilson_interval(6, 10)
        self.assertLess(low, .6)
        self.assertGreater(high, .6)

    def test_archive_keeps_withdrawn_report_and_marks_newer_appearance(self):
        with closing(connect(":memory:")) as db:
            db.executemany("INSERT INTO injury_snapshots VALUES (?,?,?,2027)", [
                (1, "2026-12-08T08:00:00+00:00", "2026-12-08T07:00:00+00:00"),
                (2, "2026-12-08T12:00:00+00:00", "2026-12-08T11:00:00+00:00"),
            ])
            db.execute("INSERT INTO injuries VALUES (1,'report',5,'Player',1,'Out','2026-12-08T06:00:00+00:00','Ankle')")
            db.execute("""
                INSERT INTO games VALUES (1,2027,'2026-12-08T09:00:00+00:00',1,'A',2,'B',
                    'STATUS_FINAL',1,1,'observed','box')
            """)
            db.execute("INSERT INTO player_games(game_id,player_id,player,team_id,dnp) VALUES (1,5,'Player',1,0)")
            row = read_injury_archive(db, 2027, NOW)[5]
        self.assertFalse(row["current"])
        self.assertTrue(row["later_appearance"])
        self.assertTrue(source_state(row, "ACTIVE", NOW)["outdated"])

    def test_watch_uses_shared_next_move_and_blocks_unverified_absences(self):
        def available(pid, driver, **changes):
            row = {"opportunity": "temporary vacancy", "games": 4, "confirmed_absence_driver_ids": str(driver),
                   "confirmed_absence_driver_names": "Star", "teammate_minutes_delta": 3.,
                   "next_game_opportunity_points_delta": 2., "opportunity_lift_games": 3, **changes}
            return {"player_id": pid, "player": "Candidate " + str(pid), "status": "FREEAGENT",
                    "forecasts": {14: row}}

        rows = rank_absence_watch([available(1, 10), available(2, 20), available(3, 10, confirmed_absence_points=1.),
                                   available(4, "")], {}, lambda _: False, False)
        report = {"summary": {"absence_watch": rows}}
        decision = {"move": {"date": "2026-12-08", "before": TIPOFF,
                             "actions": [{"player_id": 1, "drop": "Roster player"}]}, "acquisitions": 1}
        injuries = {10: {"confirmed": True, "conflict": False}, 20: {"confirmed": True, "conflict": True}}
        actions = watch_actions(report, decision, injuries, stale=False)
        self.assertEqual([(row["player_id"], row["action"]) for row in actions], [(1, "Add"), (2, "Hold"), (3, "Watch")])
        self.assertIn("Paired drop Roster player", actions[0]["reason"])
        self.assertEqual(actions[0]["deadline"], TIPOFF)
        self.assertEqual(actions[2]["points"], 1.)
        self.assertTrue(all(row["action"] == "Hold" for row in watch_actions(report, decision, injuries, stale=True)))
