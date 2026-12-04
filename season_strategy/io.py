"""Consume seasonal projections only from the same league snapshot and forecast version."""
import json


def matching_valuations(path, snapshot_id, forecast_at, team_id):
    if path is None or not path.is_file():
        return None
    with path.open() as stream:
        report = json.load(stream)
    if (report.get("league_snapshot_id") != snapshot_id or report.get("forecast_at") != forecast_at
            or report.get("own_team_id") != team_id or "season_strategy" not in report):
        return None
    return report
