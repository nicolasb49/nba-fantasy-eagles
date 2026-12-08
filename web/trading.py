"""Trade suggestions, roster-aware package analysis, and valuation screens."""
from datetime import datetime

import pandas as pd
import plotly.express as px

from dashboard import POSITIONS
from trades.analyzer import Analyzer, TradeError

from .ui import chart, columns, details, filters, local_time, note, panel, select, table

SIGNALS = ("All", "Buy-low candidate", "Sell-high candidate", "Below long-run projection",
           "Above long-run projection", "Injury-dependent value", "Insufficient history")


def _labels(ids, players):
    return {str(pid): players[pid]["name"] for pid in ids}


def _side(result, players):
    items = []
    sent, received = result["asset_value_sent"], result["asset_value_received"]
    if sent is not None and received is not None:
        items.append(note(f"Trade value index · {sent:.0f} sent / {received:.0f} received"))
    horizons = {"short": "14 days", "long": "56 days"}
    if "season" in result["gain"]:
        horizons["season"] = "Fantasy season remaining"
    if result["after"].get("rounds"):
        horizons["playoffs"] = "Fantasy playoffs"
    items.extend([table([{
        "Horizon": label, "Before": result["before"][period], "After": result["after"][period],
        "Gain": result["gain"][period], "Gain with pickups": result["gain_with_pickups"][period],
        "Stress gain": result["stress_gain"][period], "Upside gain": result["upside_gain"][period],
    } for period, label in horizons.items()]),
        note(f"Projected starts over 56 days {result['before']['long_starts']} → {result['after']['long_starts']}")])
    before, after = result["before"]["open_slots"], result["after"]["open_slots"]
    changes = {slot: before.get(slot, 0) - after.get(slot, 0) for slot in before.keys() | after.keys()}
    filled = sorted((slot for slot in changes if changes[slot] > 0), key=lambda slot: (-changes[slot], slot))
    lost = sorted((slot for slot in changes if changes[slot] < 0), key=lambda slot: (changes[slot], slot))
    for heading, slots in (("Slots filled more often", filled), ("Slots filled less often", lost)):
        if slots:
            items.append(note(f"{heading} · " + ", ".join(f"{slot} ({changes[slot]:+d} days)" for slot in slots)))
    for heading, ids in (
        ("Required cuts", result["cuts"]), ("Conditional replacement pickups", result["pickups"]),
        ("Later IR activations", [move["player_id"] for move in result["after"]["modeled_ir_activations"]]),
    ):
        if ids:
            items.append(note(f"{heading} · " + ", ".join(players[pid]["name"] for pid in ids)))
    return panel(result["team_name"], *items, *(note(risk) for risk in result["risks"]))


def _valuation(analyzer, own, query):
    groups = {"rostered": "All rostered players", "FREEAGENT": "Free agents", "WAIVERS": "Waivers"}
    groups.update({str(tid): f"{row['name']} · team {tid}" for tid, row in analyzer.teams.items()})
    group = select(query, "pool", "Valuation pool", groups, own)
    signal = select(query, "signal", "Valuation signal", SIGNALS)
    owner = group["value"]
    rows = []
    for p in analyzer.players.values():
        if ((owner.isdecimal() and p["owner"] != int(owner))
                or (owner in ("FREEAGENT", "WAIVERS") and p["status"] != owner)
                or (owner == "rostered" and p["owner"] is None)
                or (signal["value"] != "All" and p["signal"] != signal["value"])):
            continue
        team = analyzer.teams.get(p["owner"], {})
        rows.append({
            "Player": p["name"], "Owner": team.get("name", p["status"]),
            "Eligible positions": ", ".join(POSITIONS[s] for s in p["slots"] if s in POSITIONS),
            "14d points": p["short_points"], "56d points": p["long_points"],
            "NBA season remaining": p.get("season_points"), "Fantasy season remaining": p.get("fantasy_points"),
            "Playoff points": p.get("playoff_points"), "Playoff schedule": p.get("playoff_schedule_grade"),
            "14d above replacement": p["short_above_replacement"], "56d above replacement": p["long_above_replacement"],
            "Trade value index": p["trade_value"], "Recent points / NBA team game": p["recent_rate"],
            "Steady points / NBA team game": p["sustainable_rate"], "Signal": p["signal"],
            "ESPN injury": p["injury_status"], "Coverage": p["forecast_quality"], "ESPN owned (%)": p["espn_percent_owned"],
        })
    frame = pd.DataFrame(rows)
    items = [filters(query, group, signal, anchor="valuations")]
    if frame.empty:
        items.append(note("No players match the selected valuation filters.", "info"))
    else:
        items.append(table(frame.sort_values("56d above replacement", ascending=False), search=True))
        recent, steady = "Recent points / NBA team game", "Steady points / NBA team game"
        form = frame.dropna(subset=[recent, steady])
        if not form.empty:
            low, high = float(form[[recent, steady]].min().min()), float(form[[recent, steady]].max().max())
            plot = px.scatter(form, x=recent, y=steady, color="Signal", hover_name="Player",
                              hover_data=["Owner", "ESPN injury"])
            plot.add_shape(type="line", x0=low, x1=high, y0=low, y1=high,
                           line={"color": "#64748b", "dash": "dot"})
            items.append(details("Recent scoring and sustainable value", chart(plot)))
    return panel("Player valuations", *items, anchor="valuations", note="Buy-low and sell-high compare recent scoring "
                 "with sustainable production. Ownership is ESPN-wide. Replacement levels use this league’s player pool.")


