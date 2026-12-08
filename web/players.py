"""Roster and player views over the shared forecast and league data."""
import json
import sqlite3
from contextlib import closing
from datetime import datetime

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go

from dashboard import player_history
from forecast.injury_board import injury_index
from forecast.rotations import NBA, rotation_profile
from foundation.public import INJURY_URL

from .data import TEAM_ID
from .ui import card, chart, details, filters, local_time, metrics, note, number, panel, select, source, table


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
        candidates = candidates.sort_values(
            (["confirmed_absence_driver"] if "confirmed_absence_driver" in candidates else []) + [score],
            ascending=False, na_position="last")
        cols = {"player": "Player", "status": "Availability", "positions": "Positions", "injury_status": "ESPN injury",
                score: f"Projected points · {horizon}d", games: "Scheduled games"}
        display = candidates[list(cols)].rename(columns=cols)
        display["80% forecast range"] = [f"{number(lo)} – {number(hi)}"
                                         for lo, hi in zip(candidates[f"low_{horizon}d"], candidates[f"high_{horizon}d"])]
        for field, label in (
            ("opportunity", "Opportunity"), ("opportunity_drivers", "Teammates"),
            ("teammate_minutes_delta", "Next-game minute change from teammates"),
            ("teammate_involvement_delta", "Next-game involvement change from teammates"),
            ("next_game_opportunity_points_delta", "Next-game points from teammate changes"),
            ("opportunity_lift_games", "Modeled lift games in next 14 days"),
            ("opportunity_confidence", "Opportunity evidence"),
            ("confirmed_absence_driver", "ESPN lists a driver out"),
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
            "reported_at": "Report published", "expected_return": "ESPN estimated return",
            "injury_type": "Injury type", "body_side": "Side", "probability_basis": "Play estimate basis",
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
                source("ESPN injury feed", INJURY_URL), injuries),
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
    injury = injury_index(data, datetime.now(NBA)).get(player_id)
    if injury and (injury["outdated"] or injury["conflict"]):
        availability.append(note("Review the injury report before relying on an availability estimate.", "warning"))
    elif pd.notna(prob := selected.get("next_game_play_probability")):
        basis = selected.get("probability_basis")
        availability.extend([metrics(card("Next-game play estimate", f"{prob:.0%}",
                                          basis if pd.notna(basis) else selected.get("availability_evidence")),
                                     card("Minutes if playing", number(selected.get("next_game_minutes_if_playing"))),
                                     card("Consecutive games missed", number(selected.get("consecutive_misses"), 0))),
                             note("Early return from an extended absence." if str(selected.get("returning")).lower() == "true" else "")])
        low, high = selected.get("next_game_play_low"), selected.get("next_game_play_high")
        if pd.notna(low) and pd.notna(high):
            availability.append(note(f"95% sample interval {low:.0%}–{high:.0%}."))
    if pd.notna(detail := selected.get("injury_detail")):
        availability.append(note(f"{detail} ({selected.get('injury_observed_at')})"))
    if pd.notna(report := selected.get("report")):
        picked_at = selected.get("injury_reported_at")
        availability.append(note(f"ESPN report · {report}" +
                                 (f" · Published {local_time(picked_at)}" if pd.notna(picked_at) else "")))
    if pd.notna(expected := selected.get("injury_expected_return")):
        availability.append(note(f"ESPN estimated return · {expected}. This is a source estimate."))
    if pd.isna(selected.get("next_game_play_probability")) and pd.notna(basis := selected.get("probability_basis")):
        availability.append(note(basis))
    if source_link := source("ESPN injury source", selected.get("injury_source_url")):
        availability.append(source_link)
    if pd.notna(opportunity := selected.get("opportunity")) and opportunity != "no opportunity signal":
        drivers = selected.get("opportunity_drivers")
        availability.append(note(opportunity.capitalize() + (f" · {drivers}" if pd.notna(drivers) else "")))
        if pd.notna(selected.get("opportunity_confidence")):
            availability.append(note(f"Evidence {selected['opportunity_confidence']} · "
                                     f"next game {number(selected.get('teammate_minutes_delta'))} minutes and "
                                     f"{number(selected.get('next_game_opportunity_points_delta'))} fantasy points "
                                     "from changes in teammate availability · "
                                     f"lift in {number(selected.get('opportunity_lift_games'), 0)} scheduled games (14 days)."))
    if pd.notna(missed := selected.get("if_next_game_missed_14d")):
        availability.append(note(f"14-day projection if the next game is missed · {number(missed)} points"))
    blocks = [panel(selected["player"], info[0], info[1], metrics(*cards), *info[2:], anchor="player")]
    if availability:
        blocks.append(panel("Availability and role", *availability))
    try:
        with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            profile = rotation_profile(db, player_id, datetime.now(NBA), query.get("teammate", type=int),
                                       json.loads(data["snapshot"]["scoring_json"]))
    except (OSError, sqlite3.Error, ValueError, KeyError) as exc:
        blocks.append(note(f"Rotation archive unavailable: {exc}", "warning"))
        profile = None
    if profile:
        teammate = select(query, "teammate", "Compare a teammate", {"none": "Select teammate", **profile["teammates"]})
        blocks.append(panel("Observed NBA rotations",
                            note(f"{profile['appearances']} appearances in {profile['team_games']} validated team games."),
                            table(profile["minutes"]), details("Frequent lineups and substitutions",
                                                                table(profile["lineups"]), table(profile["replacements"])),
                            details("Competitive closing lineups", table(profile["closing_lineups"],
                                                                         empty="No qualifying closing minutes.")),
                            filters(query, teammate, anchor="rotations"),
                            table(profile["on_off"]) if profile["teammate"] else None,
                            note("On-court team scoring rates require ten minutes per split. Individual fantasy points "
                                 "compare whole games where the teammate appeared or had an explicit DNP.")
                            if profile["teammate"] else None,
                            source("Latest validated game", profile["source_url"]), anchor="rotations"))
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
