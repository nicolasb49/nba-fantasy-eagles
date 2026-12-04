"""Count and grade the published NBA games that fall in verified fantasy windows."""
from datetime import timedelta

import numpy as np
import pandas as pd

LIGHT_SLATE = 6


def analyze_schedule(history, calendar, today, now):
    games = history.games[history.games.season.eq(history.season)]
    upcoming = games[games.status.eq("STATUS_SCHEDULED") & pd.to_datetime(games.tipoff, utc=True).gt(now)]
    names = {**dict(zip(games.home_id, games.home)), **dict(zip(games.away_id, games.away))}
    slates = upcoming.day.value_counts().to_dict()
    team_days = {}
    for team in names:
        team_days[team] = upcoming.loc[upcoming.home_id.eq(team) | upcoming.away_id.eq(team), "day"].tolist()
    results = []
    for team_id, team in sorted(names.items()):
        dates = team_days[team_id]
        rows = []
        last_day = calendar["fantasy_end"]
        for window in calendar["rounds"]:
            days = [d for d in dates if window["start"] <= d.isoformat() <= window["end"]]
            rows.append({"name": window["name"], "games": len(days),
                         "light_games": sum(slates[d] <= LIGHT_SLATE for d in days),
                         "back_to_backs": sum(d - timedelta(days=1) in dates for d in days)})
        results.append({
            "team_id": int(team_id), "team": team, "nba_remaining": len(dates),
            "fantasy_remaining": sum(day.isoformat() <= last_day for day in dates),
            "playoff_games": sum(row["games"] for row in rows) if rows else None,
            "light_playoff_games": sum(row["light_games"] for row in rows) if rows else None,
            "playoff_back_to_backs": sum(row["back_to_backs"] for row in rows) if rows else None,
            "rounds": rows,
        })
    if calendar["rounds"] and results and any(row["playoff_games"] for row in results):
        weights = [x["playoff_games"] + .5 * x["light_playoff_games"] for x in results]
        lower, upper = np.quantile(weights, [.25, .75])
        for row, weight in zip(results, weights):
            row["schedule_score"] = weight
            row["grade"] = ("Favorable" if weight > upper else
                            "Unfavorable" if weight < lower else "Middle")
    else:
        for row in results:
            row.update(schedule_score=None, grade="Unavailable")
    end = max((d for d in games.day if d >= today), default=today).isoformat()
    return {"nba_end": end, "light_slate_threshold": LIGHT_SLATE, "scheduled_games": len(upcoming),
            "teams": sorted(results, key=lambda x: (-(x["schedule_score"] or 0), x["team"])),
            "slates": {d.isoformat(): int(count) for d, count in sorted(slates.items())}}
