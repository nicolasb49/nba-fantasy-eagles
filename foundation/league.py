from dataclasses import dataclass, field
import json

from .http import FANTASY, SourceError, fantasy_cookie, fetch


@dataclass
class LeagueSnapshot:
    period: int
    settings: dict
    scoring: dict
    players: list[tuple]
    teams: list[tuple]
    roster_entries: list[tuple]
    stream_players: list[tuple] = field(default_factory=list)


def primary_position_caps(roster_settings):
    return {int(position): int(count) for position, count in roster_settings.get("positionLimits", {}).items()
            if int(count) >= 0}


def healthy_on_ir(slot, injury_status):
    return slot == 13 and str(injury_status).upper() in {"ACTIVE", "HEALTHY", "NORMAL"}


def league_snapshot(season, league_id, team_id, get=fetch, headers=None, page_size=100):
    url = f"{FANTASY}/seasons/{season}/segments/0/leagues/{league_id}"
    headers = fantasy_cookie() if headers is None else headers
    league = get(url + "?view=mSettings&view=mRoster&view=mTeam", headers)
    if league["id"] != league_id or league["seasonId"] != season:
        raise SourceError("Fantasy response does not match the requested league and season")
    settings = league["settings"]
    scoring = settings["scoringSettings"]
    if not scoring["scoringItems"]:
        raise SourceError("League has no scoring rules in the response")
    team_ids = {team["id"] for team in league["teams"]}
    expected_size = settings.get("size")
    if (len(team_ids) != len(league["teams"])
            or expected_size is not None and len(team_ids) != expected_size):
        raise SourceError("League response has missing or repeated teams")
    if team_id not in team_ids:
        raise SourceError(f"Team {team_id} is missing from this league")

    teams, roster_entries, players, stream_players = [], [], [], []
    seen = set()

    def read_player(entry):
        pid = int(entry["id"])
        if pid in seen:
            raise SourceError("Overlapping fantasy roster or pool pages; retry sync")
        seen.add(pid)
        return pid, entry["fullName"], json.dumps(entry["eligibleSlots"]), entry.get("injuryStatus")

    def add_stream_player(pid, pool_entry):
        player = pool_entry["player"]
        stream_players.append((pid, player.get("defaultPositionId"), player.get("proTeamId"),
                               player.get("droppable"), pool_entry.get("rosterLocked"),
                               pool_entry.get("lineupLocked"), pool_entry.get("waiverProcessDate")))

    for team in league["teams"]:
        tid = team["id"]
        teams.append((tid, team.get("name") or f"Team {tid}", team.get("abbrev")))
        for entry in team["roster"]["entries"]:
            slot = entry["lineupSlotId"]
            pid, name, positions, injury = read_player(entry["playerPoolEntry"]["player"])
            roster_entries.append((tid, pid, name, slot, positions, injury))
            if tid == team_id:
                players.append((pid, name, "ROSTER", slot, positions, injury))
                add_stream_player(pid, entry["playerPoolEntry"])
    period = league["scoringPeriodId"]
    offset = 0
    while True:
        filters = {"players": {"filterStatus": {"value": ["FREEAGENT", "WAIVERS"]},
                               "limit": page_size, "offset": offset,
                               "sortPercOwned": {"sortPriority": 1, "sortAsc": False}}}
        page = get(url + f"?view=kona_player_info&scoringPeriodId={period}",
                   {**headers, "x-fantasy-filter": json.dumps(filters)})
        if (page.get("scoringPeriodId", period) != period or page.get("id", league_id) != league_id
                or page.get("seasonId", season) != season):
            raise SourceError("Fantasy player-pool page does not match the league snapshot")
        batch = page["players"]
        for entry in batch:
            if entry["status"] not in ("FREEAGENT", "WAIVERS"):
                raise SourceError("Unexpected availability status in fantasy pool")
            pid, name, positions, injury = read_player(entry["player"])
            players.append((pid, name, entry["status"], None, positions, injury))
            add_stream_player(pid, entry)
        if len(batch) < page_size:
            break
        offset += len(batch)
    return LeagueSnapshot(period, settings, scoring, players, teams, roster_entries, stream_players)
