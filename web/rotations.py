"""Interactive presentations of validated team and player rotations."""
from collections import Counter
from contextlib import closing
from datetime import date, timedelta
from html import escape
import json
import sqlite3

from flask import url_for
import plotly.graph_objects as go

from forecast.rotation_analytics import (Archive, SITUATIONS, game_length, includes, period_start,
                                         substitution_counts, summarize, teammate_comparison)

from .ui import card, chart, details, filters, metrics, note, panel, select, source, table

COLORS = {"closing": "#80d9a1", "garbage": "#e9ab67", "other": "#7899bf"}
SITUATION_NAMES = {**SITUATIONS, "other": "Other minutes"}


def _day(query, key, fallback):
    try:
        return date.fromisoformat(query.get(key, fallback)).isoformat()
    except (TypeError, ValueError):
        return fallback


def _period(period):
    return f"Q{period}" if period <= 4 else f"OT{period - 4}"


def _clock(period, elapsed):
    value = max(0, game_length(period) - elapsed)
    minutes, seconds = divmod(int(value), 60)
    if value % 1:
        return f"{minutes}:{seconds:02d}.{round(value % 1 * 1000):03d}".rstrip("0")
    return f"{minutes}:{seconds:02d}"


def _sankey(pairs, names):
    links = pairs.most_common(24)
    exited = list(dict.fromkeys(pair[0] for pair, _ in links))
    entered = list(dict.fromkeys(pair[1] for pair, _ in links))
    labels = [escape(names.get(pid, str(pid))) for pid in (*exited, *entered)]
    figure = go.Figure(go.Sankey(
        arrangement="snap",
        node={"label": labels, "color": ["#486d5f"] * len(exited) + ["#8ad6a4"] * len(entered),
              "pad": 12, "thickness": 14, "line": {"color": "#365245", "width": 1}},
        link={"source": [exited.index(pair[0]) for pair, _ in links],
              "target": [len(exited) + entered.index(pair[1]) for pair, _ in links],
              "value": [count for _, count in links], "color": "rgba(132,208,163,.25)",
              "hovertemplate": "%{source.label} → %{target.label}<br>%{value} substitutions<extra></extra>"},
    ))
    return chart(figure, height=max(285, 23 * max(len(exited), len(entered)) + 48),
                 label="Substitution flow from outgoing to incoming player")


def _timeline(stints, names, ordered, situation):
    if not stints:
        return None
    periods = sorted({row.period for row in stints})
    player_labels = {pid: escape(names.get(pid, str(pid))) for pid in ordered}
    merged = {}
    for stint in stints:
        if not stint.seconds or not includes(stint, situation):
            continue
        for pid in stint.lineup:
            key = (pid, stint.period, stint.situation)
            intervals = merged.setdefault(key, [])
            if intervals and intervals[-1][1] == stint.start:
                intervals[-1] = (intervals[-1][0], stint.end)
            else:
                intervals.append((stint.start, stint.end))

    figure = go.Figure()
    for band, color in COLORS.items():
        spans = [(pid, period, start, end) for (pid, period, status), intervals in merged.items()
                 if band == status for start, end in intervals]
        if not spans:
            continue
        figure.add_bar(
            orientation="h", name=SITUATION_NAMES[band], marker={"color": color}, width=.56,
            y=[player_labels[pid] for pid, _, _, _ in spans],
            base=[(period_start(period) + start) / 60 for _, period, start, _ in spans],
            x=[(end - start) / 60 for _, _, start, end in spans],
            customdata=[(_period(period), _clock(period, start), _clock(period, end)) for _, period, start, end in spans],
            hovertemplate="%{y}<br>%{customdata[0]} · %{customdata[1]} → %{customdata[2]}<br>"
                          "%{x:.2f} min<extra>%{fullData.name}</extra>",
        )
    final = period_start(periods[-1]) + game_length(periods[-1])
    for period in periods[1:]:
        figure.add_vline(x=period_start(period) / 60, line_color="#456258", line_width=1)
    figure.update_layout(barmode="overlay", xaxis={
        "range": [0, final / 60], "tickmode": "array",
        "tickvals": [(period_start(p) + game_length(p) / 2) / 60 for p in periods],
        "ticktext": [_period(p) for p in periods], "title": "Elapsed game time",
    }, yaxis={"categoryorder": "array", "categoryarray": list(reversed(list(player_labels.values())))})
    return chart(figure, height=max(295, len(ordered) * 25 + 105), label="Player minutes by quarter and overtime")


