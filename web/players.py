"""Roster and player views over the shared forecast and league data."""
import json
import sqlite3

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go

from dashboard import player_history

from .data import TEAM_ID
from .ui import card, chart, details, filters, local_time, metrics, note, number, panel, select, table


def roster(data, query):
    players = data["players"]
    roster = players.loc[players["status"] == "ROSTER"]
    points = [roster[f"points_{h}d"].sum(min_count=1) if f"points_{h}d" in roster else None for h in (7, 14)]
    blocks = [metrics(card("Rostered players", len(roster)),
                      card("Projected roster points · 7 days", number(points[0], 0)),
                      card("Projected roster points · 14 days", number(points[1], 0)))]
    if not roster.empty:
        show = {"player": "Player", "positions": "Eligibility", "status": "Availability", "injury_status": "ESPN injury",
                "points_7d": "7-day points", "games_7d": "7-day games", "points_14d": "14-day points",
                "games_14d": "14-day games", "low_14d": "80% low", "high_14d": "80% high"}
        rank = "points_14d" if "points_14d" in roster else "player"
        roster = roster.sort_values(rank, ascending=rank == "player", na_position="last")
        items = []
        if rank == "points_14d":
            figure = px.bar(roster.sort_values(rank), x=rank, y="player", orientation="h",
                            color="injury_status", labels={rank: "Fantasy points", "player": "Player",
                                                           "injury_status": "ESPN designation"})
            figure.update_yaxes(title=None)
            items.extend([chart(figure, height=390),
                          note(f"Individual totals cover {roster[rank].count()} of {len(roster)} players. "
                               "Streaming projections apply lineup limits.")])
        items.append(table(roster[[column for column in show if column in roster]].rename(columns=show)))
        blocks.append(panel("Current roster", *items))
    else:
        blocks.append(note("The latest snapshot contains no roster players.", "info"))
    weaknesses = data["recommendations"].get("summary", {}).get("weaknesses", [])
    blocks.append(panel("Lowest projected roster slots", table(weaknesses,
                        empty="No recommendations have been published for this snapshot.")))
    return blocks


def league(data, query):
    teams, rosters = data["fantasy_teams"], data["fantasy_rosters"]
    if teams.empty:
        return [note("Refresh league rosters to load every fantasy team and its players.", "info")]
    snapshot = data["snapshot"]
    overview = teams.assign(is_mine=teams.team_id.eq(TEAM_ID))
    labels = teams.team_name.str.strip().copy()
    has_abbrev = teams.abbreviation.fillna("").ne("")
    labels.loc[has_abbrev] += " (" + teams.loc[has_abbrev, "abbreviation"] + ")"
    duplicates = labels.duplicated(keep=False) | labels.eq("All teams")
    labels.loc[duplicates] += " #" + teams.loc[duplicates, "team_id"].astype(str)
    team = select(query, "team", "Fantasy team", {"all": "All teams", **dict(zip(teams.team_id, labels))})
    if team["value"] != "all":
        rosters = rosters.loc[rosters.team_id.eq(int(team["value"]))]
    return [
        note(f"Last synced {local_time(snapshot['observed_at'])} · ESPN scoring period {snapshot['period']}"),
        panel(f"{len(teams)} fantasy teams", table(overview[["team_name", "abbreviation", "roster_size", "is_mine"]]
              .rename(columns={"team_name": "Team", "abbreviation": "Abbr.", "roster_size": "Players",
                               "is_mine": "Your team"}))),
        panel("League rosters", filters(query, team, anchor="rosters"),
              table(rosters[["team_name", "player", "lineup_slot", "positions", "injury_status"]]
                    .rename(columns={"team_name": "Team", "player": "Player", "lineup_slot": "Lineup slot",
                                     "positions": "Eligible positions", "injury_status": "ESPN injury"}), search=True),
              anchor="rosters"),
    ]


def emerging(data, query):
    players = data["players"]
    available = players.loc[players["status"].isin(("FREEAGENT", "WAIVERS"))]
    candidates = (available.loc[available["emerging_candidate"]].copy()
                  if "emerging_candidate" in available else available.iloc[0:0].copy())
    horizon_filter = select(query, "horizon", "Forecast horizon", {7: "7 days", 14: "14 days"}, 14)
    horizon = int(horizon_filter["value"])
    fields = [horizon_filter]
    if "opportunity" in candidates and not candidates.empty:
        choices = ["All", *sorted(candidates["opportunity"].dropna().unique())]
        opportunity = select(query, "opportunity", "Opportunity", choices)
        fields.append(opportunity)
        if opportunity["value"] != "All":
            candidates = candidates[candidates.opportunity.eq(opportunity["value"])]
    items = [filters(query, *fields, anchor="emerging")]
    if candidates.empty:
        items.append(note("No available players match the current opportunity and availability filters.", "info"))
    else:
        score, games = f"points_{horizon}d", f"games_{horizon}d"
        candidates = candidates.sort_values(score, ascending=False, na_position="last")
        cols = {"player": "Player", "status": "Availability", "positions": "Positions", "injury_status": "ESPN injury",
                score: f"Projected points · {horizon}d", games: "Scheduled games"}
        display = candidates[list(cols)].rename(columns=cols)
        display["80% forecast range"] = [f"{number(lo)} – {number(hi)}"
                                         for lo, hi in zip(candidates[f"low_{horizon}d"], candidates[f"high_{horizon}d"])]
        for field, label in (
            ("opportunity", "Opportunity"), ("opportunity_drivers", "Teammates"),
            ("teammate_minutes_delta", "Next-game minute change from teammates"),
            ("teammate_involvement_delta", "Next-game involvement change from teammates"),
            (f"opportunity_adjustment_{horizon}d", "Fantasy points adjustment"),
        ):
            if field in candidates:
                display[label] = candidates[field]
        figure = px.bar(candidates.head(15).sort_values(score), x=score, y="player", orientation="h",
                        labels={score: "Fantasy points", "player": "Player"})
        figure.update_yaxes(title=None)
        items.extend([chart(figure), table(display, search=True)])
    watch = data["injury_watch"]
    if watch.empty:
        injuries = note("No recent report or observed absence or return appears in the current forecast.")
    else:
        visible = watch.rename(columns={
            "player": "Player", "status": "Report status", "source": "Source", "observed_at": "Observed at",
            "availability_evidence": "Forecast evidence", "consecutive_misses": "Games missed",
            "returning": "Returning", "next_game_play_probability": "Next-game play estimate",
            "detail": "Report details",
        }).drop(columns=["player_id", "team_id"])
        injuries = table(visible, percents=("Next-game play estimate",), search=True)
    return [
        panel("Emerging free agents and waiver players", *items,
              note="Compare temporary vacancies with players keeping a larger role when teammates return.",
              anchor="emerging"),
        details("Current injury reports, absences and returns",
                note("Report status is shown as published. Forecast evidence reflects the latest usable observation."),
                injuries),
    ]


