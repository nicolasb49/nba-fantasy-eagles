"""Shared ranking and actionable advice for available injury replacements."""
import math


def _number(row, key):
    value = row.get(key)
    if value in ("", None):
        return 0.
    value = float(value)
    return value if math.isfinite(value) else 0.


def _ids(value):
    return [int(pid) for pid in str(value or "").split(",") if pid.isascii() and pid.isdecimal()]


def _lift(row, field, legacy):
    return _number(row, field if field in row else legacy)


def rank_absence_watch(available, pairs, injured, ir_blocked):
    rows = []
    for candidate in available:
        pid = candidate["player_id"]
        forecast = candidate["forecasts"].get(14, {})
        confirmed = _ids(forecast.get("confirmed_absence_driver_ids"))
        if not confirmed or forecast.get("opportunity") != "temporary vacancy" or _number(forecast, "games") <= 0:
            continue
        alternate = pairs.get(pid)
        reason = ""
        if ir_blocked:
            reason = "Clear the occupied ESPN IR slot before making an add."
        elif injured(candidate):
            reason = "Wait for the replacement's own injury status to clear."
        elif candidate["status"] == "WAIVERS":
            reason = "Wait for waiver timing and a successful claim."
        rows.append({
            "player_id": pid, "player": candidate["player"], "availability": candidate["status"],
            "driver_ids": confirmed, "driver_names": (forecast.get("confirmed_absence_driver_names") or "").split(" · "),
            "minutes": _lift(forecast, "confirmed_absence_minutes", "teammate_minutes_delta"),
            "involvement": _lift(forecast, "confirmed_absence_involvement", "teammate_involvement_delta"),
            "points": _lift(forecast, "confirmed_absence_points", "next_game_opportunity_points_delta"),
            "lift_games": int(_lift(forecast, "confirmed_absence_lift_games", "opportunity_lift_games")),
            "projected_points_14d": _number(forecast, "forecast"),
            "substitutions": int(_number(forecast, "pbp_direct_replacements")),
            "substitution_games": int(_number(forecast, "pbp_replacement_games")),
            "confidence": forecast.get("opportunity_confidence") or "limited",
            "role": forecast["opportunity"],
            "benchmark_drop": alternate["replaces"] if alternate else None,
            "benchmark_gain_14d": alternate["expected_gain_14d"] if alternate else None,
            "blocked": reason,
        })
    return sorted(rows, key=lambda row: (
        bool(row["blocked"]), row["confidence"] != "supported", -row["points"], -row["minutes"],
        -row["projected_points_14d"], row["player"]))


def watch_actions(report, decision, injury_index, *, stale):
    move = (decision or {}).get("move") or {}
    canonical = {item["player_id"]: item for item in move.get("actions", [])}
    rows = []
    for prospect in report.get("summary", {}).get("absence_watch", []):
        drivers = [injury_index.get(pid, {}) for pid in prospect["driver_ids"]]
        driver_open = any(driver.get("confirmed") and not driver.get("conflict") for driver in drivers)
        if stale:
            action, reason = "Hold", "Refresh all analysis to verify the listing and projection."
        elif not driver_open:
            action, reason = "Hold", "Verify the absence. The source is missing, outdated, or conflicts with ESPN Fantasy."
        elif prospect["blocked"]:
            action, reason = "Hold", prospect["blocked"]
        elif prospect["player_id"] in canonical:
            action, reason = "Add", "This is the next move in the preferred live matchup plan."
            if canonical[prospect["player_id"]].get("drop"):
                reason += f" Paired drop {canonical[prospect['player_id']]['drop']}."
        elif decision is not None and decision["acquisitions"] == 0:
            action, reason = "Hold", "The planning budget leaves no remaining acquisitions."
        else:
            action, reason = "Watch", "Track the role and recheck the preferred plan before adding."
        rows.append({**prospect, "action": action, "reason": reason, "sources": drivers,
                     "deadline": move["before"] if action == "Add" else None,
                     "scoring_day": move["date"] if action == "Add" else None})
    return rows
