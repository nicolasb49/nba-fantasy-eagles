from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
import json
import re

from .http import SITE, SourceError, fetch


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def timestamp(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise SourceError("Source timestamp lacks a time zone")
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def schedule(season, get=fetch):
    league = get(f"{SITE}/teams?limit=100")["sports"][0]["leagues"][0]
    teams = {int(t["team"]["id"]) for t in league["teams"]}
    if len(teams) != 30:
        raise SourceError("Expected 30 NBA teams in the schedule directory")

    def read_team(team_id):
        page = get(f"{SITE}/teams/{team_id}/schedule?season={season}&seasontype=2")
        if (int(page["team"]["id"]) != team_id or page["requestedSeason"]["year"] != season
                or page["requestedSeason"]["type"] != 2 or not page["events"]):
            raise SourceError(f"Missing regular-season schedule for team {team_id}, season {season}")
        events = [event for event in page["events"]
                  if event["season"]["year"] == season and event["seasonType"]["type"] == 2]
        if not events:
            raise SourceError(f"No matching regular-season events for team {team_id}")
        return events

    games = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        for events in pool.map(read_team, sorted(teams)):
            for event in events:
                comp = event["competitions"][0]
                sides = {c["homeAway"]: c["team"] for c in comp["competitors"]}
                home, away = sides["home"], sides["away"]
                state = comp["status"]["type"]
                gid = int(event["id"])
                row = (gid, season, timestamp(event["date"]), int(home["id"]), home["abbreviation"],
                       int(away["id"]), away["abbreviation"], state["name"], int(state["completed"]))
                if gid in games and games[gid] != row:
                    raise SourceError(f"Conflicting team schedules for game {gid}; retry sync")
                games[gid] = row
    if not games:
        raise SourceError(f"No regular-season games for {season}")
    return games.values()


SINGLES = ("PTS", "REB", "AST", "STL", "BLK", "TO")
SHOOTING = ("FG", "3PT", "FT")
EXTRA = ("OREB", "DREB", "PF", "+/-")


def number(value):
    return None if value in ("", "--", "-", None) else int(value)


def statline(labels, values):
    if len(labels) != len(values):
        raise SourceError("Box score has inconsistent column count")
    stats = dict(zip(labels, values))
    minutes = stats["MIN"]
    if isinstance(minutes, str) and ":" in minutes:
        m, s = minutes.split(":")
        played = int(m) + int(s) / 60
    else:
        played = number(minutes)
    counts = [number(stats[k]) for k in SINGLES]
    shots = []
    for key in SHOOTING:
        pair = stats[key]
        if pair in ("", "--", "-", None):
            shots.extend((None, None))
        else:
            made, attempted = map(int, pair.split("-"))
            if not 0 <= made <= attempted:
                raise SourceError(f"Invalid shooting totals for {key}")
            shots.extend((made, attempted))
    return [played, *counts, *shots, *(number(stats.get(k)) for k in EXTRA)]


def boxscore(game, get=fetch):
    gid, season, home, away = game
    doc = get(f"{SITE}/summary?event={gid}")
    header = doc["header"]
    if (int(header["id"]) != gid or header["season"]["year"] != season
            or not header["competitions"][0]["status"]["type"]["completed"]):
        raise SourceError(f"Final box score unavailable for {gid}")
    groups = doc["boxscore"]["players"]
    if len(groups) != 2 or {int(g["team"]["id"]) for g in groups} != {home, away}:
        raise SourceError(f"Incomplete teams in box score {gid}")
    rows = []
    unresolved = []
    for group in groups:
        athletes = group["statistics"][0]
        if not any(not p["didNotPlay"] and p.get("stats") for p in athletes["athletes"]):
            raise SourceError(f"No player statistics for a team in {gid}")
        for index, p in enumerate(athletes["athletes"]):
            athlete = p["athlete"]
            if not athlete.get("id"):
                unresolved.append((gid, int(group["team"]["id"]), index,
                                   json.dumps({"columns": athletes["labels"], "entry": p})))
                continue
            dnp = p["didNotPlay"]
            stats = [None] * 17 if dnp else statline(athletes["labels"], p["stats"])
            rows.append((gid, int(athlete["id"]), athlete["displayName"], int(group["team"]["id"]),
                         p.get("starter"), dnp, *stats))
    return rows, unresolved


INJURY_URL = f"{SITE}/injuries?limit=100"


def injury_report(season, get=fetch, *, metadata=False):
    page = get(INJURY_URL)
    if page["season"]["year"] != season:
        raise SourceError("Injury feed belongs to another season")
    rows = []
    details = []
    for team in page["injuries"]:
        for item in team["injuries"]:
            athlete = item["athlete"]
            pid = athlete.get("id")
            if pid is None:
                for link in athlete.get("links", []):
                    match = re.search(r"/nba/player/_/id/(\d+)(?:/|$)", link["href"])
                    if match:
                        pid = int(match[1])
                        break
            headline, comment = item.get("shortComment"), item.get("longComment")
            explanation = " ".join(dict.fromkeys(text for text in (headline, comment) if text))
            rows.append((item["id"], pid, athlete["displayName"], int(team["id"]), item["status"],
                         timestamp(item["date"]), explanation or None))
            extra = item.get("details") or {}
            try:
                expected = date.fromisoformat(extra.get("returnDate", "")).isoformat()
            except (TypeError, ValueError):
                expected = None
            diagnosis = " · ".join(extra[key] for key in ("type", "detail") if extra.get(key))
            details.append((item["id"], INJURY_URL, headline, diagnosis or None, extra.get("side"), expected))
    result = timestamp(page["timestamp"]), rows
    return (*result, details) if metadata else result
