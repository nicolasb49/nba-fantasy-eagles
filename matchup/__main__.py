"""Generate read-only ESPN opponent previews and win-probability streaming advice."""
import argparse
from datetime import datetime
from pathlib import Path
import sqlite3

from foundation.http import SourceError
from streaming.__main__ import read_inputs, write_report
from streaming.espn import NBA_TIME, read_matchup
from .espn import next_window, remaining_game_fractions
from .planner import current_preview, upcoming_preview
from .simulation import historical_profiles, scoreboard_replay


def generate(args):
    started = datetime.now(NBA_TIME)
    matchup = read_matchup(args.season, args.league_id, args.team_id, started)
    now = datetime.now(NBA_TIME)
    if now.date() != started.date():
        raise SourceError("The ESPN scoring day changed while fetching matchup inputs")
    snapshot, pool, forecasts, events, games, forecast_at = read_inputs(args, now.date())
    if snapshot["period"] != matchup.current_day:
        raise SourceError("ESPN's scoring period changed. Refresh the league snapshot and forecasts")
    partial = remaining_game_fractions(games, now)
    profiles, evaluation = historical_profiles(args.db, args.season, now,
                                                matchup.settings["scoringSettings"])
    evaluation["scoreboard_benchmark"] = scoreboard_replay(matchup.schedule, matchup.number)
    current, slots = current_preview(matchup, args.team_id, pool, forecasts, events, games,
                                     profiles, partial, now)
    next_preview = None
    upcoming_issue = None
    try:
        upcoming = next_window(matchup, args.season, args.league_id, args.team_id)
        if upcoming:
            next_preview = upcoming_preview(matchup, upcoming, args.team_id, now, slots,
                                            profiles, events, games)
    except SourceError as exc:
        upcoming_issue = str(exc)
    return {
        "generated_at": now.isoformat(),
        "forecast_at": forecast_at,
        "league_snapshot_id": snapshot["id"],
        "league_id": args.league_id,
        "team_id": args.team_id,
        "current": current,
        "upcoming": next_preview,
        "upcoming_issue": upcoming_issue,
        "evaluation": evaluation,
        "transactions_executed": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("data/fantasy.sqlite"))
    parser.add_argument("--forecasts", type=Path, default=Path("data/forecasts"))
    parser.add_argument("--out", type=Path, default=Path("data/matchup.json"))
    parser.add_argument("--season", type=int, default=2027)
    parser.add_argument("--league-id", type=int, default=1099215579)
    parser.add_argument("--team-id", type=int, default=5)
    args = parser.parse_args()
    try:
        report = generate(args)
        write_report(report, args.out)
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as exc:
        parser.error(str(exc))
    current = report["current"]
    plan = current["plans"][current["strategy"]]
    print(f"Matchup {current['matchup']} versus {current['opponent']}: "
          f"{plan['matchup']['win']:.1%} win probability using {plan['label']}. {args.out}")
    if report["upcoming"] and report["upcoming"].get("forecast"):
        upcoming = report["upcoming"]
        print(f"Next versus {upcoming['opponent']}: {upcoming['forecast']['win']:.1%} with current rosters.")


if __name__ == "__main__":
    main()
