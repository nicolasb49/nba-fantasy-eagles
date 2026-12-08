"""Reconcile source observations, fantasy designations, and forecast evidence."""
from datetime import datetime, timedelta

import pandas as pd

from foundation.public import INJURY_URL
from .injury import ABSENT, UNCERTAIN, normalize_status, status_conflict
from .opportunity import FRESHNESS


def read_injury_archive(db, season, now):
    cutoff = now.isoformat()
    latest = db.execute("""
        SELECT id,observed_at,source_at FROM injury_snapshots
        WHERE season=? AND julianday(observed_at)<=julianday(?) AND julianday(source_at)<=julianday(?)
        ORDER BY observed_at DESC,id DESC LIMIT 1
    """, (season, cutoff, cutoff)).fetchone()
    if not latest:
        return {}
    metadata = db.execute("SELECT 1 FROM sqlite_master WHERE name='injury_report_metadata'").fetchone()
    fields = ("m.source_url,m.headline,m.injury_type,m.body_side,m.expected_return" if metadata
              else "NULL AS source_url,NULL AS headline,NULL AS injury_type,NULL AS body_side,NULL AS expected_return")
    join = "LEFT JOIN injury_report_metadata m USING(snapshot_id,report_id)" if metadata else ""
    reports = {}
    cursor = db.execute(f"""
        WITH latest AS (
            SELECT i.player_id,i.player,i.team_id,i.status,i.reported_at,i.detail,s.observed_at,
                   s.source_at,s.id AS snapshot_id,{fields},
                   row_number() OVER (PARTITION BY i.player_id
                       ORDER BY s.observed_at DESC,s.id DESC,julianday(i.reported_at) DESC,i.report_id DESC) AS rank
            FROM injuries i JOIN injury_snapshots s ON s.id=i.snapshot_id {join}
            WHERE s.season=? AND i.player_id IS NOT NULL AND julianday(i.reported_at)<=julianday(?)
              AND julianday(s.observed_at)<=julianday(?) AND julianday(s.source_at)<=julianday(?)
        )
        SELECT l.*,(
            SELECT g.tipoff FROM player_games p JOIN games g USING(game_id)
            WHERE p.player_id=l.player_id AND p.team_id=l.team_id AND g.final AND g.listed AND NOT p.dnp
              AND julianday(g.tipoff)>julianday(l.reported_at) AND julianday(g.tipoff)<julianday(?)
            ORDER BY g.tipoff DESC LIMIT 1
        ) AS later_appearance
        FROM latest l WHERE rank=1
    """, (season, cutoff, cutoff, cutoff, cutoff))
    names = [column[0] for column in cursor.description]
    fresh = all(now - datetime.fromisoformat(stamp) <= FRESHNESS for stamp in latest[1:])
    for row in cursor:
        report = dict(zip(names, row))
        report["current"] = report["snapshot_id"] == latest[0] and fresh
        report["source_url"] = report["source_url"] or INJURY_URL
        reports[report["player_id"]] = report

    upcoming = {}
    for tipoff, home, away in db.execute("""
        SELECT tipoff,home_id,away_id FROM games
        WHERE season=? AND listed AND status='STATUS_SCHEDULED' AND julianday(tipoff)>julianday(?)
        ORDER BY tipoff
    """, (season, cutoff)):
        upcoming.setdefault(home, tipoff)
        upcoming.setdefault(away, tipoff)
    for row in reports.values():
        row["next_game"] = upcoming.get(row["team_id"])
    return reports


def source_state(report, fantasy, now):
    """Distinguish a current listing, a conflict, and an older report."""
    report = report or {}
    published = normalize_status(report.get("status"))
    conflict = report.get("current", False) and status_conflict(published, fantasy)
    later = bool(report.get("later_appearance") and published in ABSENT | UNCERTAIN)
    outdated = bool(report and (not report.get("current", False) or later))
    old_update = bool(report and now - datetime.fromisoformat(report["reported_at"]) > timedelta(days=7))
    return {"confirmed": bool(report.get("current") and published in ABSENT and not later),
            "conflict": bool(conflict), "outdated": outdated, "old_update": old_update, "later": later}


def injury_index(data, now):
    """Combine the latest archive evidence with the ESPN pool and applicable projections."""
    tracked = data.get("injury_reports", {})
    roster = data.get("fantasy_rosters")
    ownership = ({} if roster is None or roster.empty else
                 {row.player_id: row for row in roster.itertuples()})
    pool = data.get("players")
    pool = {} if pool is None or pool.empty else {row.player_id: row for row in pool.itertuples()}
    forecasts = data.get("forecasts")
    estimates = ({} if forecasts is None or forecasts.empty or data.get("forecast_stale") else
                 {row.player_id: row for row in forecasts.loc[forecasts.horizon.eq(14)].itertuples()})
    output = {}
    for pid in tracked.keys() | ownership.keys() | pool.keys():
        report, member, candidate = tracked.get(pid, {}), ownership.get(pid), pool.get(pid)
        fantasy = _present(getattr(member, "injury_status", None)) or _present(getattr(candidate, "injury_status", None))
        source_key = normalize_status(report.get("status"))
        badge_key = normalize_status(fantasy)
        if source_key not in ABSENT | UNCERTAIN and badge_key not in ABSENT | UNCERTAIN:
            continue
        flags = source_state(report, fantasy, now)
        if (flags["outdated"] and not report.get("current") and badge_key not in ABSENT | UNCERTAIN
                and now - datetime.fromisoformat(report["observed_at"]) > timedelta(days=14)):
            continue
        estimate = estimates.get(pid)
        fixture = report.get("next_game")
        forecast_fixture = _present(getattr(estimate, "next_game_tipoff", None))
        applicable = (fixture and forecast_fixture and not flags["outdated"] and not flags["conflict"]
                      and datetime.fromisoformat(fixture) == datetime.fromisoformat(forecast_fixture)
                      and datetime.fromisoformat(fixture) > now)
        owner = getattr(member, "team_name", None)
        team_id = getattr(member, "team_id", None)
        scope = ("mine" if team_id == data["snapshot"]["team_id"] or getattr(candidate, "status", "") == "ROSTER"
                 else "league" if team_id is not None
                 else "available" if getattr(candidate, "status", "") in ("FREEAGENT", "WAIVERS")
                 else "other")
        output[pid] = {
            **report, **flags, "player_id": pid, "fantasy_status": fantasy, "scope": scope, "owner": owner,
            "fantasy_observed_at": data["snapshot"]["observed_at"],
            "player": getattr(member, "player", None) or getattr(candidate, "player", None) or report["player"],
            "uncertain": not flags["confirmed"] and (source_key in UNCERTAIN or badge_key in UNCERTAIN),
            "probability": _present(getattr(estimate, "next_game_play_probability", None)) if applicable else None,
            "low": _present(getattr(estimate, "next_game_play_low", None)) if applicable else None,
            "high": _present(getattr(estimate, "next_game_play_high", None)) if applicable else None,
            "basis": _present(getattr(estimate, "probability_basis", None)) if applicable else None,
        }
    return output


def _present(value):
    return value if pd.notna(value) and value != "" else None


def filter_injuries(index, scope="mine", flag="all"):
    match = {"mine": {"mine"}, "league": {"mine", "league"}, "available": {"available"},
             "all": {"mine", "league", "available", "other"}}[scope]
    return sorted(
        (row for row in index.values() if row["scope"] in match and (flag == "all" or row[flag])),
        key=lambda row: (not row["conflict"], not row["confirmed"], row["outdated"],
                         row["scope"] != "mine", row["player"].casefold()),
    )
