"""Load a coherent dashboard snapshot from the local learning pipeline."""
from contextlib import closing
from datetime import datetime
from functools import lru_cache
import json
from pathlib import Path
import sqlite3

import pandas as pd

from dashboard import combine_forecasts, forecast_version, inputs_stale, league_rosters, report_version
from foundation.config import manager
from forecast.injury_board import read_injury_archive
from streaming.espn import NBA_TIME

ROOT = Path(__file__).resolve().parents[1]
FILES = ("fantasy.sqlite", "fantasy.sqlite-wal", "forecasts/players.csv",
         "forecasts/evaluation.json", "forecasts/injury_watch.csv",
         "recommendations.json", "streaming.json", "matchup.json", "trades.json")


def load_data(folder):
    fingerprints = []
    for name in FILES:
        try:
            stats = (folder / name).stat()
            fingerprints.append((stats.st_ino, stats.st_mtime_ns, stats.st_size))
        except FileNotFoundError:
            fingerprints.append(None)
    now = datetime.now(NBA_TIME)
    return _load_data(folder, manager(), tuple(fingerprints), now.replace(second=0, microsecond=0))


@lru_cache(maxsize=3)
def _load_data(folder, selected, fingerprints, minute):
    db_path, forecasts_dir = folder / "fantasy.sqlite", folder / "forecasts"
    watch_path = forecasts_dir / "injury_watch.csv"
    if not db_path.is_file():
        return None
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        snapshot = db.execute("""
            SELECT id, observed_at, league_id, season, team_id, period,
                   settings_json, scoring_json
            FROM league_snapshots
            WHERE league_id=? AND team_id=? AND season=?
            ORDER BY observed_at DESC, id DESC LIMIT 1
            """, selected).fetchone()
        if snapshot is None:
            return {"snapshot": None}
        players = pd.read_sql_query("""
            SELECT player_id, player, status, slot, positions_json, injury_status
            FROM fantasy_players WHERE snapshot_id=? ORDER BY status, player
            """, db, params=(snapshot["id"],))
        fantasy_teams, fantasy_rosters = league_rosters(db, snapshot["id"])
        latest_injury = db.execute("""
            SELECT observed_at FROM injury_snapshots
            WHERE season=? ORDER BY observed_at DESC, id DESC LIMIT 1
        """, (selected.season,)).fetchone()
        schedule_fetched = db.execute("SELECT fetched_at FROM schedule_sync WHERE season=?",
                                      (selected.season,)).fetchone()
        injuries = read_injury_archive(db, snapshot["season"], datetime.now(NBA_TIME))
    errors = []
    now = datetime.now(NBA_TIME)
    sources = tuple(stamp[0] if stamp else None for stamp in (latest_injury, schedule_fetched))
    forecasts, version = pd.DataFrame(), None
    forecast_path = forecasts_dir / "players.csv"
    if forecast_path.is_file():
        try:
            frame = pd.read_csv(forecast_path)
            if frame.duplicated(["player_id", "horizon"]).any():
                raise ValueError("duplicate player and horizon")
            version = forecast_version(frame)
            forecasts = frame
        except (OSError, ValueError, KeyError, TypeError):
            errors.append("Forecast rows are incomplete or belong to different runs.")
    forecast_stale = inputs_stale(version, snapshot["id"], now, sources)

    def json_report(path, *fields, historical=False):
        if not path.is_file():
            return {}, False
        try:
            report = json.loads(path.read_text())
            if not isinstance(report, dict) or set(fields) - report.keys():
                raise ValueError("Missing report fields")
            if historical:
                # Legacy evaluation files lacked an issuance stamp.
                if "forecast_at" in report and report_version(report) != version:
                    raise ValueError("Evaluation comes from a different forecast")
                return report, False
            issued = report_version(report)
            return report, forecast_stale or issued != version
        except (OSError, ValueError, KeyError, TypeError):
            errors.append(f"{path.stem.capitalize()} report is unreadable or incomplete.")
            return {}, False

    evaluation, _ = json_report(forecasts_dir / "evaluation.json", "7", "14", historical=True)
    recommendations, recommendation_stale = json_report(folder / "recommendations.json", "summary", "league")
    streaming, streaming_stale = json_report(folder / "streaming.json", "generated_at", "plans", "acquisitions")
    matchup, matchup_stale = json_report(folder / "matchup.json", "generated_at", "current")
    trades, trades_stale = json_report(folder / "trades.json", "generated_at", "players", "window", "season_strategy")
    watch = pd.DataFrame()
    if watch_path.is_file():
        try:
            frame = pd.read_csv(watch_path)
            if "forecast_at" in frame and not frame.empty and forecast_version(frame) != version:
                raise ValueError("Injury watch comes from a different forecast")
            watch = frame
        except (OSError, ValueError, KeyError, TypeError):
            errors.append("The injury watch could not be matched to the forecast.")
    return {
        "snapshot": dict(snapshot),
        "players": combine_forecasts(players, forecasts if not forecast_stale else forecasts.iloc[:0]),
        "fantasy_teams": fantasy_teams,
        "fantasy_rosters": fantasy_rosters,
        "forecasts": forecasts,
        "injury_watch": watch,
        "injury_reports": injuries,
        "evaluation": evaluation,
        "recommendations": recommendations,
        "recommendations_stale": recommendation_stale,
        "streaming": streaming,
        "streaming_stale": streaming_stale,
        "matchup": matchup,
        "matchup_stale": matchup_stale,
        "trades": trades,
        "trades_stale": trades_stale,
        "forecast_stale": forecast_stale,
        "forecast_at": version[0] if version else None,
        "latest_injury_at": sources[0],
        "schedule_fetched_at": sources[1],
        "report_errors": errors,
    }
