"""Small synthetic contract fixtures, confined to an in-memory test database."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from foundation import http, league, public, store


def player(pid, status="FREEAGENT"):
    return {"status": status, "player": {"id": pid, "fullName": f"Fixture {pid}", "eligibleSlots": [0]}}


def league_page():
    return {"id": 7, "seasonId": 2027, "scoringPeriodId": 9,
            "settings": {"size": 3, "scoringSettings": {
                "scoringItems": [{"statId": 0, "points": 1.5}]}},
            "teams": [
                {"id": 5, "name": "Eagles", "abbrev": "EGL", "roster": {"entries": [
                    {"lineupSlotId": 0, "playerPoolEntry": player(10, "ONTEAM")}]}},
                {"id": 8, "name": "Rivals", "abbrev": "RIV", "roster": {"entries": [
                    {"lineupSlotId": 13, "playerPoolEntry": player(20, "ONTEAM")}]}},
                {"id": 9, "name": "Empty Team", "roster": {"entries": []}},
            ]}


def game(gid):
    return (gid, 2027, f"2026-11-{gid:02}T00:00:00+00:00", 1, "H", 2, "A", "STATUS_FINAL", 1)


def line(gid, pts, dnp=False):
    return (gid, 10, "Fixture 10", 1, True, dnp, None if dnp else 30, pts, *([None] * 15))


class LeagueTests(unittest.TestCase):
    def test_paged_pool_roster_and_rules(self):
        def get(url, headers):
            if "mRoster" in url:
                return league_page()
            self.assertIn("scoringPeriodId=9", url)
            f = json.loads(headers["x-fantasy-filter"])["players"]
            self.assertEqual(f["filterStatus"]["value"], ["FREEAGENT", "WAIVERS"])
            return {"players": [player(11), player(12, "WAIVERS")][f["offset"]:f["offset"] + f["limit"]]}
        snapshot = league.league_snapshot(2027, 7, 5, get, {}, 1)
        self.assertEqual(snapshot.period, 9)
        self.assertEqual(snapshot.scoring["scoringItems"][0]["points"], 1.5)
        self.assertEqual(snapshot.settings["scoringSettings"], snapshot.scoring)
        self.assertEqual([(p[0], p[2]) for p in snapshot.players],
                         [(10, "ROSTER"), (11, "FREEAGENT"), (12, "WAIVERS")])
        self.assertEqual(snapshot.teams, [(5, "Eagles", "EGL"), (8, "Rivals", "RIV"),
                                          (9, "Empty Team", None)])
        self.assertEqual([(r[0], r[1], r[3]) for r in snapshot.roster_entries],
                         [(5, 10, 0), (8, 20, 13)])

    def test_partial_league_and_opponent_listed_in_player_pool_are_rejected(self):
        incomplete = league_page()
        incomplete["teams"].pop()
        with self.assertRaisesRegex(http.SourceError, "missing or repeated teams"):
            league.league_snapshot(2027, 7, 5, lambda *args: incomplete, {})

        def get(url, headers):
            return league_page() if "mRoster" in url else {"players": [player(20)]}
        with self.assertRaisesRegex(http.SourceError, "Overlapping"):
            league.league_snapshot(2027, 7, 5, get, {})

    def test_repeated_page_rejected(self):
        def get(url, headers):
            return league_page() if "mRoster" in url else {"players": [player(11)]}
        with self.assertRaisesRegex(http.SourceError, "Overlapping"):
            league.league_snapshot(2027, 7, 5, get, {}, 1)

    def test_season_guard(self):
        with self.assertRaisesRegex(http.SourceError, "season"):
            league.league_snapshot(2026, 7, 5, lambda *args: league_page(), {})

    def test_pool_snapshot_cannot_cross_scoring_periods(self):
        def get(url, headers):
            return league_page() if "mRoster" in url else {"players": [], "scoringPeriodId": 999}
        with self.assertRaisesRegex(http.SourceError, "does not match the league snapshot"):
            league.league_snapshot(2027, 7, 5, get, {})

    def test_credentials(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", {}, clear=True):
            path = Path(tmp, ".env")
            self.assertEqual(http.fantasy_cookie(path), {})
            path.write_text("SWID=test\n")
            with self.assertRaises(http.SourceError):
                http.fantasy_cookie(path)
            path.write_text("SWID=test\nESPN_S2=example==\n")
            with patch.dict("os.environ", {"SWID": "override"}):
                self.assertEqual(http.fantasy_cookie(path), {"Cookie": "espn_s2=example==; SWID=override"})
            with self.assertRaises(http.SourceError):
                http.fetch(http.SITE, http.fantasy_cookie(path))


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.db = store.connect(":memory:")
        self.addCleanup(self.db.close)

    def test_resume_and_correction_window(self):
        from datetime import date
        archive = (1, 2026, *game(1)[2:])
        self.enterContext(patch.object(public, "now", return_value="2026-12-04T12:00:00+00:00"))
        with patch.object(public, "schedule", return_value=[archive]) as schedule, \
                patch.object(public, "boxscore", return_value=([line(1, 8)], [])) as box:
            for _ in range(2):
                store.sync_games(self.db, 2026, date(2026, 12, 4))
            self.assertEqual(box.call_count, 1)
            self.assertEqual(schedule.call_count, 1)
            with self.db:
                self.db.execute("UPDATE games SET tipoff='2026-12-03',box_fetched_at='2026-12-03'")
            store.sync_games(self.db, 2026, date(2026, 12, 4))
            self.assertEqual(box.call_count, 2)
            self.assertEqual(self.db.execute("select count(*) from player_games").fetchone()[0], 1)

    def test_atomic_game_replacement(self):
        store.save_schedule(self.db, 2027, [game(1)])
        store.save_box(self.db, 1, ([line(1, 4)], []))
        with self.assertRaises(sqlite3.IntegrityError):
            store.save_box(self.db, 1, ([line(1, 8)] * 2, []))
        self.assertEqual(self.db.execute("SELECT pts FROM player_games").fetchone()[0], 4)

    def test_only_prior_appearances_enter_features(self):
        store.save_schedule(self.db, 2027, [game(i) for i in range(1, 9)])
        for i in range(1, 9):
            store.save_box(self.db, i, ([line(i, None if i == 2 else i, i == 2)], []))
        rows = self.db.execute("SELECT game_id,prior_games,prior5_pts FROM player_trends ORDER BY game_id").fetchall()
        self.assertEqual(rows[0], (1, 0, None))
        self.assertEqual(rows[1], (3, 1, 1))
        self.assertEqual(rows[-1], (8, 5, 5))
        store.save_schedule(self.db, 2027, [game(1)])
        self.assertEqual(self.db.execute("SELECT count(*) FROM player_trends").fetchone()[0], 1)

    def test_league_snapshot_rollback(self):
        rows = [(10, "Fixture", "ROSTER", 0, "[0]", None)]
        teams = [(5, "Eagles", "EGL")]
        roster = [(5, 10, "Fixture", 0, "[0]", None)]
        valid = league.LeagueSnapshot(9, {}, {}, rows, teams, roster)
        with patch.object(league, "league_snapshot", return_value=valid):
            store.sync_league(self.db, 2027, 7, 5)
        invalid = league.LeagueSnapshot(10, {}, {}, rows, teams, roster * 2)
        with patch.object(league, "league_snapshot", return_value=invalid):
            with self.assertRaises(sqlite3.IntegrityError):
                store.sync_league(self.db, 2027, 7, 5)
        self.assertEqual(self.db.execute("SELECT period FROM league_snapshots").fetchall(), [(9,)])
        self.assertEqual(self.db.execute("SELECT team_name FROM fantasy_teams").fetchall(), [("Eagles",)])
        self.assertEqual(self.db.execute("SELECT player_id FROM fantasy_roster_entries").fetchall(), [(10,)])

    def test_snapshot_history_and_missing_injury_id(self):
        page = {"season": {"year": 2027}, "timestamp": "2026-11-12T10:00Z",
                "injuries": [{"id": "1", "injuries": [{"id": "9", "status": "Out",
                    "date": "2026-11-11T00:00Z", "athlete": {"displayName": "Fixture"}}]}]}
        first = public.injury_report(2027, lambda url: page)
        with patch.object(public, "injury_report", return_value=first):
            store.sync_injuries(self.db, 2027)
            store.sync_injuries(self.db, 2027)
        with patch.object(public, "injury_report", return_value=("2026-11-13T10:00:00+00:00", [])):
            store.sync_injuries(self.db, 2027)
        self.assertEqual(self.db.execute("SELECT count(*) FROM injury_snapshots").fetchone()[0], 2)
        self.assertEqual(self.db.execute("SELECT player_id FROM injuries").fetchall(), [(None,)])


class PublicTests(unittest.TestCase):
    def test_statline_uses_labels_and_distinguishes_zero(self):
        labels = "PTS REB AST STL BLK TO MIN FG 3PT FT PF".split()
        values = "9 0 1 0 0 2 21:30 3-8 1-3 2-2 --".split()
        stats = public.statline(labels, values)
        self.assertEqual(stats, [21.5, 9, 0, 1, 0, 0, 2, 3, 8, 1, 3, 2, 2, None, None, None, None])
        with self.assertRaises(http.SourceError):
            public.statline(labels, values[:-1])

    def test_unidentified_dnp_is_preserved(self):
        labels = "PTS REB AST STL BLK TO MIN FG 3PT FT".split()
        athlete = {"athlete": {"id": "9", "displayName": "Fixture"}, "didNotPlay": False,
                   "stats": "1 0 0 0 0 0 4 0-0 0-0 1-1".split()}
        unknown = {"athlete": {"shortName": "Unknown"}, "didNotPlay": True, "stats": []}
        header = {"id": 1, "season": {"year": 2027},
                  "competitions": [{"status": {"type": {"completed": True}}}]}
        groups = [{"team": {"id": t}, "statistics": [{"labels": labels, "athletes": [
            dict(athlete, athlete={"id": t, "displayName": "Fixture"}), unknown]}]} for t in (1, 2)]
        rows, unresolved = public.boxscore((1, 2027, 1, 2), lambda url: {
            "header": header, "boxscore": {"players": groups}})
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(unresolved), 2)
        self.assertTrue(json.loads(unresolved[0][-1])["entry"]["didNotPlay"])


if __name__ == "__main__":
    unittest.main()