def player(data, query, db_path):
    players = data["players"]
    if players.empty:
        return [note("No players in the current league snapshot.", "info")]
    display = dict(zip(players["player_id"], players["player"] + " · " + players["status"]))
    forecastable = players.loc[players["points_14d"].notna()] if "points_14d" in players else players.iloc[0:0]
    preferred = forecastable.loc[forecastable["status"] == "ROSTER"]
    if preferred.empty:
        preferred = forecastable
    default = (preferred.sort_values("points_14d", ascending=False).iloc[0]["player_id"]
               if not preferred.empty else players.iloc[0]["player_id"])
    control = select(query, "id", "Player", display, default, search=True)
    player_id = int(control["value"])
    selected = players.loc[players["player_id"] == player_id].iloc[0]
    info = [filters(query, control, anchor="player"), note(
        f"{selected['positions']} · {selected['status']} · ESPN injury "
        f"{selected['injury_status'] if pd.notna(selected.get('injury_status')) else 'not reported'}")]
    if pd.isna(selected.get("points_14d")):
        info.append(note("No current projection. Check forecast freshness and current-season appearances.", "info"))
    cards = []
    for horizon in (7, 14):
        low, high = selected.get(f"low_{horizon}d"), selected.get(f"high_{horizon}d")
        games = selected.get(f"games_{horizon}d")
        appearances = selected.get(f"expected_games_{horizon}d")
        method, group = selected.get(f"interval_method_{horizon}d"), selected.get(f"uncertainty_group_{horizon}d")
        cards.append(card(f"{horizon}-day projection", number(selected.get(f"points_{horizon}d")),
                          f"{number(low)} – {number(high)} 80% interval · {number(games, 0)} scheduled games"))
        if pd.notna(appearances):
            info.append(note(f"{horizon} days · {number(appearances)} expected appearances"
                             + (f" · {method} ({group if pd.notna(group) else 'pooled'}) uncertainty"
                                if pd.notna(method) else "")))
    role, production = selected.get("role_shift_14d"), selected.get("production_shift_14d")
    if pd.notna(role) or pd.notna(production):
        info.append(note(f"Role {role if pd.notna(role) else '—'} · Production {production if pd.notna(production) else '—'}. "
                         "Signals compare the latest five team opportunities with the preceding ten."))
    availability = []
    if pd.notna(prob := selected.get("next_game_play_probability")):
        availability.extend([metrics(card("Next-game play estimate", f"{prob:.0%}", selected.get("availability_evidence")),
                                     card("Minutes if playing", number(selected.get("next_game_minutes_if_playing"))),
                                     card("Consecutive games missed", number(selected.get("consecutive_misses"), 0))),
                             note("Early return from an extended absence." if str(selected.get("returning")).lower() == "true" else "")])
    if pd.notna(detail := selected.get("injury_detail")):
        availability.append(note(f"{detail} ({selected.get('injury_observed_at')})"))
    if pd.notna(opportunity := selected.get("opportunity")) and opportunity != "no opportunity signal":
        drivers = selected.get("opportunity_drivers")
        availability.append(note(opportunity.capitalize() + (f" · {drivers}" if pd.notna(drivers) else "")))
    if pd.notna(missed := selected.get("if_next_game_missed_14d")):
        availability.append(note(f"14-day projection if the next game is missed · {number(missed)} points"))
    blocks = [panel(selected["player"], info[0], info[1], metrics(*cards), *info[2:], anchor="player")]
    if availability:
        blocks.append(panel("Availability and role", *availability))
    try:
        history = player_history(db_path, player_id, json.loads(data["snapshot"]["scoring_json"]))
    except (sqlite3.Error, ValueError, KeyError) as exc:
        blocks.append(note(f"Could not calculate historical fantasy points: {exc}", "error"))
        return blocks
    if history.empty:
        blocks.append(note("No identified completed game history is available for this player.", "info"))
    else:
        figure = go.Figure()
        figure.add_scatter(x=history["game_date"], y=history["fantasy_points"], mode="lines+markers", name="Game points")
        figure.add_scatter(x=history["game_date"], y=history["rolling5"], mode="lines", name="5-game average")
        figure.update_layout(xaxis_title="Game date", yaxis_title="League fantasy points", hovermode="x unified")
        fields = ["game_date", "season", "fantasy_points", "minutes", "pts", "reb", "ast", "stl", "blk", "turnovers"]
        blocks.append(panel("League-scored game history", chart(figure),
                            table(history[fields].sort_values("game_date", ascending=False).head(20))))
    return blocks
