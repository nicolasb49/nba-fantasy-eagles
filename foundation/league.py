import json

from .http import FANTASY, SourceError, fantasy_cookie, fetch


def league_snapshot(season, league_id, team_id, get=fetch, headers=None, page_size=100):
    url = f"{FANTASY}/seasons/{season}/segments/0/leagues/{league_id}"
    headers = fantasy_cookie() if headers is None else headers
    league = get(url + "?view=mSettings&view=mRoster&view=mTeam", headers)
    if league["id"] != league_id or league["seasonId"] != season:
        raise SourceError("Fantasy response does not match the requested league and season")
    team = next((t for t in league["teams"] if t["id"] == team_id), None)
    if team is None:
        raise SourceError(f"Team {team_id} is missing from this league")
    settings = league["settings"]
    scoring = settings["scoringSettings"]
    if not scoring["scoringItems"]:
        raise SourceError("League has no scoring rules in the response")
    players = {}

    def add(entry, status, slot=None):
        p = entry["player"]
        pid = int(p["id"])
        if pid in players:
            raise SourceError("Overlapping fantasy roster or pool pages; retry sync")
        players[pid] = (pid, p["fullName"], status, slot, json.dumps(p["eligibleSlots"]),
                        p.get("injuryStatus"))

    for entry in team["roster"]["entries"]:
        add(entry["playerPoolEntry"], "ROSTER", entry["lineupSlotId"])
    period = league["scoringPeriodId"]
    offset = 0
    while True:
        filters = {"players": {"filterStatus": {"value": ["FREEAGENT", "WAIVERS"]},
                               "limit": page_size, "offset": offset,
                               "sortPercOwned": {"sortPriority": 1, "sortAsc": False}}}
        page = get(url + f"?view=kona_player_info&scoringPeriodId={period}",
                   {**headers, "x-fantasy-filter": json.dumps(filters)})
        batch = page["players"]
        for entry in batch:
            if entry["status"] not in ("FREEAGENT", "WAIVERS"):
                raise SourceError("Unexpected availability status in fantasy pool")
            add(entry, entry["status"])
        if len(batch) < page_size:
            break
        offset += len(batch)
    return period, settings, scoring, list(players.values())
