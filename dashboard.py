"""Data helpers shared by the local dashboard and analyst."""
from contextlib import closing
from datetime import datetime, timedelta
import json
import sqlite3
from pathlib import Path

import pandas as pd

from forecast.__main__ import score
from recommendations.decision import decision_expired, matchup_decision
from streaming.espn import NBA_TIME

POSITIONS = {0: "PG", 1: "SG", 2: "SF", 3: "PF", 4: "C", 5: "G", 6: "F"}
LINEUP_SLOTS = {**POSITIONS, 7: "SG/SF", 8: "G/F", 9: "PF/C", 10: "F/C",
                11: "Utility", 12: "Bench", 13: "IR", 15: "Rookie"}


def report_version(record):
    """Return a timestamp and league snapshot identity shared by the decision reports."""
    stamp = datetime.fromisoformat(record["forecast_at"])
    if stamp.tzinfo is None:
        raise ValueError("Forecast timestamp has no timezone")
    return stamp, int(record["league_snapshot_id"])


def forecast_version(frame):
    if frame.empty:
        return None
    fields = ["forecast_at", "league_snapshot_id"]
    versions = frame[fields].drop_duplicates()
    if len(versions) != 1:
        raise ValueError("Rows belong to multiple forecast runs")
    return report_version(versions.iloc[0])


def inputs_stale(version, snapshot_id, now, source_times=()):
    if version is None:
        return True
    issued, owner = version
    return (owner != snapshot_id or issued > now
            or issued.astimezone(NBA_TIME).date() != now.astimezone(NBA_TIME).date()
            or now - issued > timedelta(hours=3)
            or any(datetime.fromisoformat(stamp) > issued for stamp in source_times if stamp))


def current_roster_decision(data, now):
    report = data.get("matchup")
    if not report or data.get("matchup_stale"):
        return None
    version = report_version(report)
    sources = (data.get("latest_injury_at"), data.get("schedule_fetched_at"))
    if (version[0] != data.get("forecast_at")
            or inputs_stale(version, data["snapshot"]["id"], now, sources)):
        return None
    decision = matchup_decision(report)
    return None if decision_expired(decision, now) else decision


def position_labels(value):
    try:
        slots = json.loads(value or "[]") if isinstance(value, str) else value or []
    except (TypeError, json.JSONDecodeError):
        return "-"
    return ", ".join(POSITIONS[slot] for slot in slots if slot in POSITIONS) or "-"


