"""Local ESPN manager configuration shared by the dashboard and refresh commands."""
import os
from pathlib import Path
from typing import NamedTuple


class Manager(NamedTuple):
    league_id: int
    team_id: int
    season: int


def local_values(keys, path=Path(".env")):
    values = {}
    if path.exists():
        for line in path.read_text().splitlines():
            key, _, value = line.partition("=")
            if key.strip() in keys:
                values[key.strip()] = value.strip().strip("\"'")
    return values


def manager():
    defaults = {"FANTASY_LEAGUE_ID": "1099215579", "FANTASY_TEAM_ID": "5", "FANTASY_SEASON": "2027"}
    values = local_values(defaults)
    result = []
    for key, default in defaults.items():
        value = os.environ.get(key, values.get(key, default))
        if not value.isascii() or not value.isdecimal() or int(value) < 1:
            raise ValueError(f"Set {key} to a positive integer in .env")
        result.append(int(value))
    return Manager(*result)


def add_manager_args(parser):
    try:
        league, team, season = manager()
    except ValueError as exc:
        parser.error(str(exc))
    parser.add_argument("--league-id", type=int, default=league, help="ESPN fantasy league ID")
    parser.add_argument("--team-id", type=int, default=team, help="Your ESPN fantasy team ID")
    parser.add_argument("--season", type=int, default=season, help="NBA season ending year")
