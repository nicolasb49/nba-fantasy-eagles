"""Rest-of-season roster strategy and fantasy playoff schedule in the dashboard."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

from streaming.planner import SLOT_NAMES


def _schedule_view(report):
    calendar, schedule = report["calendar"], report["schedule"]
    st.subheader("NBA playoff schedules")
    if calendar["rounds"]:
        options = ["All rounds", *(r["name"] for r in calendar["rounds"])]
        period = st.selectbox("Playoff round", options, key="season_playoff_round")
    else:
        period = "All rounds"
    rows = []
    for team in schedule["teams"]:
        chosen = next((r for r in team["rounds"] if r["name"] == period), None)
        rows.append({
            "NBA team": team["team"], "NBA remaining": team["nba_remaining"],
            "Through fantasy final": team["fantasy_remaining"],
            "Playoff games": chosen["games"] if chosen else team["playoff_games"],
            "Light-slate games": chosen["light_games"] if chosen else team["light_playoff_games"],
            "Back-to-backs": chosen["back_to_backs"] if chosen else team["playoff_back_to_backs"],
            "Overall playoff grade": team["grade"],
        })
    if rows:
        st.dataframe(pd.DataFrame(rows).sort_values(["Playoff games", "Light-slate games"], ascending=False),
                     hide_index=True, width="stretch")
    st.caption(f"A light slate has at most {schedule['light_slate_threshold']} scheduled NBA games. "
               f"Schedule grades compare games plus half a point per light-slate game. "
               f"The latest published NBA game date is {schedule['nba_end']}.")


def show_season(report, stale, refresh):
    if st.button("Refresh season strategy", key="refresh_season"):
        refresh()
    calendar = report.get("calendar")
    if not calendar:
        st.info("Refresh to build rest-of-season projections and verify your ESPN playoff calendar.")
        return
    generated = datetime.fromisoformat(report["generated_at"])
    if stale or generated.date() != datetime.now(generated.tzinfo).date():
        st.warning("These projections use an older roster or NBA schedule. Refresh to see the latest opportunity.")
    local = generated.astimezone(ZoneInfo("Europe/Berlin"))
    st.caption(f"Updated {local:%d %b %Y, %H:%M %Z} · NBA scoring dates")
    deadline = report["rules"].get("deadline")
    if deadline:
        deadline_local = datetime.fromisoformat(deadline).astimezone(ZoneInfo("Europe/Berlin"))
        st.caption(f"ESPN trade deadline {deadline_local:%d %b %Y, %H:%M %Z}")
    st.subheader("Fantasy playoff calendar")
    if calendar["rounds"]:
        st.dataframe(pd.DataFrame([{
            "Round": window["name"], "ESPN matchup": window["matchup_period"],
            "ESPN weeks": ", ".join(map(str, window["espn_weeks"])),
            "Starts": window["start"], "Ends": window["end"],
        } for window in calendar["rounds"]]), hide_index=True, width="stretch")
        if not calendar["bracket_seeded"]:
            st.caption(f"ESPN has yet to seed the {calendar['playoff_teams']}-team championship bracket. "
                       "Playoff figures assume qualification.")
    elif calendar["playoff_issue"]:
        st.warning(calendar["playoff_issue"])

    strategy = report["season_strategy"]
    baseline = strategy["baseline"]
    st.subheader("Projected usable roster points")
    columns = st.columns(2 + len(baseline["rounds"]))
    columns[0].metric("Fantasy season remaining", f"{baseline['season']:,.1f}")
    columns[1].metric("Remaining usable starts", f"{baseline['season_starts']:,}")
    for col, (name, row) in zip(columns[2:], baseline["rounds"].items()):
        col.metric(name, f"{row['points']:,.1f}", f"{row['starts']} starts")
    roster_ids = report["teams"][str(report["own_team_id"])]["roster"]
    with st.expander("Individual rest-of-season projections"):
        players = [report["players"][str(pid)] for pid in roster_ids]
        st.dataframe(pd.DataFrame([{
            "Player": p["name"], "NBA remaining games": p["season_games"],
            "NBA season points": p["season_points"], "NBA stress": p["season_stress"],
            "NBA upside": p["season_upside"], "Fantasy season points": p["fantasy_points"],
            **p["round_points"], "Coverage": p["forecast_quality"],
        } for p in players]).sort_values("Fantasy season points", ascending=False),
                     hide_index=True, width="stretch")
        st.caption("Individual totals count all projected games. Team totals above use eligible starters.")
    if calendar["rounds"]:
        st.dataframe(pd.DataFrame([{
            "Lineup slot": name,
            "Currently active players eligible": sum(
                slot in report["players"][str(pid)]["slots"]
                and report["players"][str(pid)]["lineup_slot"] != 13 for pid in roster_ids),
            "Open slots on playoff slate days": baseline["playoff_open_slots"].get(name, 0),
        } for slot, cap in report["rules"]["starters"].items()
            for name in (SLOT_NAMES[int(slot)],) if cap]), hide_index=True, width="stretch")
    st.subheader("Roster decisions")
    if strategy["holds"]:
        st.dataframe(pd.DataFrame([{
            "Priority hold": row["player"], "ESPN injury": row["injury"],
            "Remaining lineup points lost if released": row["remaining_lineup_value"],
            "Playoff lineup points lost if released": row["playoff_lineup_value"],
            **row["round_lineup_value"],
        } for row in strategy["holds"]]), hide_index=True, width="stretch")
    players = report["players"]
    if strategy["targets"]:
        sort = st.selectbox("Acquisition priority", ["Balanced", "Next 14 days", "Fantasy season", "Playoffs"])
        ranking = {"Next 14 days": "short", "Fantasy season": "season", "Playoffs": "playoffs"}
        order = sorted(strategy["targets"], key=lambda row: -row["gain"][ranking[sort]]) if sort in ranking else strategy["targets"]
        st.dataframe(pd.DataFrame([{
            "Acquire": players[str(row["add"])]["name"],
            "Release": players[str(row["drop"])]["name"] if row["drop"] is not None else "Open roster slot",
            "14d gain": row["gain"]["short"], "Season gain": row["gain"]["season"],
            "Playoff gain": row["gain"]["playoffs"], **row["round_gain"],
        } for row in order]), hide_index=True, width="stretch")
    else:
        st.caption("No shortlisted replacement improved the remaining season or playoffs.")
    st.caption(f"Compared {strategy['plans_evaluated']} feasible roster changes. "
               "Check the live ESPN acquisition budget in Streaming before placing a claim.")
    if strategy["trade_targets"]:
        st.dataframe(pd.DataFrame([{
            "Trade partner": row["team"],
            "Send": ", ".join(players[str(pid)]["name"] for pid in row["sends"]),
            "Receive": ", ".join(players[str(pid)]["name"] for pid in row["receives"]),
            "Your 14d gain": row["gain"]["short"], "Your season gain": row["gain"]["season"],
            "Your playoff gain": row["gain"]["playoffs"],
            "Their playoff gain": row["other_gain"]["playoffs"],
        } for row in strategy["trade_targets"]]), hide_index=True, width="stretch")
    _schedule_view(report)
