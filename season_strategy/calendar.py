"""Resolve this ESPN league's actual scoring windows and published NBA schedule."""
from datetime import datetime, timedelta
from urllib.parse import urlencode

from foundation.http import FANTASY, SourceError, fetch
from streaming.espn import NBA_TIME


def resolve_calendar(document, now, headers, get=fetch):
    status = document["status"]
    settings = document["settings"]["scheduleSettings"]
    current = document["scoringPeriodId"]
    if status["latestScoringPeriod"] != current:
        raise SourceError("ESPN returned inconsistent current scoring-day IDs")
    if status.get("standingsUpdateDate"):
        publication = datetime.fromtimestamp(status["standingsUpdateDate"] / 1000, NBA_TIME)
        if publication.date() != now.date():
            raise SourceError("ESPN has not published today's fantasy scoring day")
    final = status["finalScoringPeriod"]
    if final < current:
        raise SourceError("The fantasy league has no remaining scoring days")

    def as_date(day):
        return (now.date() + timedelta(days=day - current)).isoformat()

    regular = settings["matchupPeriodCount"]
    groups = sorted((int(number), weeks) for number, weeks in settings["matchupPeriods"].items()
                    if int(number) > regular and weeks)
    calendar = {"current_scoring_period": current, "final_scoring_period": final,
                "fantasy_end": as_date(final), "playoff_teams": settings["playoffTeamCount"],
                "rounds": [], "playoff_issue": None}
    if not groups or not settings["playoffTeamCount"]:
        calendar["playoff_issue"] = "ESPN has no configured championship rounds."
        return calendar

    url = f"{FANTASY}/seasons/{document['seasonId']}/segments/0/leagues/{document['id']}"
    expected_length = sum(len(weeks) * 7 for _, weeks in groups)
    proposed_boundary = final - expected_length
    if proposed_boundary < status["firstScoringPeriod"]:
        calendar["playoff_issue"] = "The playoff week settings extend outside ESPN's scoring calendar."
        return calendar

    def markers(day):
        params = urlencode({"view": "mMatchupScore", "scoringPeriodId": day})
        view = get(f"{url}?{params}", headers)
        if view["scoringPeriodId"] != day:
            raise SourceError("ESPN returned an unexpected scoring day while verifying the playoff calendar")
        return {match["matchupPeriodId"] for match in view["schedule"]
                if any("rosterForCurrentScoringPeriod" in (match.get(side) or {})
                       for side in ("home", "away"))}

    start_markers = markers(proposed_boundary + 1)
    if markers(proposed_boundary) != {regular} or start_markers not in (set(), {groups[0][0]}):
        calendar["playoff_issue"] = "ESPN's scoring-day boundaries could not be reconciled with its playoff week settings."
        return calendar

    start = proposed_boundary + 1
    names = {1: "Championship", 2: "Semifinal"}
    for index, (number, weeks) in enumerate(groups, 1):
        if index > 1 and markers(start) not in (set(), {number}):
            calendar["rounds"] = []
            calendar["playoff_issue"] = "ESPN reported a different playoff round on the proposed start date."
            return calendar
        end = start + len(weeks) * 7 - 1
        calendar["rounds"].append({
            "name": names.get(len(groups) - index + 1, f"Playoff round {index}"),
            "matchup_period": number, "espn_weeks": weeks, "scoring_days": len(weeks) * 7,
            "first_scoring_period": start, "last_scoring_period": end,
            "start": as_date(start), "end": as_date(end),
        })
        start = end + 1
    calendar["regular_end"] = as_date(proposed_boundary)
    calendar["bracket_seeded"] = bool(start_markers)
    return calendar
