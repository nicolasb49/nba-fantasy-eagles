"""Authenticated read-only ESPN inputs for the streaming planner."""
from dataclasses import dataclass, field
from datetime import datetime
import math
from zoneinfo import ZoneInfo

from foundation.http import FANTASY, SourceError, fantasy_cookie, fetch

NBA_TIME = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class Matchup:
    number: int
    current_day: int
    first_day: int
    last_day: int
    transaction_day: int
    settings: dict
    roster: dict
    used: int
    season_used: int
    pending_adds: int
    pending_players: frozenset
    transactions_locked: bool
    pairing: dict = field(default_factory=dict, repr=False)
    teams: dict = field(default_factory=dict, repr=False)
    schedule: tuple = field(default_factory=tuple, repr=False)
    final_scoring_day: int | None = None


def official_matchup(doc):
    """The scoring-period roster view marks the matchup containing the requested day."""
    numbers = {row["matchupPeriodId"] for row in doc.get("schedule", [])
               if any("rosterForCurrentScoringPeriod" in (row.get(side) or {})
                      for side in ("home", "away"))}
    if len(numbers) != 1:
        raise SourceError("ESPN did not identify a unique matchup for the requested scoring day")
    return numbers.pop()


def matchup_at(url, day, get, headers):
    response = get(url + f"?view=mMatchupScore&scoringPeriodId={day}", headers)
    if response["scoringPeriodId"] != day:
        raise SourceError("ESPN returned a different scoring day than requested")
    return official_matchup(response)


def _pending(transactions, team_id, last_day):
    count = 0
    players = set()
    for transaction in transactions:
        if transaction["teamId"] != team_id or not transaction.get("isPending"):
            continue
        additions = 0
        for item in transaction["items"]:
            if item.get("playerId") is not None:
                players.add(int(item["playerId"]))
            if item.get("type") == "ADD":
                additions += 1
        if not additions and transaction.get("type") in ("ADD", "WAIVER", "WAIVER_ADD"):
            additions = 1
        if (not transaction.get("skipTransactionCounters")
                and (transaction.get("scoringPeriodId") or last_day) <= last_day):
            count += additions
    return count, frozenset(players)


def read_matchup(season, league_id, team_id, now, get=fetch, headers=None):
    url = f"{FANTASY}/seasons/{season}/segments/0/leagues/{league_id}"
    headers = fantasy_cookie() if headers is None else headers
    data = get(url + "?view=mStatus&view=mSettings&view=mTeam&view=mRoster"
               "&view=mMatchupScore&view=mTransactions2", headers)
    if data["id"] != league_id or data["seasonId"] != season:
        raise SourceError("ESPN response does not match the requested fantasy league and season")
    status = data["status"]
    matchup = status["currentMatchupPeriod"]
    current = data["scoringPeriodId"]
    if current != status["latestScoringPeriod"] or official_matchup(data) != matchup:
        raise SourceError("ESPN is between scoring periods. Refresh after its daily update")
    if status.get("standingsUpdateDate") is not None:
        updated = datetime.fromtimestamp(status["standingsUpdateDate"] / 1000, NBA_TIME)
        if updated.date() != now.astimezone(NBA_TIME).date():
            raise SourceError("ESPN has not published today's scoring period yet")
    team = next((team for team in data["teams"] if team["id"] == team_id), None)
    if team is None:
        raise SourceError("ESPN did not return this fantasy team")
    pairing = next((row for row in data["schedule"] if row["matchupPeriodId"] == matchup
                    and any((row.get(side) or {}).get("teamId") == team_id
                            for side in ("home", "away"))), None)
    if not pairing or not pairing.get("home") or not pairing.get("away"):
        raise SourceError("There is no active head-to-head matchup for this fantasy team")
    own_side = next(pairing[side] for side in ("home", "away") if pairing[side]["teamId"] == team_id)

    def at(day):
        return matchup_at(url, day, get, headers)

    known_days = [int(day) for day in own_side.get("pointsByScoringPeriod", {})]
    first = min([current, *known_days])
    while first > status["firstScoringPeriod"] and at(first - 1) == matchup:
        first -= 1
    last = current
    while last < status["finalScoringPeriod"] and at(last + 1) == matchup:
        last += 1
        if last - current >= 14:
            raise SourceError("This matchup extends beyond the available 14-day game forecasts")

    counters = team["transactionCounter"]
    totals = counters["matchupAcquisitionTotals"]
    # ESPN omits an individual matchup key when usage is zero.
    used = int(totals.get(str(matchup), 0))
    transactions = data.get("transactions")
    if transactions is None:
        # ESPN can omit this view in the combined response, including on an empty day.
        activity = get(url + f"?view=mTransactions2&scoringPeriodId={current}", headers)
        if (activity["id"] != league_id or activity["seasonId"] != season
                or activity["scoringPeriodId"] != current):
            raise SourceError("ESPN returned transactions for a different league or scoring day")
        transactions = activity.get("transactions", [])
    pending_adds, pending_players = _pending(transactions, team_id, last)
    roster = {int(row["playerId"]): row for row in team["roster"]["entries"]}
    return Matchup(
        matchup, current, first, last, status["transactionScoringPeriod"],
        data["settings"], roster, used, int(counters["acquisitions"]),
        pending_adds, pending_players, team["isTransactionLocked"],
        pairing=pairing, teams={row["id"]: row for row in data["teams"]},
        schedule=tuple(data["schedule"]), final_scoring_day=status["finalScoringPeriod"],
    )


@dataclass(frozen=True)
class AcquisitionBudget:
    matchup_limit: int | None
    remaining: int | None
    usable: int | None
    settings_limit: int | None


def acquisition_budget(matchup, planning_limit=None):
    settings = matchup.settings["acquisitionSettings"]
    raw_matchup = settings["matchupAcquisitionLimit"]
    raw_season = settings["acquisitionLimit"]
    if (not math.isfinite(raw_matchup) or raw_matchup < -1 or -1 < raw_matchup < 0
            or int(raw_season) != raw_season or raw_season < -1):
        raise SourceError("ESPN returned unsupported acquisition limits")
    if raw_matchup == -1:
        limit = None
    elif settings["matchupLimitPerScoringPeriod"]:
        limit = math.ceil(raw_matchup * (matchup.last_day - matchup.first_day + 1) - 1e-8)
    elif int(raw_matchup) == raw_matchup:
        limit = int(raw_matchup)
    else:
        raise SourceError("ESPN returned a fractional fixed matchup limit")
    settings_limit = limit
    if planning_limit is not None:
        limit = planning_limit
    applicable = []
    if limit is not None:
        applicable.append(limit - matchup.used)
    if raw_season >= 0:
        applicable.append(int(raw_season) - matchup.season_used)
    remaining = max(0, min(applicable)) if applicable else None
    usable = max(0, remaining - matchup.pending_adds) if remaining is not None else None
    return AcquisitionBudget(limit, remaining, usable, settings_limit)
