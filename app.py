"""Local NBA Fantasy Eagles decision dashboard. Run with streamlit run app.py."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from analyst.dashboard import show_analyst
from dashboard import (combine_forecasts, forecast_version, inputs_stale, league_rosters, player_history,
                       report_version)
from learning.dashboard import read_learning, show_learning
from season_strategy.dashboard import show_season
from trades.dashboard import show_trades

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("FANTASY_DATA_DIR", ROOT / "data")).expanduser()
DB_PATH = DATA_DIR / "fantasy.sqlite"
FORECAST_DIR = DATA_DIR / "forecasts"
FORECAST_PATH = FORECAST_DIR / "players.csv"
EVALUATION_PATH = FORECAST_DIR / "evaluation.json"
INJURY_WATCH_PATH = FORECAST_DIR / "injury_watch.csv"
RECOMMENDATION_PATH = DATA_DIR / "recommendations.json"
STREAMING_PATH = DATA_DIR / "streaming.json"
MATCHUP_PATH = DATA_DIR / "matchup.json"
TRADES_PATH = DATA_DIR / "trades.json"
LEARNING_STATUS_PATH = DATA_DIR / "learning-status.json"
LEAGUE_ID = 1099215579
TEAM_ID = 5
SEASON = 2027
VIEWS = ("Daily summary", "Roster overview", "Fantasy Analyst", "Add / Drop", "Streaming",
         "Matchup", "Trades", "Season strategy", "League teams", "Player analysis", "Emerging players",
         "Backtest & trends")

st.set_page_config(page_title="NBA Fantasy Eagles", layout="wide")


def _signature():
    paths = (DB_PATH, DB_PATH.with_name(DB_PATH.name + "-wal"), FORECAST_PATH,
             EVALUATION_PATH, INJURY_WATCH_PATH, RECOMMENDATION_PATH, STREAMING_PATH, MATCHUP_PATH,
             TRADES_PATH)
    mtimes = []
    for path in paths:
        try:
            mtimes.append(path.stat().st_mtime_ns)
        except FileNotFoundError:
            mtimes.append(0)
    return (str(DATA_DIR), *mtimes)


@st.cache_data(ttl=60, show_spinner=False)
def _load_data(signature):
    del signature
    if not DB_PATH.is_file():
        return None
    with closing(sqlite3.connect(DB_PATH.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        snapshot = db.execute("""
            SELECT id, observed_at, league_id, season, team_id, period,
                   settings_json, scoring_json
            FROM league_snapshots
            WHERE league_id=? AND team_id=? AND season=?
            ORDER BY observed_at DESC, id DESC LIMIT 1
            """, (LEAGUE_ID, TEAM_ID, SEASON)).fetchone()
        if snapshot is None:
            return {"snapshot": None}
        players = pd.read_sql_query("""
            SELECT player_id, player, status, slot, positions_json, injury_status
            FROM fantasy_players WHERE snapshot_id=? ORDER BY status, player
            """, db, params=(snapshot["id"],))
        fantasy_teams, fantasy_rosters = league_rosters(db, snapshot["id"])
        latest_injury = db.execute("""
            SELECT observed_at FROM injury_snapshots
            WHERE season=? ORDER BY observed_at DESC, id DESC LIMIT 1
            """, (SEASON,)).fetchone()
        schedule_fetched = db.execute("SELECT fetched_at FROM schedule_sync WHERE season=?",
                                      (SEASON,)).fetchone()
    errors = []
    now = datetime.now(ZoneInfo("America/New_York"))
    sources = tuple(stamp[0] if stamp else None for stamp in (latest_injury, schedule_fetched))
    forecasts, version = pd.DataFrame(), None
    if FORECAST_PATH.is_file():
        try:
            frame = pd.read_csv(FORECAST_PATH)
            if frame.duplicated(["player_id", "horizon"]).any():
                raise ValueError("duplicate player and horizon")
            version = forecast_version(frame)
            forecasts = frame
        except (OSError, ValueError, KeyError, TypeError):
            errors.append("Forecast rows are incomplete or belong to different runs.")
    forecast_stale = inputs_stale(version, snapshot["id"], now, sources)

    def json_report(path, *fields, historical=False):
        if not path.is_file():
            return {}, False
        try:
            report = json.loads(path.read_text())
            if not isinstance(report, dict) or set(fields) - report.keys():
                raise ValueError("Missing report fields")
            if historical:
                # Legacy evaluation files lacked an issuance stamp.
                if "forecast_at" in report and report_version(report) != version:
                    raise ValueError("Evaluation comes from a different forecast")
                return report, False
            issued = report_version(report)
            return report, forecast_stale or issued != version
        except (OSError, ValueError, KeyError, TypeError):
            errors.append(f"{path.stem.capitalize()} report is unreadable or incomplete.")
            return {}, False

    evaluation, _ = json_report(EVALUATION_PATH, "7", "14", historical=True)
    recommendations, recommendation_stale = json_report(RECOMMENDATION_PATH, "summary", "league")
    streaming, streaming_stale = json_report(STREAMING_PATH, "generated_at", "plans", "acquisitions")
    matchup, matchup_stale = json_report(MATCHUP_PATH, "generated_at", "current")
    trades, trades_stale = json_report(TRADES_PATH, "generated_at", "players", "window", "season_strategy")
    watch = pd.DataFrame()
    if INJURY_WATCH_PATH.is_file():
        try:
            frame = pd.read_csv(INJURY_WATCH_PATH)
            if "forecast_at" in frame and not frame.empty and forecast_version(frame) != version:
                raise ValueError("Injury watch comes from a different forecast")
            watch = frame
        except (OSError, ValueError, KeyError, TypeError):
            errors.append("The injury watch could not be matched to the forecast.")
    return {
        "snapshot": dict(snapshot),
        "players": combine_forecasts(players, forecasts if not forecast_stale else forecasts.iloc[:0]),
        "fantasy_teams": fantasy_teams,
        "fantasy_rosters": fantasy_rosters,
        "forecasts": forecasts,
        "injury_watch": watch,
        "evaluation": evaluation,
        "recommendations": recommendations,
        "recommendations_stale": recommendation_stale,
        "streaming": streaming,
        "streaming_stale": streaming_stale,
        "matchup": matchup,
        "matchup_stale": matchup_stale,
        "trades": trades,
        "trades_stale": trades_stale,
        "forecast_stale": forecast_stale,
        "forecast_at": version[0] if version else None,
        "latest_injury_at": sources[0],
        "schedule_fetched_at": sources[1],
        "report_errors": errors,
    }


@st.fragment(run_every=60)
def _daily_summary():
    try:
        with closing(sqlite3.connect(DB_PATH.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            learning = read_learning(db)
        status = json.loads(LEARNING_STATUS_PATH.read_text()) if LEARNING_STATUS_PATH.is_file() else {}
    except (OSError, sqlite3.Error, ValueError, KeyError) as exc:
        st.error(f"Could not load learning history: {exc}")
        return
    show_learning(learning, status)


def _refresh(*options):
    command = [sys.executable, "-m", "learning", "--data-dir", str(DATA_DIR), *options]
    with st.status("Updating fantasy analysis", expanded=True) as status:
        try:
            result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=3600)
        except (OSError, subprocess.TimeoutExpired) as exc:
            status.update(label="Refresh interrupted", state="error")
            st.error(str(exc))
            return
        if result.returncode not in (0, 2):
            status.update(label="Refresh failed", state="error")
            details = result.stderr or result.stdout
            st.code(details[-12000:])
            return
    _load_data.clear()
    st.rerun()


def _league_teams(data):
    teams, rosters = data["fantasy_teams"], data["fantasy_rosters"]
    if teams.empty:
        st.info("Refresh league rosters to load every fantasy team and its players.")
        return

    observed = pd.Timestamp(data["snapshot"]["observed_at"]).tz_convert(ZoneInfo("Europe/Berlin"))
    st.caption(f"Last synced {observed:%d %b %Y, %H:%M %Z} · ESPN scoring period {data['snapshot']['period']}")
    directory, detail = st.columns([1, 2])
    with directory:
        st.subheader(f"{len(teams)} fantasy teams")
        overview = teams.assign(is_mine=teams.team_id.eq(TEAM_ID))
        st.dataframe(
            overview[["team_name", "abbreviation", "roster_size", "is_mine"]].rename(columns={
                "team_name": "Team", "abbreviation": "Abbr.",
                "roster_size": "Players", "is_mine": "Your team",
            }), hide_index=True, width="stretch")
    with detail:
        st.subheader("Rosters")
        labels = teams.team_name.str.strip().copy()
        has_abbrev = teams.abbreviation.fillna("").ne("")
        labels.loc[has_abbrev] += " (" + teams.loc[has_abbrev, "abbreviation"] + ")"
        duplicates = labels.duplicated(keep=False) | labels.eq("All teams")
        labels.loc[duplicates] += " #" + teams.loc[duplicates, "team_id"].astype(str)
        choices = dict(zip(labels, teams.team_id))
        selected = st.selectbox("Fantasy team", ["All teams", *choices])
        if selected in choices:
            rosters = rosters.loc[rosters.team_id.eq(choices[selected])]
        if rosters.empty:
            st.caption("No rostered players in this view.")
        else:
            st.dataframe(
                rosters[["team_name", "player", "lineup_slot", "positions", "injury_status"]]
                .rename(columns={"team_name": "Team", "player": "Player", "lineup_slot": "Lineup slot",
                                 "positions": "Eligible positions", "injury_status": "ESPN injury status"}),
                hide_index=True, width="stretch")


def _action_labels(row):
    labels = []
    for action in row["actions"]:
        value = f"{action['action']} {action['player']}"
        if action.get("available_after"):
            release = datetime.fromisoformat(action["available_after"]).astimezone(ZoneInfo("Europe/Berlin"))
            value += f" · processes {release:%d %b %H:%M %Z}"
        if action.get("drop"):
            value += f" / drop {action['drop']}"
        labels.append(value)
    return " · ".join(labels) if labels else "Hold"


def _streaming(data):
    report = data["streaming"]
    if not report:
        st.info("Refresh to retrieve the live acquisition budget and plan the rest of the matchup.")
        return
    generated = datetime.fromisoformat(report["generated_at"])
    current_time = datetime.now(generated.tzinfo)
    deadlines = [datetime.fromisoformat(row["before"]) for row in report["plans"]["optimizer"]["days"]
                 if row["moves_open"] and row["actions"]]
    if (data["streaming_stale"] or generated.date() != current_time.date()
            or any(deadline <= current_time for deadline in deadlines)):
        st.warning("The scoring day, roster, forecast or deadline has changed. Refresh before using this plan.")
    local = generated.astimezone(ZoneInfo("Europe/Berlin"))
    budget = report["acquisitions"]
    st.caption(f"Matchup {report['matchup']} · Last calculated {local:%d %b %Y, %H:%M %Z}")
    m1, m2, m3 = st.columns(3)
    m1.metric("Matchup add limit", budget["matchup_limit"] if budget["matchup_limit"] is not None else "Unlimited")
    m2.metric("Adds used", budget["used"])
    m3.metric("Adds remaining", budget["remaining"] if budget["remaining"] is not None else "Unlimited")
    if budget["pending"]:
        st.caption(f"Planning budget reserves {budget['pending']} for pending ESPN acquisitions.")
    st.write(report["decision"])

    plans = report["plans"]
    available = {plan["label"]: plan for plan in plans.values() if plan}
    summary = pd.DataFrame([{
        "Strategy": plan["label"], "Adds": plan["acquisitions"],
        "Projected lineup points": plan["points"], "Gain vs hold": plan["incremental_points"],
        "First move": next((row["date"] for row in plan["days"] if row["actions"]), "Hold"),
        **({"Later season gain": plan["future_roster"]["season_gain"],
            "Later playoff gain": plan["future_roster"]["playoff_gain"]}
           if "future_roster" in plan else {}),
    } for plan in available.values()])
    if report.get("season_balanced_strategy"):
        balanced = plans[report["season_balanced_strategy"]]
        st.caption(f"Season-balanced option · {balanced['label']}. "
                   "The comparison uses each plan's terminal roster after this matchup.")
    st.dataframe(summary, hide_index=True, width="stretch")
    strategy = available[st.selectbox("Daily plan for", list(available), key="streaming_strategy")]
    st.caption("Scoring dates use NBA Eastern time. Action deadlines use your local time.")

    st.dataframe(pd.DataFrame([{
        "Scoring date": row["date"], "Moves": _action_labels(row),
        "Deadline": (datetime.fromisoformat(row["before"]).astimezone(ZoneInfo("Europe/Berlin"))
                     .strftime("%d %b %H:%M %Z") if row["moves_open"] else "Locked"),
        "Lineup points": row["points"], "Gain vs hold": row["incremental_points"],
    } for row in strategy["days"]]), hide_index=True, width="stretch")
    for risk in strategy["risks"]:
        st.warning(risk)
    with st.expander("Lineup assignments and protected players"):
        lineup = pd.DataFrame([{"Date": row["date"], "Slot": item["slot"], "Player": item["player"],
                                "Expected points": item["points"], "Play estimate": item["play_probability"]}
                               for row in strategy["days"] for item in row["lineup"]])
        if not lineup.empty:
            st.dataframe(lineup, hide_index=True, width="stretch",
                         column_config={"Play estimate": st.column_config.NumberColumn(format="percent")})
        st.write("Protected · " + ", ".join(report["protected_players"]))
        if report["streamable_roster_players"]:
            st.write("Eligible to stream · " + ", ".join(report["streamable_roster_players"]))
        st.caption(" ".join(report["risks"]))


def _opponent_details(report):
    with st.expander(f"{report['opponent']} roster and recent results"):
        st.dataframe(pd.DataFrame(report["opponent_roster"]).rename(columns={
            "player": "Player", "injury_status": "ESPN injury status", "injured_reserve": "IR",
            "projected_games": "Games with a projection", "usable_starts": "Projected starts",
            "points": "Expected starter points",
        }), hide_index=True, width="stretch")
        if report["opponent_results"]:
            st.dataframe(pd.DataFrame(report["opponent_results"]).rename(columns={
                "matchup": "Matchup", "points": "Their score",
                "opponent_points": "Points against", "result": "Result",
            }), hide_index=True, width="stretch")


def _matchup(data):
    report = data["matchup"]
    if not report:
        st.info("Refresh to retrieve the ESPN score and compare simulated matchup strategies.")
        return
    refreshed = datetime.fromisoformat(report["generated_at"])
    now = datetime.now(refreshed.tzinfo)
    current = report["current"]
    plans = current["plans"]
    best = plans[current["strategy"]]
    expired = any(row["actions"] and datetime.fromisoformat(row["before"]) <= now for row in best["days"])
    if data["matchup_stale"] or refreshed.date() != now.date() or expired:
        st.warning("Refresh before using these odds. The scoring day, inputs or move deadlines may have changed.")
    odds = best["matchup"]
    st.subheader(f"Matchup {current['matchup']} · {current['opponent']}")
    synced = refreshed.astimezone(ZoneInfo("Europe/Berlin"))
    st.caption(f"Through {current['end_date']} (NBA scoring date) · Updated {synced:%d %b %Y, %H:%M %Z}")
    a, b, c = st.columns(3)
    a.metric("ESPN score", f"{current['own_banked']:g}–{current['opponent_banked']:g}")
    b.metric("Projected win chance", f"{odds['win']:.1%}", f"{odds['win_gain_pp']:+.1f} pp vs hold")
    c.metric("Projected final", f"{odds['own_mean']:.0f}–{odds['opponent_mean']:.0f}")
    if current["partial_games"]:
        st.caption(f"NBA games in progress: {current['partial_games']}. The model estimates remaining points "
                   f"for {current['partial_starters']} locked starters using the live game clock.")
    st.write(f"Preferred strategy · **{best['label']}**")
    st.caption(f"Win optimizer {current['solver_status']} · {current['reporting_draws']:,} reporting scenarios")
    st.caption(f"Win chance with a top-quartile opponent result {odds['win_if_opponent_high']:.1%} · "
               f"With a bottom-quartile result {odds['win_if_opponent_low']:.1%} · "
               f"If they score 15 extra points {odds['win_if_opponent_adds_15_points']:.1%}")
    with st.expander("Score ranges and scoring outcomes"):
        for label, key in (("Your final score", "own_range"), ("Opponent final score", "opponent_range"),
                           ("Final margin", "margin_range")):
            low, median, high = odds[key]
            st.write(f"{label} · 10th / 50th / 90th {low:g} / {median:g} / {high:g}")
        st.write(f"Loss {odds['loss']:.1%} · Tie {odds['tie']:.1%}")
    st.dataframe(pd.DataFrame([{
        "Strategy": plan["label"], "Adds": plan["acquisitions"],
        "Win chance": plan["matchup"]["win"],
        "Win gain vs hold (pp)": round(plan["matchup"]["win_gain_pp"], 1),
        "Expected final points": round(plan["matchup"]["own_mean"], 1),
    } for plan in plans.values()]), hide_index=True, width="stretch",
        column_config={"Win chance": st.column_config.NumberColumn(format="percent")})
    options = {plan["label"]: key for key, plan in plans.items()}
    chosen = st.selectbox("Daily matchup plan", list(options),
                          index=list(options).index(best["label"]), key="matchup_plan")
    plan = plans[options[chosen]]
    st.dataframe(pd.DataFrame([{
        "NBA scoring date": row["date"], "Moves": _action_labels(row),
        "Deadline (Berlin)": (datetime.fromisoformat(row["before"]).astimezone(ZoneInfo("Europe/Berlin"))
                             .strftime("%d %b %H:%M %Z") if row["moves_open"] else "Locked"),
        "Your projected starter points": row["points"],
        "Opponent projected starter points": rival["points"],
        "Opponent unused slots": rival["open_scoring_slots"],
        "Opponent starts below 75% play estimate": rival["at_risk_starts"],
        "Opponent NBA games": ", ".join(rival["scheduled_games"]),
    } for row, rival in zip(plan["days"], current["schedule"])]), hide_index=True, width="stretch")
    for item in current["opportunities"][:2]:
        st.write(f"{item['date']} · Opponent has {item['open_scoring_slots']} unused slots and "
                 f"your preferred plan projects {item['projected_owner_edge']:+.1f} points on the day.")
    for item in current["difficult_days"][:2]:
        st.write(f"{item['date']} · Opponent projects {abs(item['projected_owner_edge']):.1f} more starter points.")
    for risk in plan["risks"]:
        st.caption(risk)
    _opponent_details(current)
    st.caption("Opponent projections assume legal lineup choices from the current roster. "
               "Refresh after roster, schedule, scoring or injury changes.")

    upcoming = report.get("upcoming")
    if upcoming:
        st.subheader(f"Next · {upcoming['opponent']}")
        st.caption(f"Matchup {upcoming['matchup']} · {upcoming['start_date']} to {upcoming['end_date']}")
        if upcoming.get("forecast"):
            preview = upcoming["forecast"]
            st.write(f"With today's rosters · **{preview['win']:.1%}** win chance · "
                     f"projected final **{preview['own_mean']:.0f}–{preview['opponent_mean']:.0f}**")
        else:
            st.caption("The daily forecast covers only part of this matchup.")
        if upcoming["schedule"]:
            st.dataframe(pd.DataFrame([{
                "NBA scoring date": row["date"], "Opponent projected starts": row["usable_starts"],
                "Opponent projected points": row["points"], "Opponent unused slots": row["open_scoring_slots"],
                "Opponent NBA games": ", ".join(row["scheduled_games"]),
            } for row in upcoming["schedule"]]), hide_index=True, width="stretch")
        _opponent_details(upcoming)
    elif report.get("upcoming_issue"):
        st.caption(report["upcoming_issue"])
    else:
        st.caption("ESPN has no upcoming opponent published for this team.")
    with st.expander("Historical evaluation"):
        evaluation = report["evaluation"]
        if evaluation.get("test_played_games"):
            st.write(f"The 80% appearance-score interval covered "
                     f"{evaluation['coverage80_scaled']:.1%} of "
                     f"{evaluation['test_played_games']:,} held-out NBA appearances.")
        replay = evaluation.get("scoreboard_benchmark", {})
        if replay.get("matches"):
            st.write(f"Separate score-only benchmark on {replay['matches']} completed ESPN matchups "
                     f"had a Brier score of {replay['brier']:.3f}.")
            if replay.get("leader_brier") is not None:
                st.caption(f"Same-match baselines · four-day leader {replay['leader_brier']:.3f} "
                           f"· 50/50 forecast {replay['even_brier']:.3f}.")
        st.caption("Historical opponent rosters and injuries are insufficient to calibrate the full win model.")


def _number(value, digits=1):
    return "-" if pd.isna(value) else f"{value:,.{digits}f}"


def _player_table(frame, horizons=True):
    columns = ["player", "positions", "status", "injury_status"]
    rename = {
        "player": "Player", "positions": "Eligible positions", "status": "Availability",
        "injury_status": "Injury",
    }
    if horizons:
        for column, label in (
            ("points_7d", "7-day points"), ("games_7d", "7-day games"),
            ("points_14d", "14-day points"), ("games_14d", "14-day games"),
            ("low_14d", "80% low"), ("high_14d", "80% high"),
        ):
            if column in frame:
                columns.append(column)
                rename[column] = label
    shown = frame[[column for column in columns if column in frame]].rename(columns=rename)
    st.dataframe(shown, hide_index=True, width="stretch")


st.title("NBA Fantasy Eagles")
st.caption("Version 2.0 · Local analytics for the 2026/27 season")

with st.sidebar:
    if st.button("Refresh all analysis", type="primary", width="stretch"):
        _refresh()
    if st.button("Forecast from local data", width="stretch"):
        _refresh("--skip-sync")
    st.divider()

if not DB_PATH.is_file():
    st.info("No local database yet. Configure `.env` with your ESPN cookies, then sync data.")
    st.code("python -m learning\nstreamlit run app.py --server.address 127.0.0.1")
    st.stop()

try:
    data = _load_data(_signature())
except (OSError, sqlite3.Error, ValueError, KeyError) as exc:
    st.error(f"Could not load dashboard data: {exc}")
    st.stop()

if not data or data.get("snapshot") is None:
    st.warning("No matching league snapshot. Use the sidebar to sync the configured league.")
    st.stop()

snapshot = data["snapshot"]
players = data["players"]
recommendation_stale = data["recommendations_stale"]

with st.sidebar:
    local = ZoneInfo("Europe/Berlin")
    roster_at = datetime.fromisoformat(snapshot["observed_at"]).astimezone(local)
    st.caption(f"ESPN roster · {roster_at:%d %b %H:%M %Z}")
    issued = data["forecast_at"]
    if issued:
        st.caption(f"Forecast issued · {issued.astimezone(local):%d %b %H:%M %Z}")
        if data["forecast_stale"]:
            st.warning("Forecast inputs have changed or aged. Refresh to see current projections.")
    else:
        st.caption("Forecasts pending")
    if data["report_errors"]:
        with st.expander("Report issues"):
            for message in data["report_errors"]:
                st.write(message)

tabs = dict(zip(VIEWS, st.tabs(VIEWS, key="dashboard_tab", on_change="rerun")))
view = st.session_state["dashboard_tab"]
with tabs[view]:
    if view == "Daily summary":
        _daily_summary()

    if view == "Fantasy Analyst":
        show_analyst(data, DB_PATH, FORECAST_DIR)

    if view == "Roster overview":
        st.subheader("Current roster")
        roster = players.loc[players["status"] == "ROSTER"]
        roster_7 = roster["points_7d"].sum(min_count=1) if "points_7d" in roster else None
        roster_14 = roster["points_14d"].sum(min_count=1) if "points_14d" in roster else None
        left, middle, right = st.columns(3)
        left.metric("Rostered players", len(roster))
        middle.metric("Projected roster points · 7 days", _number(roster_7, 0))
        right.metric("Projected roster points · 14 days", _number(roster_14, 0))
        if "points_14d" in roster:
            st.caption(f"Individual totals cover {roster['points_14d'].count()} of {len(roster)} players. "
                       "See Streaming for projections that apply lineup limits.")
        if roster.empty:
            st.info("The latest snapshot contains no roster players.")
        else:
            rank_column = "points_14d" if "points_14d" in roster else "player"
            if rank_column == "points_14d":
                chart_data = roster.sort_values(rank_column, ascending=True, na_position="first")
                figure = px.bar(chart_data, x="points_14d", y="player", orientation="h",
                                color="injury_status", title="Roster forecast - next 14 days",
                                labels={"points_14d": "Fantasy points", "player": "Player",
                                        "injury_status": "Injury status"})
                st.plotly_chart(figure, width="stretch")
            _player_table(roster.sort_values(rank_column, ascending=False, na_position="last"))
        st.subheader("Lowest projected roster slots")
        rec = data["recommendations"].get("summary", {})
        weaknesses = rec.get("weaknesses", [])
        if weaknesses:
            st.dataframe(pd.DataFrame(weaknesses), hide_index=True, width="stretch")
        else:
            st.info("No current recommendation report. Update forecasts to generate one.")

    if view == "League teams":
        _league_teams(data)

    if view == "Add / Drop":
        st.subheader("Ranked replacement options")
        report = data["recommendations"]
        if recommendation_stale:
            st.warning("Recommendation report is stale. Rebuild it before acting.")
        if report.get("league_constraints", {}).get("acquisition_blocked_by_ir"):
            st.warning("ESPN requires an eligible player in each occupied IR slot before adding.")
        summary = report.get("summary", {})
        primary = summary.get("recommendations", [])
        if primary:
            best = primary[0]
            message = (f"Add **{best['player']}** ({best['availability']}) for **{best['replaces']}** "
                       f"· {best['expected_gain_7d']:+.1f} pts/7d · {best['expected_gain_14d']:+.1f} pts/14d.")
            if recommendation_stale:
                st.info(f"Last published option · {message}")
            else:
                st.success(message)
            st.write(best["reason"])
            if "season_gain" in best:
                st.caption(f"Projected season lineup impact {best['season_gain']:+.1f} pts "
                           f"· playoffs {best['playoff_gain']:+.1f} pts.")
            if best.get("opportunity"):
                st.caption(best["opportunity"].capitalize())
            st.caption(f"14-day trend: {best.get('forecast_trend', 'not available')} | "
                       f"emerging signal: {'yes' if best.get('emerging_candidate') else 'no'} | "
                       f"14-day estimate: {best.get('candidate_14d_points_per_game', '-')} "
                       f"points per game")
            for risk in best.get("risks", []):
                st.warning(risk)
        elif report:
            st.info("No Add/Drop pair currently clears the benefit and eligibility checks.")
        else:
            st.info("Refresh all analysis to generate add/drop recommendations.")
        ranked = summary.get("ranked_adds", [])
        if ranked:
            st.markdown("**Ranked alternatives** - choose at most one; these are not simultaneous moves.")
            st.dataframe(pd.DataFrame([{
                "Rank": item["rank"], "Add": item["player"], "Availability": item["availability"],
                "Drop": item["replaces"], "Type": item["type"],
                "Gain - 7d": item["expected_gain_7d"], "Gain - 14d": item["expected_gain_14d"],
                **({"Season gain": item["season_gain"], "Playoff gain": item["playoff_gain"]}
                   if "season_gain" in item else {}),
                "Games - 7d (add/drop)": f"{item['candidate_games_7d']}/{item['drop_games_7d']}",
                "Games - 14d (add/drop)": f"{item['candidate_games_14d']}/{item['drop_games_14d']}",
                "Eligible fit": ", ".join(item["replacement_positions"]),
                "Trend": item.get("forecast_trend"),
                "Opportunity": item.get("opportunity"),
                "Risks": "; ".join(item["risks"]),
            } for item in ranked]), hide_index=True, width="stretch")
        st.subheader("League transaction and lineup rules")
        constraints = report.get("league_constraints", {})
        if constraints:
            st.json(constraints, expanded=False)
        col1, col2 = st.columns(2)
        with col1:
            st.subheader("Holds")
            holds = summary.get("holds", [])
            if holds:
                frame = pd.DataFrame(holds).sort_values(
                    "projected_points_14d", ascending=True, na_position="first")
                st.dataframe(frame, hide_index=True, width="stretch")
            else:
                st.caption("No hold decisions to show.")
        with col2:
            st.subheader("Watchlist")
            watchlist = summary.get("watchlist", [])
            if watchlist:
                st.dataframe(pd.DataFrame(watchlist), hide_index=True, width="stretch")
            else:
                st.caption("No watchlist players in the latest report.")
        st.caption(report.get("valuation_method", ""))
        season_context = report.get("season_strategy")
        if season_context:
            with st.expander("Season roster context"):
                if season_context["holds"]:
                    st.write("Priority holds · " + ", ".join(row["player"] for row in season_context["holds"]))
                if season_context["acquisition_targets"]:
                    st.dataframe(pd.DataFrame([{
                        "Acquire": row["player"], "Release": row["replaces"],
                        "14-day gain": row["gain"]["short"], "Season gain": row["gain"]["season"],
                        "Playoff gain": row["gain"]["playoffs"],
                    } for row in season_context["acquisition_targets"][:5]]), hide_index=True, width="stretch")
        backtest_limit = report.get("historical_backtest", {}).get("limitation")
        if backtest_limit:
            st.caption(backtest_limit)

    if view == "Streaming":
        _streaming(data)

    if view == "Matchup":
        _matchup(data)

    if view == "Trades":
        show_trades(data["trades"], data["trades_stale"])

    if view == "Season strategy":
        show_season(data["trades"], data["trades_stale"])

    if view == "Emerging players":
        st.subheader("Emerging available players")
        available = players.loc[players["status"].isin(("FREEAGENT", "WAIVERS"))]
        st.caption("Watch for temporary vacancies and players keeping a larger role with teammates available.")
        horizon = st.radio("Rank within forecast horizon", (7, 14), horizontal=True, index=1)
        candidates = (
            available.loc[available["emerging_candidate"]].copy()
            if "emerging_candidate" in available else available.iloc[0:0].copy())
        if "opportunity" in candidates and not candidates.empty:
            labels = sorted(candidates["opportunity"].dropna().unique())
            selection = st.selectbox("Opportunity", ["All", *labels])
            if selection != "All":
                candidates = candidates[candidates.opportunity.eq(selection)]
        if candidates.empty:
            st.info("No available players match the current opportunity and availability filters.")
        else:
            score_column = f"points_{horizon}d"
            candidates = candidates.sort_values(score_column, ascending=False, na_position="last")
            display = candidates[["player", "status", "positions", "injury_status",
                                  score_column, f"games_{horizon}d"]].rename(columns={
                "player": "Player", "status": "Availability", "positions": "Positions",
                "injury_status": "Injury", score_column: f"Projected points - {horizon}d",
                f"games_{horizon}d": "Scheduled games",
            })
            low_col, high_col = f"low_{horizon}d", f"high_{horizon}d"
            display["80% forecast range"] = [
                f"{_number(lo)} - {_number(hi)}"
                for lo, hi in zip(candidates[low_col], candidates[high_col])]
            for field, name in (
                ("opportunity", "Opportunity"), ("opportunity_drivers", "Teammates"),
                ("teammate_minutes_delta", "Next-game minute change from teammates"),
                ("teammate_involvement_delta", "Next-game involvement change from teammates"),
                (f"opportunity_adjustment_{horizon}d", "Fantasy points adjustment"),
            ):
                if field in candidates:
                    display[name] = candidates[field]
            st.dataframe(display, hide_index=True, width="stretch")
            emerging_figure = px.bar(
                candidates.head(15).sort_values(score_column, ascending=True),
                x=score_column, y="player", orientation="h",
                title=f"Top emerging candidates - next {horizon} days",
                labels={score_column: "Fantasy points", "player": "Player"})
            st.plotly_chart(emerging_figure, width="stretch")
        with st.expander("Current injury reports, absences and returns"):
            watch = data["injury_watch"]
            if watch.empty:
                st.caption("No recent report or observed absence or return appears in the current forecast.")
            else:
                st.caption("Report status is shown as published. Forecast evidence reflects the latest usable observation.")
                visible = watch.rename(columns={
                    "player": "Player", "status": "Report status", "source": "Source",
                    "observed_at": "Observed at", "availability_evidence": "Forecast evidence",
                    "consecutive_misses": "Games missed", "returning": "Returning",
                    "next_game_play_probability": "Next-game play estimate", "detail": "Report details",
                }).drop(columns=["player_id", "team_id"])
                st.dataframe(visible, hide_index=True, width="stretch",
                             column_config={"Next-game play estimate": st.column_config.NumberColumn(format="percent")})

    if view == "Player analysis":
        st.subheader("Individual player analysis")
        if players.empty:
            st.info("No players in the current league snapshot.")
        else:
            player_map = dict(zip(players["player_id"], players["player"] + " | " + players["status"]))
            forecastable = (
                players.loc[players["points_14d"].notna()]
                if "points_14d" in players else players.iloc[0:0])
            preferred = forecastable.loc[forecastable["status"] == "ROSTER"]
            if preferred.empty:
                preferred = forecastable
            initial_player_id = (preferred.sort_values("points_14d", ascending=False).iloc[0]["player_id"]
                                 if not preferred.empty else players.iloc[0]["player_id"])
            player_ids = players["player_id"].tolist()
            selected_id = st.selectbox("Player", players["player_id"].tolist(),
                                       index=player_ids.index(initial_player_id),
                                       format_func=lambda value: player_map[value])
            selected = players.loc[players["player_id"] == selected_id].iloc[0]
            if pd.isna(selected.get("points_14d")):
                st.info("No current projection: the model needs a recent current-season appearance.")
            forecast_left, forecast_right = st.columns(2)
            for column, horizon in ((forecast_left, 7), (forecast_right, 14)):
                with column:
                    st.markdown(f"**{horizon}-day projection**")
                    points = selected.get(f"points_{horizon}d")
                    games = selected.get(f"games_{horizon}d")
                    low, high = selected.get(f"low_{horizon}d"), selected.get(f"high_{horizon}d")
                    st.metric("Expected fantasy points", _number(points),
                              f"{_number(low)} - {_number(high)} 80% interval")
                    st.caption(f"Scheduled team games: {_number(games, 0)}")
                    if pd.notna(selected.get(f"expected_games_{horizon}d")):
                        st.caption(f"Expected appearances: {_number(selected[f'expected_games_{horizon}d'])}")
                    method = selected.get(f"interval_method_{horizon}d")
                    group = selected.get(f"uncertainty_group_{horizon}d")
                    if pd.notna(method):
                        group_label = str(group) if pd.notna(group) else "pooled"
                        st.caption(f"Uncertainty: {method} | {group_label}")
            role_shift = selected.get("role_shift_14d")
            production_shift = selected.get("production_shift_14d")
            if pd.notna(role_shift) or pd.notna(production_shift):
                st.caption(
                    f"Recent structural signals (14-day profile): role "
                    f"{role_shift if pd.notna(role_shift) else 'not available'}; production "
                    f"{production_shift if pd.notna(production_shift) else 'not available'}. "
                    "Signals compare the latest five "
                    "team opportunities with the preceding ten.")
            st.write(f"Eligibility: **{selected['positions']}** | "
                     f"Roster state: **{selected['status']}** | "
                     f"Injury status: **{selected.get('injury_status') or 'not reported'}**")
            probability = selected.get("next_game_play_probability")
            if pd.notna(probability):
                st.write(f"Estimated next-game play probability **{probability:.0%}** "
                         f"({selected['availability_evidence']})")
                st.caption(f"Next-game minutes if playing {_number(selected.get('next_game_minutes_if_playing'))} | "
                           f"consecutive team games missed {_number(selected.get('consecutive_misses'), 0)}")
                if str(selected.get("returning")).lower() == "true":
                    st.caption("Early return from an extended absence.")
            detail = selected.get("injury_detail")
            if pd.notna(detail):
                st.caption(f"{detail} ({selected.get('injury_observed_at')})")
            opportunity = selected.get("opportunity")
            if pd.notna(opportunity) and opportunity != "no opportunity signal":
                drivers = selected.get("opportunity_drivers")
                st.write(opportunity.capitalize() + (f" · {drivers}" if pd.notna(drivers) else ""))
            scoring = json.loads(snapshot["scoring_json"])
            try:
                history = player_history(DB_PATH, selected_id, scoring)
            except (sqlite3.Error, ValueError, KeyError) as exc:
                st.error(f"Could not calculate historical fantasy points: {exc}")
                history = pd.DataFrame()
            if history.empty:
                st.info("No identified completed game history is available for this player.")
            else:
                figure = go.Figure()
                figure.add_trace(go.Scatter(x=history["game_date"], y=history["fantasy_points"],
                                            mode="lines+markers", name="Game points"))
                figure.add_trace(go.Scatter(x=history["game_date"], y=history["rolling5"],
                                            mode="lines", name="5-game average"))
                figure.update_layout(title=f"{selected['player']} - historical fantasy points",
                                     xaxis_title="Game date", yaxis_title="League fantasy points",
                                     hovermode="x unified")
                st.plotly_chart(figure, width="stretch")
                st.dataframe(history[["game_date", "season", "fantasy_points", "minutes",
                                     "pts", "reb", "ast", "stl", "blk", "turnovers"]]
                             .sort_values("game_date", ascending=False).head(20),
                             hide_index=True, width="stretch")
            if pd.notna(selected.get("if_next_game_missed_14d")):
                st.caption(f"14-day scenario if the next scheduled game is missed: "
                           f"{_number(selected['if_next_game_missed_14d'])} points.")

    if view == "Backtest & trends":
        st.subheader("Held-out model evaluation")
        evaluation = data["evaluation"]
        if not evaluation:
            st.info("No evaluation report found. Update forecasts to build the historical backtest.")
        else:
            metric_cols = st.columns(2)
            for column, horizon in zip(metric_cols, ("7", "14")):
                details = evaluation.get(horizon, {})
                selected_model = details.get("selected")
                model_rows = details.get("models", [])
                selected_metrics = next((row for row in model_rows
                                         if row["model"] == selected_model), {})
                with column:
                    st.metric(f"{horizon}-day selected model", selected_model or "-")
                    st.metric("Held-out MAE", _number(selected_metrics.get("mae")))
                    st.caption(
                        f"{details.get('test_rows', 0):,} player-windows | "
                        f"{details.get('test_origins', 0)} held-out origins | "
                        f"80% interval coverage {_number(details.get('coverage', float('nan')) * 100)}%")
                    interval = details.get("volatility_interval_experiment", {})
                    if interval:
                        st.caption(
                            f"Volatility-band experiment: "
                            f"{_number(interval.get('test_coverage', float('nan')) * 100)}% "
                            f"coverage; {_number(interval.get('test_mean_half_width'))} point "
                            f"mean half-width; {'applied' if interval.get('applied') else 'not applied'}")
                    replay = details.get("opportunity_replay", {})
                    if replay.get("rows"):
                        st.caption(f"Rotation replay MAE {_number(replay['context_fp_mae'])} "
                                   f"vs {_number(replay['baseline_fp_mae'])} baseline "
                                   f"across {replay['rows']:,} player-windows.")
            injury_replay = evaluation.get("opportunity", {}).get("injury_report_replay")
            if injury_replay is not None:
                count = injury_replay["reported_player_games"]
                if count:
                    st.caption(f"Injury report replay used {count:,} player-games. "
                               f"Brier score {_number(injury_replay['availability_brier'], 3)} "
                               f"vs {_number(injury_replay['recent_participation_brier'], 3)} recent-participation baseline.")
                else:
                    st.caption("No completed player-games had an eligible pregame injury report in the archive.")
            horizon_evaluations = {horizon: evaluation.get(horizon, {}) for horizon in ("7", "14")}
            model_frame = pd.DataFrame([
                {"Horizon": f"{horizon} days", "Model": row["model"], "MAE": row["mae"],
                 "RMSE": row["rmse"], "Conditional MAE": row["conditional_mae"]}
                for horizon, details in horizon_evaluations.items() for row in details.get("models", [])
            ])
            if not model_frame.empty:
                st.plotly_chart(px.bar(model_frame, x="Model", y="MAE", color="Horizon",
                                       barmode="group", title="Held-out forecast MAE"),
                                width="stretch")
                st.dataframe(model_frame, hide_index=True, width="stretch")
            trend_rows = []
            for horizon, details in horizon_evaluations.items():
                for label, stats in details.get("trend_check", {}).items():
                    trend_rows.append({"Horizon": f"{horizon} days", "Trend": label,
                                       "Future gain rate": stats["future_gain_rate"],
                                       "Sample rows": stats["rows"]})
            trend_frame = pd.DataFrame(trend_rows)
            if not trend_frame.empty:
                st.plotly_chart(px.bar(trend_frame, x="Trend", y="Future gain rate",
                                       color="Horizon", barmode="group",
                                       title="Historical trend persistence"),
                                width="stretch")
                st.dataframe(trend_frame, hide_index=True, width="stretch")
            change_rows = []
            for horizon, details in horizon_evaluations.items():
                for signal, groups in details.get("change_check", {}).items():
                    for label, stats in groups.items():
                        change_rows.append({
                            "Horizon": f"{horizon} days", "Signal": signal,
                            "Change": label, "Sample rows": stats["rows"],
                            "Median future change": stats["median_future_change"],
                            "Directional persistence": stats["directional_persistence_rate"],
                        })
            if change_rows:
                st.subheader("Role and production change persistence")
                st.caption("Future per-team-game fantasy points versus the pre-origin 15-opportunity "
                           "average; change signals use only pre-origin data.")
                st.dataframe(pd.DataFrame(change_rows), hide_index=True, width="stretch")
            st.caption("Chronological holdout; totals use historical schedule pace where archived "
                       "pregame schedules are unavailable. This is forecast evaluation, not a "
                       "transaction-level add/drop backtest.")
