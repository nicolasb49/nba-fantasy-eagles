"""Contract checks for real playoff boundaries and long-horizon lineup allocation."""
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
import json
import unittest

import pandas as pd

from season_strategy.calendar import resolve_calendar
from season_strategy.io import matching_valuations
from season_strategy.roster import annotate_streaming
from season_strategy.schedule import analyze_schedule
from streaming.espn import NBA_TIME
from trades.analyzer import Analyzer
from trades.valuation import Form, player_projection

NOW = datetime(2026, 12, 4, 12, tzinfo=NBA_TIME)


def settings():
    return {
        "id": 7, "seasonId": 2027, "scoringPeriodId": 46,
        "status": {"firstScoringPeriod": 1, "latestScoringPeriod": 46, "finalScoringPeriod": 167},
        "settings": {"scheduleSettings": {"matchupPeriodCount": 19, "playoffTeamCount": 4,
                                          "matchupPeriods": {"19": [19], "20": [20, 21], "21": [22, 23]}}},
    }


class CalendarTests(unittest.TestCase):
    def test_calendar_confirms_boundary_without_assuming_bracket_teams(self):
        requests = []

        def get(url, headers):
            period = int(parse_qs(urlsplit(url).query)["scoringPeriodId"][0])
            requests.append(period)
            marker = {"matchupPeriodId": 19, "home": {"rosterForCurrentScoringPeriod": {}}}
            return {"scoringPeriodId": period, "schedule": [marker] if period == 139 else []}

        result = resolve_calendar(settings(), NOW, {}, get)
        self.assertEqual(set(requests), {139, 140, 154})
        self.assertEqual(result["fantasy_end"], "2027-04-04")
        self.assertEqual(result["playoff_teams"], 4)
        self.assertFalse(result["bracket_seeded"])
        self.assertEqual([(r["start"], r["end"]) for r in result["rounds"]],
                         [("2027-03-08", "2027-03-21"), ("2027-03-22", "2027-04-04")])

    def test_unverified_boundary_does_not_invent_playoff_dates(self):
        def get(url, headers):
            date = int(parse_qs(urlsplit(url).query)["scoringPeriodId"][0])
            return {"scoringPeriodId": date, "schedule": [
                {"matchupPeriodId": 19, "home": {"rosterForCurrentScoringPeriod": {}}}]}

        result = resolve_calendar(settings(), NOW, {}, get)
        self.assertEqual(result["rounds"], [])
        self.assertIsNotNone(result["playoff_issue"])

    def test_schedule_tracks_light_slates_and_excludes_games_after_fantasy_end(self):
        rows = []
        for offset, sides in [(1, [(1, 2)]), (2, [(1, 3), (2, 4)]), (5, [(1, 4)])]:
            tipoff = NOW + timedelta(days=offset)
            for home, away in sides:
                rows.append(dict(season=2027, status="STATUS_SCHEDULED", tipoff=tipoff.isoformat(),
                                 day=tipoff.date(), home_id=home, away_id=away, home=str(home), away=str(away)))
        calendar = {"fantasy_end": "2026-12-06", "rounds": [
            {"name": "Final", "start": "2026-12-05", "end": "2026-12-06"}]}
        result = analyze_schedule(SimpleNamespace(games=pd.DataFrame(rows), season=2027),
                                  calendar, NOW.date(), NOW)
        one = next(row for row in result["teams"] if row["team_id"] == 1)
        self.assertEqual((one["nba_remaining"], one["fantasy_remaining"], one["playoff_games"]), (3, 2, 2))
        self.assertEqual((one["light_playoff_games"], one["playoff_back_to_backs"]), (2, 1))
        self.assertEqual(result["nba_end"], "2026-12-09")


class SeasonProjectionTests(unittest.TestCase):
    def test_nba_projection_outlasts_fantasy_and_trade_delay_only_masks_trade_window(self):
        form = Form(25., 20., .8, 24., 25., 25., .2, 20, 18)
        rows = [(i, NOW.date() + timedelta(days=offset),
                 (NOW + timedelta(days=offset, hours=3)).isoformat())
                for i, offset in enumerate((0, 1, 30, 95, 119, 122), 1)]
        mock = SimpleNamespace(season=2027, form=lambda *args: form, future={
            (2027, 1): pd.DataFrame(rows, columns=["game_id", "day", "tipoff"])})
        row = dict(player_id=10, nba_team_id=1, lineup_slot=0, injury_status="ACTIVE")
        calendar = {"fantasy_end": "2027-04-04", "rounds": [
            {"name": "Semifinal", "start": "2027-03-08", "end": "2027-03-21"},
            {"name": "Championship", "start": "2027-03-22", "end": "2027-04-04"}]}
        p = player_projection(row, mock, NOW.date(), NOW + timedelta(hours=24),
                              {(10, 1): (36., .8), (10, 2): (20., .8)}, NOW, calendar)
        self.assertNotIn("2026-12-04", p["short"])
        self.assertEqual(p["season"]["2026-12-04"], 36.)
        self.assertEqual((p["season_points"], p["fantasy_points"], p["playoff_points"]), (136., 116., 40.))
        self.assertEqual(p["round_points"], {"Semifinal": 20., "Championship": 20.})


class RosterStrategyTests(unittest.TestCase):
    def test_streaming_balance_values_terminal_roster_with_same_actual_playoff_days(self):
        dates = [(NOW.date() + timedelta(days=i)).isoformat() for i in range(10)]
        players = {
            "1": {"slots": [0], "lineup_slot": 0, "season": {d: 10. for d in dates[1:]}, "long": {},
                  "droppable": True, "locked": False, "default_position": 1, "status": "ROSTER"},
            "2": {"slots": [0], "lineup_slot": None, "season": {dates[0]: 30.}, "long": {},
                  "droppable": True, "locked": False, "default_position": 1, "status": "FREEAGENT",
                  "forecast_quality": "Established", "long_points": 30., "injury_status": "ACTIVE",
                  "player_id": 2},
        }
        valuation = {"players": players, "teams": {"5": {"roster": [1]}},
                     "own_team_id": 5, "rules": {"starters": {0: 1}, "position_caps": {}, "active_capacity": 1},
                     "window": {"dates": dates, "short_days": 3, "long_days": 5, "fantasy_end": dates[-1],
                                "rounds": [{"name": "Final", "start": dates[5], "end": dates[-1]}]}}
        hold = {"days": [{"date": dates[0], "actions": []}], "incremental_points": 0.}
        stream = {"days": [{"date": dates[0], "actions": [{"player_id": 2, "drop_player_id": 1}]}],
                  "incremental_points": 12.}
        report = annotate_streaming({"plans": {"optimizer": stream, "hold": hold}}, valuation)
        self.assertEqual(report["season_balanced_strategy"], "hold")
        self.assertEqual(stream["future_roster"]["season_gain"], -90.)
        self.assertEqual(stream["future_roster"]["playoff_gain"], -50.)
        analyzer = Analyzer(valuation)
        projection = analyzer.lineup([1], use_current=True)
        self.assertEqual(projection["rounds"]["Final"], {"starts": 5, "points": 50.})

    def test_season_annotations_require_matching_forecast_generation(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "trades.json"
            path.write_text(json.dumps({"league_snapshot_id": 7, "forecast_at": "one",
                                        "own_team_id": 5, "season_strategy": {}}))
            self.assertIsNone(matching_valuations(path, 7, "two", 5))
            self.assertIsNone(matching_valuations(path, 8, "one", 5))
            self.assertIsNotNone(matching_valuations(path, 7, "one", 5))