def league_rosters(db, snapshot_id):
    """Read the fantasy team directory and player assignments for one league snapshot."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='fantasy_teams' AND type='table'").fetchone():
        return pd.DataFrame(), pd.DataFrame()
    teams = pd.read_sql_query("""
        SELECT t.team_id, t.team_name, t.abbreviation, COUNT(r.player_id) AS roster_size
        FROM fantasy_teams t
        LEFT JOIN fantasy_roster_entries r ON r.snapshot_id=t.snapshot_id AND r.team_id=t.team_id
        WHERE t.snapshot_id=?
        GROUP BY t.team_id, t.team_name, t.abbreviation
        ORDER BY t.team_name COLLATE NOCASE, t.team_id
    """, db, params=(snapshot_id,))
    rosters = pd.read_sql_query("""
        SELECT r.team_id, t.team_name, r.player_id, r.player, r.slot, r.positions_json, r.injury_status
        FROM fantasy_roster_entries r JOIN fantasy_teams t USING (snapshot_id, team_id)
        WHERE r.snapshot_id=?
        ORDER BY t.team_name COLLATE NOCASE, r.team_id, r.slot, r.player COLLATE NOCASE
    """, db, params=(snapshot_id,))
    rosters["lineup_slot"] = rosters.slot.map(lambda slot: LINEUP_SLOTS.get(slot, f"Slot {slot}"))
    rosters["positions"] = rosters.positions_json.map(position_labels)
    return teams, rosters


def combine_forecasts(players, forecasts):
    """Join the latest league snapshot to the model's separate horizon rows."""
    result = players.copy()
    result["positions"] = result["positions_json"].map(position_labels)
    if "player_id" not in forecasts or forecasts.empty:
        return result
    horizons = {
        7: ("7d", ("forecast", "lower80", "upper80", "games", "volatility15",
                   "uncertainty_group", "interval_method", "uncertainty_half_width")),
        14: ("14d", ("forecast", "lower80", "upper80", "games", "trend",
                     "emerging_candidate", "injury_review", "if_next_game_missed",
                     "volatility15", "uncertainty_group", "interval_method",
                     "uncertainty_half_width", "role_shift", "production_shift",
                     "opportunity", "opportunity_drivers", "next_game_play_probability",
                     "next_game_minutes_if_playing", "next_game_workload_factor",
                     "availability_evidence", "consecutive_misses", "returning", "report",
                     "next_game_play_low", "next_game_play_high",
                     "injury_detail", "injury_observed_at", "teammate_minutes_delta",
                     "teammate_involvement_delta", "injury_reported_at", "injury_expected_return",
                     "injury_source_url", "probability_basis", "opportunity_lift_games", "opportunity_confidence",
                     "confirmed_absence_driver", "next_game_opportunity_points_delta", "pbp_games",
                     "pbp_minutes", "pbp_closing_minutes", "pbp_garbage_minutes")),
    }
    for number, (horizon, fields) in horizons.items():
        fields = (*fields, "expected_games", "opportunity_adjustment")
        selected = forecasts.loc[forecasts["horizon"] == number].copy()
        if selected.empty:
            continue
        rename = {
            "forecast": f"points_{horizon}",
            "lower80": f"low_{horizon}",
            "upper80": f"high_{horizon}",
            "games": f"games_{horizon}",
            "trend": f"trend_{horizon}",
            "emerging_candidate": "emerging_candidate",
            "injury_review": "injury_review",
            "if_next_game_missed": "if_next_game_missed_14d",
        }
        for field in ("volatility15", "uncertainty_group", "interval_method",
                      "uncertainty_half_width", "expected_games", "opportunity_adjustment"):
            rename[field] = f"{field}_{horizon}"
        if number == 14:
            rename.update({"role_shift": "role_shift_14d",
                           "production_shift": "production_shift_14d"})
        source_columns = ["player_id"] + [field for field in fields if field in selected]
        result = result.merge(
            selected[source_columns].rename(columns=rename),
            on="player_id", how="left", validate="one_to_one")
    for column in ("points_7d", "low_7d", "high_7d", "games_7d",
                   "points_14d", "low_14d", "high_14d", "games_14d",
                   "if_next_game_missed_14d", "volatility15_7d",
                   "uncertainty_half_width_7d", "volatility15_14d",
                   "uncertainty_half_width_14d", "expected_games_7d", "expected_games_14d",
                   "opportunity_adjustment_7d", "opportunity_adjustment_14d",
                   "next_game_play_probability", "next_game_minutes_if_playing",
                   "next_game_play_low", "next_game_play_high",
                   "next_game_workload_factor", "consecutive_misses",
                   "teammate_minutes_delta", "teammate_involvement_delta", "opportunity_lift_games",
                   "next_game_opportunity_points_delta", "pbp_games", "pbp_minutes",
                   "pbp_closing_minutes", "pbp_garbage_minutes"):
        if column in result:
            result[column] = pd.to_numeric(result[column], errors="coerce")
    if "emerging_candidate" in result:
        result["emerging_candidate"] = (
            result["emerging_candidate"].astype(str).str.lower().isin(("true", "1", "yes")))
    return result


def player_history(db_path, player_id, scoring_rules):
    """Return observed game-by-game points using the current league scoring rules."""
    path = Path(db_path).resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        history = pd.read_sql_query("""
            SELECT g.season, g.tipoff, g.game_id, p.player_id, p.player, p.dnp,
                   p.minutes, p.pts, p.reb, p.ast, p.stl, p.blk, p.turnovers,
                   p.fga, p.ftm, p.fta, p.three_pm
            FROM player_games p JOIN games g USING (game_id)
            WHERE p.player_id=? AND g.listed=1 AND g.final=1 AND g.box_fetched_at IS NOT NULL
            ORDER BY g.tipoff, g.game_id
            """, db, params=(int(player_id),))
    if history.empty:
        return history
    history["fantasy_points"] = score(history, scoring_rules)
    history["game_date"] = (
        pd.to_datetime(history["tipoff"], utc=True)
        .dt.tz_convert("America/New_York").dt.date)
    history["rolling5"] = history.groupby("season")["fantasy_points"].transform(
        lambda values: values.rolling(5, min_periods=1).mean())
    return history
