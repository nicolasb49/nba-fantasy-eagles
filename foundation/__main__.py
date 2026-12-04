import argparse
from datetime import datetime, timezone
import fcntl
import os
from pathlib import Path
import sqlite3
import sys

from . import store


def main():
    parser = argparse.ArgumentParser(description="Sync ESPN NBA and fantasy data to SQLite")
    parser.add_argument("source", choices=["all", "games", "injuries", "league"], nargs="?", default="all")
    parser.add_argument("--db", type=Path, default=Path("data/fantasy.sqlite"))
    parser.add_argument("--season", type=int, default=2027, help="NBA season ending year")
    parser.add_argument("--start-season", type=int, help="First game-log season (default: previous season)")
    parser.add_argument("--league-id", type=int, default=1099215579)
    parser.add_argument("--team-id", type=int, default=5)
    parser.add_argument("--refresh-history", action="store_true", help="Refetch archived schedules and all final boxes")
    args = parser.parse_args()
    start = args.start_season if args.start_season is not None else args.season - 1
    if not 2003 <= start <= args.season <= 9999:
        parser.error("Expected ending years 2003 <= start-season <= season <= 9999")
    os.umask(0o077)
    args.db.parent.mkdir(exist_ok=True, parents=True)
    failed = False
    with open(str(args.db) + ".lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.exit(1, "Another sync is running for this database\n")
        db = store.connect(args.db)
        today = datetime.now(timezone.utc).date()
        jobs = [("league", store.sync_league, (args.season, args.league_id, args.team_id)),
                ("injuries", store.sync_injuries, (args.season,))]
        jobs.extend(("games", store.sync_games, (year, today, args.refresh_history))
                    for year in range(start, args.season + 1))
        try:
            for name, run, params in jobs:
                if args.source in ("all", name):
                    try:
                        print(name, run(db, *params), flush=True)
                    except (ValueError, KeyError, TypeError, IndexError, OSError, sqlite3.Error) as exc:
                        print(f"{name} {params[0]} failed: {exc}", file=sys.stderr, flush=True)
                        failed = True
        finally:
            db.close()
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
