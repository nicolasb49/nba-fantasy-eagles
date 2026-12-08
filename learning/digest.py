"""One rolling daily digest, shared by the dashboard and the local Markdown export."""
from datetime import datetime, time, timedelta
import json
from zoneinfo import ZoneInfo

from recommendations.decision import decision_expired, decision_lines


def daily_summary(db, now, zone):
    today = now.astimezone(zone).date()
    latest = db.execute("""
        SELECT r.forecast_at, r.model_version, r.recommendations_json, r.assessment_json,
               r.signals_json, s.observed_at,
               EXISTS(SELECT 1 FROM league_snapshots newer
                      WHERE newer.season=s.season AND newer.league_id=s.league_id AND newer.team_id=s.team_id
                        AND newer.id>s.id) AS newer_roster,
               EXISTS(SELECT 1 FROM injury_snapshots i
                      WHERE i.season=s.season AND julianday(i.observed_at)>julianday(r.forecast_at))
               OR EXISTS(SELECT 1 FROM schedule_sync g
                         WHERE g.season=s.season AND julianday(g.fetched_at)>julianday(r.forecast_at)) AS newer_source
        FROM learning_runs r JOIN league_snapshots s ON s.id=r.league_snapshot_id
        ORDER BY r.id DESC LIMIT 1
    """).fetchone()
    if not latest:
        return None
    report = json.loads(latest["recommendations_json"])
    signals = json.loads(latest["signals_json"])
    stale = (latest["newer_roster"] or latest["newer_source"]
             or now - datetime.fromisoformat(latest["observed_at"]) > timedelta(hours=3)
             or datetime.fromisoformat(latest["forecast_at"]).astimezone(zone).date() < today)
    decision = report.get("roster_decision")
    alerts = list(db.execute("""
        SELECT observed_at, kind, message FROM learning_alerts
        WHERE julianday(observed_at) >= julianday(?) ORDER BY id DESC
    """, (datetime.combine(today, time.min, tzinfo=zone).isoformat(),)))
    return {
        "date": today.isoformat(), "timezone": str(zone), "forecast_at": latest["forecast_at"],
        "stale": stale,
        "top": next(iter(report["summary"]["recommendations"]), None),
        "watch": report["summary"]["watchlist"][:3],
        "injuries": [message for band, message in signals["injury"].values() if band in ("out", "doubtful")][:3],
        "alerts": [dict(row) for row in alerts],
        "assessment": json.loads(latest["assessment_json"]),
        "model_version": latest["model_version"],
        **({"roster_decision": decision if decision and not stale and not decision_expired(decision, now)
                             else None} if "roster_decision" in report else {}),
    }


def markdown(summary, *, include_decision=True):
    lines = [f"# Fantasy Eagles daily summary · {summary['date']}", "",
             f"Forecast issued {summary['forecast_at']}."]
    if summary["stale"]:
        lines.append("The forecast or its ESPN roster snapshot is stale. Refresh before acting.")
    if include_decision:
        if "roster_decision" in summary:
            decision = summary["roster_decision"]
            lines.extend(["", "## Next roster move", "",
                          *[f"- {line}" for line in decision_lines(decision)]])
        elif top := summary["top"]:
            action = "Last published option" if summary["stale"] else "Consider"
            lines.extend(["", f"- **{action}** {top['player']} for {top['replaces']} "
                          f"({top['expected_gain_7d']:+.1f} points in 7 days, "
                          f"{top['expected_gain_14d']:+.1f} in 14 days)."])
        else:
            lines.extend(["", "- No add/drop clears the projected-benefit and roster-fit checks."])
    lines.append("")
    for row in summary["watch"]:
        label = row["opportunity"]
        lines.append(f"- **Watch** {row['player']} ({row['projected_points_14d']:.0f} projected points "
                     f"in 14 days, {label}).")
    for alert in summary["injuries"]:
        lines.append(f"- **Injury** {alert}")
    changes = [row for row in summary["alerts"] if row["kind"] in ("rotation", "emerging")]
    for row in changes[:2]:
        lines.append(f"- **New signal** {row['message']}")
    return "\n".join(lines) + "\n"


DEFAULT_ZONE = ZoneInfo("Europe/Berlin")
