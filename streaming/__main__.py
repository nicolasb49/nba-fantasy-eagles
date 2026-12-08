"""Generate an advisory streaming plan through the end of the current ESPN matchup."""
import argparse
from contextlib import closing
import csv
from dataclasses import dataclass
from datetime import datetime
from functools import cached_property
import json
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile

from foundation.http import SourceError, fetch
from .espn import NBA_TIME, Matchup, acquisition_budget, read_matchup
from .optimizer import Problem, optimize
from .planner import as_datetime, build_problem, build_report
from .preferences import DEFAULT_MATCHUP_LIMIT, matchup_limit
from season_strategy.io import matching_valuations


def read_inputs(args, today):
    with closing(sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        snapshot = db.execute("""
            SELECT id, period, observed_at FROM league_snapshots
            WHERE league_id=? AND team_id=? AND season=?
            ORDER BY observed_at DESC, id DESC LIMIT 1
        """, (args.league_id, args.team_id, args.season)).fetchone()
        if snapshot is None or as_datetime(snapshot["observed_at"]).date() != today:
            raise ValueError("Sync today's ESPN league snapshot with python -m foundation league")
        pool = []
        for row in db.execute("""
            SELECT p.*, s.default_position, s.nba_team_id, s.droppable,
                   s.roster_locked, s.lineup_locked, s.waiver_at_ms
            FROM fantasy_players p JOIN fantasy_stream_players s USING (snapshot_id, player_id)
            WHERE p.snapshot_id=?
        """, (snapshot["id"],)):
            pool.append({**dict(row), "positions": frozenset(json.loads(row["positions_json"] or "[]"))})
        if not pool:
            raise ValueError("Sync league player metadata with python -m foundation league")
        games = [{**dict(row), "tipoff": as_datetime(row["tipoff"])} for row in db.execute("""
            SELECT game_id, tipoff, status, final, home_id, away_id, home, away FROM games
            WHERE season=? AND listed AND status NOT IN ('STATUS_CANCELED', 'STATUS_POSTPONED')
              AND julianday(tipoff)>=julianday(?) - 1
              AND julianday(tipoff)<julianday(?) + 16
        """, (args.season, today.isoformat(), today.isoformat()))]
    with (args.forecasts / "players.csv").open(newline="") as stream:
        forecasts = {int(r["player_id"]): r for r in csv.DictReader(stream)
                     if r["horizon"] == "14" and r["as_of_date"] == today.isoformat()}
    with (args.forecasts / "daily_games.csv").open(newline="") as stream:
        events = list(csv.DictReader(stream))
    versions = {(row["forecast_at"], row["league_snapshot_id"]) for row in events}
    player_versions = {(row["forecast_at"], row["league_snapshot_id"]) for row in forecasts.values()}
    if (not forecasts or len(versions) != 1
            or versions != player_versions
            or next(iter(versions))[1] != str(snapshot["id"])
            or as_datetime(next(iter(versions))[0]).date() != today):
        raise ValueError("Rebuild the daily forecasts from the latest league snapshot with python -m forecast")
    return dict(snapshot), pool, forecasts, events, games, next(iter(versions))[0]


@dataclass(frozen=True)
class PlanningContext:
    matchup: Matchup
    snapshot: dict
    forecast_at: str
    now: datetime
    pool: list
    events: list
    games: list
    problem: Problem
    eligible: int
    planning_limit: int = DEFAULT_MATCHUP_LIMIT

    @cached_property
    def hold(self):
        baseline = optimize(self.problem, 0)
        if baseline is None:
            raise SourceError("The roster and lineup constraints prevented a feasible hold baseline")
        return baseline

    @cached_property
    def points_plan(self):
        return build_report(self.matchup, self.problem, self.eligible, hold=self.hold, budget=self.budget)

    @cached_property
    def budget(self):
        return acquisition_budget(self.matchup, self.planning_limit)


def load_problem(args, *, get=fetch):
    requested_at = datetime.now(NBA_TIME)
    matchup = read_matchup(args.season, args.league_id, args.team_id, requested_at, get=get)
    now = datetime.now(NBA_TIME)
    if now.date() != requested_at.date():
        raise ValueError("The scoring day changed while reading ESPN. Refresh the planner inputs")
    expected = getattr(args, "expected_matchup", None)
    if expected is not None and expected != matchup.number:
        raise SourceError(f"ESPN moved to matchup {matchup.number}. Refresh and set the budget for that matchup.")
    limit = getattr(args, "planning_limit", None)
    if limit is None:
        limit = matchup_limit(args.db, args.league_id, args.season, args.team_id, matchup.number)
    snapshot, pool, forecasts, events, games, forecast_at = read_inputs(args, now.date())
    if snapshot["period"] != matchup.current_day:
        raise ValueError("ESPN's scoring period changed. Refresh the league snapshot and forecasts")
    owned = {int(entry["playerId"]) for team in matchup.teams.values()
             for entry in team["roster"]["entries"]}
    pool = [row for row in pool if row["status"] == "ROSTER" or row["player_id"] not in owned]
    valuations = matching_valuations(getattr(args, "valuations", None), snapshot["id"], forecast_at, args.team_id)
    protected = {row["player_id"] for row in valuations["season_strategy"]["holds"]} if valuations else set()
    problem, eligible = build_problem(matchup, pool, forecasts, events, games, now, protected_ids=protected)
    return PlanningContext(matchup, snapshot, forecast_at, now, pool, events, games, problem, eligible, limit)


def generate(args, planning=None):
    planning = planning or load_problem(args)
    report = {
        "generated_at": planning.now.isoformat(),
        "forecast_at": planning.forecast_at,
        "league_snapshot_id": planning.snapshot["id"],
        "league_id": args.league_id,
        "team_id": args.team_id,
        **planning.points_plan,
    }
    valuations = matching_valuations(getattr(args, "valuations", None), planning.snapshot["id"],
                                     planning.forecast_at, args.team_id)
    if valuations is not None:
        from season_strategy.roster import annotate_streaming
        annotate_streaming(report, valuations)
    return report


def write_report(report, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            json.dump(report, stream, indent=2, allow_nan=False)
            stream.write("\n")
            stream.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("data/fantasy.sqlite"))
    parser.add_argument("--forecasts", type=Path, default=Path("data/forecasts"))
    parser.add_argument("--out", type=Path, default=Path("data/streaming.json"))
    parser.add_argument("--valuations", type=Path, default=Path("data/trades.json"))
    parser.add_argument("--season", type=int, default=2027)
    parser.add_argument("--league-id", type=int, default=1099215579)
    parser.add_argument("--team-id", type=int, default=5)
    args = parser.parse_args()
    try:
        report = generate(args)
        write_report(report, args.out)
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as exc:
        parser.error(str(exc))
    budget = report["acquisitions"]
    best = report["plans"]["optimizer"]
    print(f"Matchup {report['matchup']}: {budget['used']} adds used, "
          f"{budget['remaining'] if budget['remaining'] is not None else 'unlimited'} remaining.")
    print(f"Best free-agent plan: {best['acquisitions']} adds, "
          f"{best['incremental_points']:+.1f} projected usable points vs hold. {args.out}")


if __name__ == "__main__":
    main()
