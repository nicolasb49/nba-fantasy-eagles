"""Consume seasonal projections only from the same league snapshot and forecast version."""
import json


def valuations_for_snapshot(path, snapshot_id, team_id):
    if path is None or not path.is_file():
        return None
    try:
        with path.open() as stream:
            report = json.load(stream)
    except (OSError, ValueError):
        return None
    if (not isinstance(report, dict) or report.get("league_snapshot_id") != snapshot_id
            or report.get("own_team_id") != team_id or "season_strategy" not in report):
        return None
    return report


def matching_valuations(path, snapshot_id, forecast_at, team_id):
    report = valuations_for_snapshot(path, snapshot_id, team_id)
    return report if report and report.get("forecast_at") == forecast_at else None
