"""Espn scoring and matchup date helpers for the opponent preview."""
from dataclasses import dataclass
from datetime import timedelta
from fractions import Fraction
from math import gcd

from foundation.http import FANTASY, SITE, SourceError, fantasy_cookie, fetch
from streaming.espn import matchup_at


@dataclass(frozen=True)
class ScoringWindow:
    number: int
    start: int
    end: int
    pairing: dict


def opponent_in(pairing, team_id):
    return next((side["teamId"] for side in (pairing.get("home"), pairing.get("away"))
                 if side and side.get("teamId") != team_id), None)


def next_window(current, season, league_id, team_id, get=fetch, headers=None):
    if current.last_day >= current.final_scoring_day:
        return None
    headers = fantasy_cookie() if headers is None else headers
    url = f"{FANTASY}/seasons/{season}/segments/0/leagues/{league_id}"
    start = current.last_day + 1
    number = matchup_at(url, start, get, headers)
    pairing = next((pair for pair in current.schedule if pair["matchupPeriodId"] == number
                    and any((pair.get(side) or {}).get("teamId") == team_id
                            for side in ("home", "away"))), None)
    if pairing is None or opponent_in(pairing, team_id) is None:
        return None
    end = start
    while end < current.final_scoring_day and matchup_at(url, end + 1, get, headers) == number:
        end += 1
    return ScoringWindow(number, start, end, pairing)


def banked_points(pairing, team_id):
    side = next(side for side in (pairing.get("home"), pairing.get("away"))
                if side and side.get("teamId") == team_id)
    value = side.get("totalPointsLive")
    return float(value if value is not None else side["totalPoints"])


def scoring_rules(settings, window, team_id):
    scoring = settings["scoringSettings"]
    playoffs = window.number > settings["scheduleSettings"]["matchupPeriodCount"]
    home_bonus = scoring["playoffHomeTeamBonus" if playoffs else "homeTeamBonus"]
    tie_rule = scoring["playoffMatchupTieRule" if playoffs else "matchupTieRule"]
    if scoring["scoringType"] != "H2H_POINTS" or home_bonus or tie_rule not in ("NONE", "HOME", "HOME_TEAM"):
        raise SourceError("The matchup simulator requires supported ESPN points scoring and tiebreak settings")
    quantum = gcd_fraction([Fraction(str(item["points"])) for item in scoring["scoringItems"]])
    own_home = window.pairing["home"]["teamId"] == team_id
    tie_winner = (1 if own_home else -1) if tie_rule in ("HOME", "HOME_TEAM") else 0
    return float(quantum), tie_winner


def gcd_fraction(values):
    nonzero = [abs(value) for value in values if value]
    if not nonzero:
        raise SourceError("The league has no positive scoring increment")
    common = nonzero[0]
    for value in nonzero[1:]:
        common = Fraction(gcd(common.numerator * value.denominator,
                              value.numerator * common.denominator),
                          common.denominator * value.denominator)
    return common


def recent_results(schedule, team_id, current_number):
    results = []
    for pair in schedule:
        rival = opponent_in(pair, team_id)
        if (pair["matchupPeriodId"] >= current_number or rival is None
                or not any((pair.get(side) or {}).get("teamId") == team_id for side in ("home", "away"))
                or pair.get("winner") not in ("HOME", "AWAY", "TIE")):
            continue
        try:
            own = banked_points(pair, team_id)
            opp = banked_points(pair, rival)
        except KeyError:
            continue
        home = pair["home"]["teamId"] == team_id
        won = pair["winner"] == ("HOME" if home else "AWAY")
        results.append({"matchup": pair["matchupPeriodId"], "points": own, "opponent_points": opp,
                        "result": "W" if won else "T" if pair["winner"] == "TIE" else "L"})
    return sorted(results, key=lambda row: row["matchup"])[-5:]


def remaining_game_fractions(games, now, get=fetch):
    """Use NBA regulation or overtime clocks for games already underway."""
    underway = {game["game_id"] for game in games if game["tipoff"].date() == now.date()
                and game["tipoff"] <= now and not game["final"]}
    if not underway:
        return {}
    payload = get(f"{SITE}/scoreboard?dates={now:%Y%m%d}&limit=100")
    remaining = {}
    seen = set()
    for event in payload["events"]:
        gid = int(event["id"])
        if gid not in underway:
            continue
        status = event["competitions"][0]["status"]
        if status["type"]["state"] == "in":
            period = status["period"]
            seconds = float(status["clock"])
            if period >= 1:
                remaining[gid] = max(0., min(1., (seconds + 720 * max(0, 4 - period)) / 2880))
        seen.add(gid)
    if underway - seen:
        raise SourceError("ESPN's live NBA scoreboard is missing a started game. Refresh the matchup shortly")
    return remaining


def scoring_date(today, current, period):
    return today + timedelta(days=period - current)