def _suggestions(report, players, query):
    rows, choices = [], {}
    for key, result in enumerate(report["suggestions"], 1):
        ours, theirs = result["own"], result["other"]
        send = ", ".join(players[p]["name"] for p in ours["sends"])
        get = ", ".join(players[p]["name"] for p in ours["receives"])
        choices[str(key)] = f"{theirs['team_name']} · {send} for {get}"
        rows.append({
            "Team": theirs["team_name"], "You send": send, "You receive": get,
            "Your 14d gain": ours["gain"]["short"], "Your 56d gain": ours["gain"]["long"],
            "Their 14d gain": theirs["gain"]["short"], "Their 56d gain": theirs["gain"]["long"],
            "Their 56d gain with pickups": theirs["gain_with_pickups"]["long"],
            "Your season gain": ours["gain"].get("season"), "Your playoff gain": ours["gain"].get("playoffs"),
            "Their season gain": theirs["gain"].get("season"), "Their playoff gain": theirs["gain"].get("playoffs"),
            "Fit": result["fit"],
        })
    control = select(query, "suggestion", "Suggested package", choices)
    return panel("Suggested packages", table(rows, empty="No package cleared the projected value and roster-fit screens."),
                 {"kind": "load_trade", "field": control,
                  "hidden": [(key, query[key]) for key in ("pool", "signal") if key in query]} if choices else None,
                 note=f"Evaluated {report['packages_evaluated']:,} roster-feasible packages.")


def trades(data, query):
    report = data["trades"]
    if not report:
        return [note("Refresh to value players and compare trades with teams in your league.", "info")]
    generated = datetime.fromisoformat(report["generated_at"])
    now = datetime.now(generated.tzinfo)
    deadline = report["rules"]["deadline"]
    deadline_passed = bool(deadline and datetime.fromisoformat(deadline) <= now)
    stale = data["trades_stale"] or generated.date() != now.date()
    if deadline_passed:
        report = {**report, "rules": {**report["rules"], "deadline_passed": True}, "suggestions": []}
    analyzer = Analyzer(report)
    players, teams = analyzer.players, analyzer.teams
    own = report["own_team_id"]
    blocks = [note(f"Updated {local_time(generated)} · 14- and 56-day windows · "
                   f"ESPN review period {report['rules']['review_hours']} hours")]
    if deadline:
        blocks.append(note(f"ESPN trade deadline {local_time(deadline)}"))
    if deadline_passed:
        blocks.append(note("The ESPN trade deadline has passed.", "warning"))
    if stale:
        blocks.append(note("Player valuations use an older roster or forecast. Refresh to analyze a package.", "warning"))
        return [*blocks, _valuation(analyzer, own, query)]
    partners = {str(tid): f"{team['name']} · team {tid}" for tid, team in teams.items() if tid != own}
    if not partners:
        return [*blocks, note("No other ESPN teams are available to evaluate.", "info"),
                _valuation(analyzer, own, query)]
    blocks.append(_suggestions(report, players, query))
    sent, received = query.getlist("send"), query.getlist("receive")
    partner = select(query, "partner", "Trade partner", partners)
    if query.get("load") == "1" and report["suggestions"]:
        key = query.get("suggestion", "")
        if key.isascii() and key.isdecimal() and len(key) < 6 and 1 <= int(key) <= len(report["suggestions"]):
            picked = report["suggestions"][int(key) - 1]
            partner["value"] = str(picked["other"]["team_id"])
            sent = list(map(str, picked["own"]["sends"]))
            received = list(map(str, picked["own"]["receives"]))
    other = int(partner["value"])
    sends, receives = _labels(teams[own]["roster"], players), _labels(teams[other]["roster"], players)
    sent = [pid for pid in dict.fromkeys(sent) if pid in sends]
    received = [pid for pid in dict.fromkeys(received) if pid in receives]
    form = {"kind": "trade_form", "field": partner, "sends": sends, "receives": receives, "sent": sent,
            "received": received, "disabled": deadline_passed,
            "hidden": [(key, query[key]) for key in ("pool", "signal") if key in query]}
    outputs = [form]
    if query.get("analyze") == "1" and not deadline_passed:
        if not sent or not received:
            outputs.append(note("Choose at least one player from each team.", "info"))
        else:
            try:
                result = analyzer.evaluate(own, other, list(map(int, sent)), list(map(int, received)))
            except TradeError as exc:
                outputs.append(note(str(exc), "warning"))
            else:
                outputs.extend([columns(_side(result["own"], players), _side(result["other"], players)),
                                note("After totals include required cuts. Pickup gains are conditional. "
                                     "Stress and upside show separate performance scenarios.")])
    blocks.append(panel("Trade analyzer", *outputs, anchor="analyzer"))
    blocks.append(_valuation(analyzer, own, query))
    return blocks
