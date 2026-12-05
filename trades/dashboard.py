"""Interactive league valuations and two-sided trade evaluation."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import plotly.express as px
import streamlit as st

from dashboard import POSITIONS
from .analyzer import Analyzer, TradeError

LOCAL_TIME = ZoneInfo("Europe/Berlin")


def _labels(ids, players):
    names = [players[pid]["name"] for pid in ids]
    return {f"{name} #{pid}" if names.count(name) > 1 else name: pid for pid, name in zip(ids, names)}


def _side(result, players):
    st.markdown(f"**{result['team_name']}**")
    sent, received = result["asset_value_sent"], result["asset_value_received"]
    if sent is not None and received is not None:
        st.caption(f"Trade value index · {sent:.0f} sent / {received:.0f} received")
    horizons = [("short", "14 days"), ("long", "56 days")]
    if "season" in result["gain"]:
        horizons.append(("season", "Fantasy season remaining"))
    if result["after"].get("rounds"):
        horizons.append(("playoffs", "Fantasy playoffs"))
    st.dataframe(pd.DataFrame([{
        "Horizon": horizon, "Before": result["before"][period], "After": result["after"][period],
        "Gain": result["gain"][period], "Gain with pickups": result["gain_with_pickups"][period],
        "Stress gain": result["stress_gain"][period], "Upside gain": result["upside_gain"][period],
    } for period, horizon in horizons]), hide_index=True, width="stretch")
    st.caption(f"Projected starts over 56 days {result['before']['long_starts']} → "
               f"{result['after']['long_starts']}")
    before, after = result["before"]["open_slots"], result["after"]["open_slots"]
    changes = {slot: before.get(slot, 0) - after.get(slot, 0) for slot in before.keys() | after.keys()}
    filled = sorted((slot for slot in changes if changes[slot] > 0),
                    key=lambda slot: (-changes[slot], slot))
    lost = sorted((slot for slot in changes if changes[slot] < 0),
                  key=lambda slot: (changes[slot], slot))
    if filled:
        st.write("Slots filled more often · " + ", ".join(f"{slot} ({changes[slot]:+d} days)" for slot in filled))
    if lost:
        st.write("Slots filled less often · " + ", ".join(f"{slot} ({changes[slot]:+d} days)" for slot in lost))
    if result["cuts"]:
        st.write("Required cuts · " + ", ".join(players[pid]["name"] for pid in result["cuts"]))
    if result["pickups"]:
        st.write("Conditional replacement pickups · " +
                 ", ".join(players[pid]["name"] for pid in result["pickups"]))
    if result["after"]["modeled_ir_activations"]:
        st.caption("Later IR activations in trade projection · " + ", ".join(
            players[move["player_id"]]["name"] for move in result["after"]["modeled_ir_activations"]))
    for risk in result["risks"]:
        st.caption(risk)


def _valuation_table(analyzer, own_id):
    groups = {"All rostered players": None, "Free agents": "FREEAGENT", "Waivers": "WAIVERS"}
    groups.update({f"{team['name']} · team {tid}": tid for tid, team in analyzer.teams.items()})
    default = next(label for label, tid in groups.items() if tid == own_id)
    left, right = st.columns(2)
    with left:
        group = groups[st.selectbox("Valuation pool", list(groups), index=list(groups).index(default))]
    with right:
        signal = st.selectbox("Valuation signal", ["All", "Buy-low candidate", "Sell-high candidate",
                                                    "Below long-run projection", "Above long-run projection",
                                                    "Injury-dependent value", "Insufficient history"])
    rows = []
    for p in analyzer.players.values():
        if isinstance(group, int) and p["owner"] != group:
            continue
        if isinstance(group, str) and p["status"] != group:
            continue
        if group is None and p["owner"] is None:
            continue
        if signal != "All" and p["signal"] != signal:
            continue
        team = analyzer.teams.get(p["owner"], {})
        rows.append({
            "Player": p["name"], "Owner": team.get("name", p["status"]),
            "Eligible positions": ", ".join(POSITIONS[s] for s in p["slots"] if s in POSITIONS),
            "14d points": p["short_points"], "56d points": p["long_points"],
            "NBA season remaining": p.get("season_points"),
            "Fantasy season remaining": p.get("fantasy_points"),
            "Playoff points": p.get("playoff_points"), "Playoff schedule": p.get("playoff_schedule_grade"),
            "14d above replacement": p["short_above_replacement"],
            "56d above replacement": p["long_above_replacement"],
            "Trade value index": p["trade_value"],
            "Recent points / NBA team game": p["recent_rate"], "Steady points / NBA team game": p["sustainable_rate"],
            "Signal": p["signal"], "ESPN injury": p["injury_status"], "Coverage": p["forecast_quality"],
            "ESPN owned (%)": p["espn_percent_owned"],
        })
    if rows:
        frame = pd.DataFrame(rows).sort_values("56d above replacement", ascending=False)
        st.dataframe(frame,
                     hide_index=True, width="stretch",
                     column_config={
                         "Recent points / NBA team game": st.column_config.NumberColumn(format="%.1f"),
                         "Steady points / NBA team game": st.column_config.NumberColumn(format="%.1f"),
                     })
        recent, steady = "Recent points / NBA team game", "Steady points / NBA team game"
        form = frame.dropna(subset=[recent, steady])
        if not form.empty:
            with st.expander("Recent scoring and sustainable value"):
                low = float(form[[recent, steady]].min().min())
                high = float(form[[recent, steady]].max().max())
                plot = px.scatter(form, x=recent, y=steady, color="Signal", hover_name="Player",
                                  hover_data=["Owner", "ESPN injury"], height=360)
                plot.add_shape(type="line", x0=low, x1=high, y0=low, y1=high,
                               line={"color": "#64748b", "dash": "dot"})
                plot.update_layout(margin={"t": 12, "b": 12})
                st.plotly_chart(plot, width="stretch")
    else:
        st.info("No players match the selected valuation filters.")
    st.caption("Buy-low and sell-high compare recent scoring with projected sustainable production. "
               "Ownership is ESPN-wide. Free-agent replacement levels use this league’s player pool.")


def show_trades(report, stale):
    if not report:
        st.info("Refresh to value players and compare trades with teams in your league.")
        return
    generated = datetime.fromisoformat(report["generated_at"])
    now = datetime.now(generated.tzinfo)
    deadline = report["rules"]["deadline"]
    if stale or generated.date() != now.date():
        st.warning("These valuations use an older roster or forecast. Refresh before relying on them.")
    deadline_passed = bool(deadline and datetime.fromisoformat(deadline) <= now)
    if deadline_passed:
        st.warning("The ESPN trade deadline has passed.")
        report = {**report, "rules": {**report["rules"], "deadline_passed": True}, "suggestions": []}
    local = generated.astimezone(LOCAL_TIME)
    st.caption(f"Updated {local:%d %b %Y, %H:%M %Z} · 14- and 56-day windows · "
               f"ESPN review period {report['rules']['review_hours']} hours")
    if deadline:
        st.caption(f"Trade deadline {datetime.fromisoformat(deadline).astimezone(LOCAL_TIME):%d %b %Y, %H:%M %Z}")
    analyzer = Analyzer(report)
    players, teams = analyzer.players, analyzer.teams
    own = report["own_team_id"]
    if stale or generated.date() != now.date():
        st.subheader("Last published player valuations")
        _valuation_table(analyzer, own)
        return
    partners = {f"{t['name']} · team {tid}": tid for tid, t in teams.items() if tid != own}
    if not partners:
        st.info("No other ESPN teams are available to evaluate.")
        return

    st.subheader("Suggested packages")
    own_labels = _labels(teams[own]["roster"], players)
    proposals = {}
    suggestions = []
    for n, result in enumerate(report["suggestions"], 1):
        ours, theirs = result["own"], result["other"]
        send = ", ".join(players[p]["name"] for p in ours["sends"])
        get = ", ".join(players[p]["name"] for p in ours["receives"])
        label = f"{n}. {theirs['team_name']} · {send} for {get}"
        proposals[label] = result
        suggestions.append({
            "Team": theirs["team_name"], "You send": send, "You receive": get,
            "Your 14d gain": ours["gain"]["short"], "Your 56d gain": ours["gain"]["long"],
            "Their 14d gain": theirs["gain"]["short"], "Their 56d gain": theirs["gain"]["long"],
            "Their 56d gain with pickups": theirs["gain_with_pickups"]["long"],
            "Your season gain": ours["gain"].get("season"), "Your playoff gain": ours["gain"].get("playoffs"),
            "Their season gain": theirs["gain"].get("season"), "Their playoff gain": theirs["gain"].get("playoffs"),
            "Fit": result["fit"],
        })
    st.caption(f"Evaluated {report['packages_evaluated']:,} roster-feasible packages. "
               "Review gains for both teams and any required cuts.")
    if proposals:
        st.dataframe(pd.DataFrame(suggestions), hide_index=True, width="stretch")
        choice = st.selectbox("Suggested package", list(proposals), key="trade_suggestion")
        if st.button("Load into analyzer", key="load_trade_suggestion"):
            deal = proposals[choice]
            tid = deal["other"]["team_id"]
            st.session_state["trade_partner"] = next(label for label, value in partners.items() if value == tid)
            st.session_state["trade_send"] = [
                label for label, value in own_labels.items() if value in deal["own"]["sends"]]
            st.session_state[f"trade_receive_{tid}"] = [
                label for label, value in _labels(teams[tid]["roster"], players).items()
                if value in deal["own"]["receives"]]
    else:
        st.info("No package in the shortlist clears the projected value and roster-fit screens.")

    st.subheader("Trade analyzer")
    other = partners[st.selectbox("Trade partner", list(partners), key="trade_partner")]
    other_labels = _labels(teams[other]["roster"], players)
    with st.form("trade_analysis"):
        left, right = st.columns(2)
        with left:
            offered = st.multiselect("You send", list(own_labels), key="trade_send")
        with right:
            requested = st.multiselect("You receive", list(other_labels), key=f"trade_receive_{other}")
        submitted = st.form_submit_button("Analyze package", disabled=deadline_passed)
    if submitted and (not offered or not requested):
        st.info("Choose at least one player from each team.")
    if submitted and offered and requested:
        try:
            result = analyzer.evaluate(own, other, [own_labels[p] for p in offered],
                                       [other_labels[p] for p in requested])
        except TradeError as exc:
            st.warning(str(exc))
        else:
            left, right = st.columns(2)
            with left:
                _side(result["own"], players)
            with right:
                _side(result["other"], players)
            st.caption("After totals include required cuts. Pickup gains are conditional. "
                       "The stress and upside columns show separate performance scenarios for each team.")

    st.subheader("Player valuations")
    _valuation_table(analyzer, own)