def _history(games, game_minutes, names, ordered, selected):
    # Keep chart labels legible, with complete date-range totals in the cards and tables.
    displayed = games[-60:]
    labels = [game.label for game in displayed]
    rows = list(dict.fromkeys([selected, *ordered]))[:14]

    def value(pid, game):
        totals, minutes = game_minutes[game.id][:2]
        return round(minutes[pid] / 60, 2) if totals[pid] else None

    history = go.Figure(go.Scatter(x=labels, y=[value(selected, game) for game in displayed],
                                   mode="lines+markers", connectgaps=False, marker={"size": 6}))
    history.update_layout(xaxis={"type": "category", "showticklabels": len(displayed) <= 12},
                          yaxis_title="Minutes", hovermode="x")
    heat = go.Figure(go.Heatmap(
        x=labels, y=[escape(names.get(pid, str(pid))) for pid in rows],
        z=[[value(pid, game) for game in displayed] for pid in rows],
        colorscale=[[0, "#192b23"], [.30, "#315d49"], [.65, "#66ac81"], [1, "#b0f5ca"]],
        zmin=0, colorbar={"title": "min", "thickness": 10},
        hoverongaps=False, hovertemplate="%{y} · %{x}<br>%{z:.1f} minutes<extra></extra>",
    ))
    heat.update_layout(xaxis={"type": "category", "showticklabels": len(displayed) <= 12},
                       yaxis={"autorange": "reversed"})
    return (chart(history, height=260, label="Historical playing-time trend"),
            chart(heat, height=max(290, len(rows) * 24 + 70), label="Playing time heatmap by game and player"))


def rotations(data, query, db_path, now):
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        archive = Archive(db, now)
        if not archive.games:
            return [note("Fetch and validate NBA play-by-play to open Rotation analytics.", "info")]
        latest = archive.games[-1]
        teams = dict(sorted(archive.teams.items(), key=lambda item: item[1]))
        select_team = select(query, "team", "NBA team", teams, latest.home)
        team = int(select_team["value"])
        team_log = [game for game in archive.games if team in (game.home, game.away)]
        default_end = team_log[-1].day
        default_start = (date.fromisoformat(default_end) - timedelta(days=27)).isoformat()
        start = _day(query, "start", default_start)
        end = _day(query, "end", default_end)
        selected_situation = select(query, "situation", "Game situation", SITUATIONS)
        situation = selected_situation["value"]
        games = archive.team_games(team, start, end)
        select_game = select(query, "game", "Game", {"latest": "Latest in range", "all": "All games",
                                                   **{game.id: game.label for game in reversed(games)}})
        controls = [select_team, {"type": "date", "key": "start", "label": "From (NBA date)", "value": start},
                    {"type": "date", "key": "end", "label": "Through (NBA date)", "value": end},
                    select_game, selected_situation]
        blocks = [panel("Rotation filters", filters(query, *controls, auto=False), anchor="rotation-filters", note=
                        "Choose a team and date window. A game selection focuses the flow and timeline.")]
        if not games:
            return [*blocks, note("No validated games in this selection. Adjust the dates or team.", "info")]
        game_value = select_game["value"]
        game = next((game for game in games if str(game.id) == game_value), games[-1])
        stints, swaps, names = archive.read(team, games)
        if not any(stints.values()):
            return [*blocks, note("This date range has no usable lineup intervals.", "info")]
        return [*blocks, *_report(db, data, query, games, game, game_value == "all", team,
                                  teams[team], stints, swaps, names, situation)]


