"""Generate read-only ESPN opponent previews and win-probability streaming advice."""
import argparse
from pathlib import Path
import sqlite3

from foundation.http import SourceError
from streaming.__main__ import generate as streaming_report, load_problem, write_report
from streaming.preferences import MATCHUP_LIMITS
from .espn import next_window, remaining_game_fractions
from .planner import current_preview, upcoming_preview
from .simulation import historical_profiles, scoreboard_replay


def generate(args, planning=None):
    planning = planning or load_problem(args)
    matchup, now = planning.matchup, planning.now
    events, games = planning.events, planning.games
    partial = remaining_game_fractions(games, now)
    profiles, evaluation = historical_profiles(args.db, args.season, now,
                                                matchup.settings["scoringSettings"])
    evaluation["scoreboard_benchmark"] = scoreboard_replay(matchup.schedule, matchup.number)
    current, slots = current_preview(planning, args.team_id, profiles, partial)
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
        "forecast_at": planning.forecast_at,
        "league_snapshot_id": planning.snapshot["id"],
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
    parser.add_argument("--streaming-out", type=Path, help="Also write the points plan from the same observation")
    parser.add_argument("--valuations", type=Path, default=Path("data/trades.json"))
    parser.add_argument("--season", type=int, default=2027)
    parser.add_argument("--league-id", type=int, default=1099215579)
    parser.add_argument("--team-id", type=int, default=5)
    parser.add_argument("--planning-limit", type=int, choices=MATCHUP_LIMITS, help="Override the saved planning limit for this run")
    parser.add_argument("--expected-matchup", type=int, help="Check that ESPN is still in this matchup")
    args = parser.parse_args()
    try:
        planning = load_problem(args)
        if args.streaming_out:
            write_report(streaming_report(args, planning), args.streaming_out)
        report = generate(args, planning)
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