def _report(db, data, query, games, game, all_games, team, team_label, stints, swaps, names, situation):
    game_minutes = {item.id: summarize(stints[item.id], situation) for item in games}
    all_stints = [span for item in games for span in stints[item.id]]
    totals, minutes, closing_minutes, garbage_minutes, lineups = summarize(all_stints, situation)
    if not totals:
        return [note("The selected games have no measurable playing time.", "info")]
    ordered = sorted(totals, key=lambda pid: (-minutes[pid], -totals[pid], names.get(pid, "")))
    names = {pid: names.get(pid, str(pid)) for pid in totals}
    player_filter = select(query, "player", "Rotation player", {pid: names[pid] for pid in ordered})
    selected = int(player_filter["value"])
    teammate_filter = select(query, "teammate", "Compare teammate", {"none": "Select teammate",
                             **{pid: names[pid] for pid in ordered if pid != selected}})
    teammate = int(teammate_filter["value"]) if teammate_filter["value"] != "none" else None
    focus = [item.id for item in games] if all_games else [game.id]
    pairs = Counter()
    for gid in focus:
        pairs.update(substitution_counts(stints[gid], swaps[gid], situation))
    blocks = [metrics(card("Team", team_label, SITUATIONS[situation]), card("Validated games", len(games)),
                      card("Substitutions", sum(pairs.values()), "All games in range" if all_games else game.label),
                      card("Lineup combinations", len(lineups), "In this date range"))]
    blocks.append(panel("Substitution flow",
                        _sankey(pairs, names) if pairs else note("No substitutions in this situation.", "info"),
                        details("Substitution counts", table([{
                            "Exited": names.get(out, str(out)), "Entered": names.get(inc, str(inc)), "Times": count,
                        } for (out, inc), count in pairs.most_common()], search=True)) if pairs else None,
                        note="Outgoing players on the left and replacements on the right. "
                             "Hover over a connection for its count. The diagram shows up to 24 pairs."))
    starters = set(stints[game.id][0].lineup) if stints[game.id] else set()
    full, played = game_minutes[game.id][:2]
    timeline_order = sorted(full, key=lambda pid: (pid not in starters, -full[pid], names.get(pid, "")))
    blocks.append(panel("Player rotation timeline", _timeline(stints[game.id], names, timeline_order, situation),
                        table([{"Player": names[pid], "Started": pid in starters,
                                "Selected minutes": round(played[pid] / 60, 1),
                                "Total game minutes": round(full[pid] / 60, 1)} for pid in timeline_order]),
                        source("Open game on ESPN", f"https://www.espn.com/nba/game/_/gameId/{game.id}"),
                        note=f"{game.label}. {SITUATIONS[situation]}. All quarters and overtime are shown on the time axis."))
    appearances = Counter(pid for value in game_minutes.values() for pid in value[0])
    cards = []
    for pid in ordered:
        params = {key: query[key] for key in ("team", "start", "end", "game", "situation") if key in query}
        params.update(player=pid)
        params.pop("teammate", None)
        cards.append({"name": names[pid], "minutes": f"{minutes[pid] / 60 / appearances[pid]:.1f}",
                      "role": "per appearance", "games": appearances[pid],
                      "closing": f"{closing_minutes[pid] / 60:.0f} min",
                      "garbage": f"{garbage_minutes[pid] / 60:.0f} min", "selected": pid == selected,
                      "url": url_for("page", slug="rotations", _anchor="player-trends", **params)})
    trend, heatmap = _history(games, game_minutes, names, ordered, selected)
    blocks.extend([
        panel("Rotation summary", {"kind": "rotation_players", "players": cards},
              note="Averages use all validated appearances in the date range. Closing and garbage totals follow the situation filter."),
        panel(f"Playing time · {names[selected]}", filters(query, player_filter, anchor="player-trends"),
              trend, heatmap, note="Most recent 60 games and 14 players in the selection. "
              "A gap means the player had no recorded minutes in a validated lineup for that game.",
              anchor="player-trends"),
    ])
    lineup_rows = [{"Lineup": " · ".join(names[pid] for pid in five), "Minutes": round(seconds / 60, 1)}
                   for five, seconds in lineups.most_common()]
    comparisons = teammate_comparison(db, team, [item.id for item in games], all_stints, situation, selected,
                                      teammate, json.loads(data["snapshot"]["scoring_json"])) if teammate else []
    blocks.extend([
        panel("Lineup combinations", table(lineup_rows, search=True,
                                         empty="No qualifying lineup minutes in this situation.")),
        panel("Teammate on/off", filters(query, teammate_filter, anchor="teammate"), table(comparisons) if teammate else
              note(f"Choose a teammate to compare court time with {names[selected]}."),
              note="On-court scoring rates need ten minutes per split. Individual fantasy points compare whole games "
                   "with an appearance or explicit DNP by the teammate across this date range.", anchor="teammate"),
    ])
    return blocks
