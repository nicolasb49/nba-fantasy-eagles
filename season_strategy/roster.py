"""Fit available talent to a roster now and across the actual fantasy playoff calendar."""
from datetime import date, timedelta

from forecast.opportunity import SEVERITY, status_key
from trades.analyzer import Analyzer


def _balanced(gain, dates, rounds, immediate=0.):
    first_playoff = date.fromisoformat(rounds[0]["start"]) if rounds else None
    regular_days = sum(first_playoff is None or day < first_playoff for day in dates)
    round_count = sum(date.fromisoformat(period["end"]) >= dates[0] for period in rounds) if dates else 0
    regular_gain = gain.get("season", 0.) - gain.get("playoffs", 0.)
    return (immediate + .60 * 7 / max(7, regular_days) * regular_gain
            + .75 * gain.get("playoffs", 0.) / max(1, round_count))


def _difference(before, after):
    return {period: round(after.get(period, 0.) - before.get(period, 0.), 2)
            for period in ("short", "season", "playoffs")}


def _round_delta(before, after):
    return {name: round(row["points"] - before.get("rounds", {}).get(name, {}).get("points", 0.), 2)
            for name, row in after.get("rounds", {}).items()}


def build_strategy(report, analyzer):
    owner = report["own_team_id"]
    active, ir = analyzer.active(owner), analyzer.reserve(owner)
    baseline = analyzer.lineup(active, ir, use_current=True)
    windows = report["window"].get("rounds", ())
    role_days = [date.fromisoformat(day) for day in analyzer.dates]
    roster = []
    for pid in (*active, *ir):
        player = analyzer.players[pid]
        without = analyzer.lineup([p for p in active if p != pid], [p for p in ir if p != pid],
                                  use_current=True)
        loss = _difference(without, baseline)
        roster.append({
            "player_id": pid, "player": player["name"], "injured_reserve": pid in ir,
            "injury": player["injury_status"], "coverage": player["forecast_quality"],
            "remaining_lineup_value": loss["season"], "playoff_lineup_value": loss["playoffs"],
            "round_lineup_value": _round_delta(without, baseline),
        })
    holds = sorted(roster, key=lambda row: (-row["playoff_lineup_value"],
                                            -row["remaining_lineup_value"], row["player"]))
    holds = [row for row in holds if row["remaining_lineup_value"] > 0 or row["playoff_lineup_value"] > 0][:6]
    trade_changes = [{"team": rec["other"]["team_name"], "sends": rec["own"]["sends"],
                      "receives": rec["own"]["receives"], "gain": rec["own"]["gain"],
                      "other_gain": rec["other"]["gain"]}
                     for rec in report.get("suggestions", ())
                     if rec["own"]["gain"].get("season", 0.) > 0]
    trade_changes.sort(key=lambda row: (-row["gain"].get("playoffs", 0.), -row["gain"]["season"]))
    info = {"baseline": baseline, "roster": roster, "holds": holds, "targets": [],
            "trade_targets": trade_changes[:5], "plans_evaluated": 0}
    if not analyzer.teams[owner]["season_adds_possible"] or analyzer.teams[owner]["locked"]:
        return info

    protection = {row["player_id"] for row in holds}
    possible_cuts = sorted(
        (row for row in roster if not row["injured_reserve"]
         and row["player_id"] not in protection
         and analyzer.players[row["player_id"]]["droppable"]
         and not analyzer.players[row["player_id"]]["locked"]
         and SEVERITY.get(status_key(row["injury"]), 1.) == 1.
         and row["coverage"] == "Established"),
        key=lambda row: (row["remaining_lineup_value"], row["playoff_lineup_value"], row["player"]),
    )[:6]
    drops = [row["player_id"] for row in possible_cuts]
    if len(active) < analyzer.rules["active_capacity"]:
        drops.insert(0, None)
    if not drops:
        return info
    finalists = sorted(
        (p for p in analyzer.players.values()
         if p["status"] == "FREEAGENT" and p["forecast_quality"] == "Established"
         and p.get("fantasy_points") is not None and not p["locked"]
         and (p["default_position"] is not None or not analyzer.caps)
         and SEVERITY.get(status_key(p["injury_status"]), 1.) == 1.),
        key=lambda p: p["player_id"],
    )
    markets = {}
    for p in finalists:
        markets.setdefault(p["default_position"], []).append(p)
    search = set(analyzer.free)
    for group in markets.values():
        strong = sorted(group, key=lambda p: (-(p["fantasy_above_replacement"] or 0.), p["player_id"]))
        playoff_fit = sorted(group, key=lambda p: (-(p["playoff_above_replacement"] or 0.), p["player_id"]))
        search.update(p["player_id"] for p in [*strong[:5], *playoff_fit[:5]])
    candidates = []
    for p in finalists:
        pid = p["player_id"]
        if pid not in search:
            continue
        best = None
        for drop in drops:
            candidate = [i for i in active if i != drop] + [pid]
            if len(candidate) > analyzer.rules["active_capacity"] or analyzer._overpositions(candidate):
                continue
            result = analyzer.lineup(candidate, ir, use_current=True)
            gain = _difference(baseline, result)
            info["plans_evaluated"] += 1
            if gain["season"] <= 0 and gain["playoffs"] <= 0:
                continue
            score = _balanced(gain, role_days, windows, immediate=gain["short"] / 2)
            if best is None or score > best["strategy_score"]:
                best = {"add": pid, "drop": drop, "gain": gain,
                        "round_gain": _round_delta(baseline, result), "strategy_score": round(score, 2)}
        if best:
            candidates.append(best)
    info["targets"] = sorted(candidates, key=lambda row: (-row["strategy_score"], row["add"]))[:12]
    return info


def annotate_streaming(streaming, valuations):
    """Score each legal terminal roster after the streaming matchup ends."""
    analyzer = Analyzer(valuations)
    own = valuations["own_team_id"]
    active, ir = analyzer.active(own), analyzer.reserve(own)
    choices = streaming["plans"]
    dates = choices["hold"]["days"]
    cutoff = date.fromisoformat(dates[-1]["date"]) + timedelta(days=1)
    remaining = [date.fromisoformat(v) for v in analyzer.dates if v >= cutoff.isoformat()]
    if not remaining:
        return streaming
    baseline = analyzer.lineup(active, ir, use_current=True, from_date=cutoff.isoformat())
    windows = valuations["window"].get("rounds", ())
    options = {}
    for key, plan in choices.items():
        if not plan:
            continue
        terminal, reserve = set(active), set(ir)
        complete = True
        for day in plan["days"]:
            for move in day["actions"]:
                pid = move["player_id"]
                if pid not in analyzer.players:
                    complete = False
                    break
                terminal.add(pid)
                terminal.discard(move["drop_player_id"])
                reserve.discard(move["drop_player_id"])
            if not complete:
                break
        if not complete:
            continue
        end_roster = analyzer.lineup(terminal, reserve, use_current=True, from_date=cutoff.isoformat())
        gain = _difference(baseline, end_roster)
        value = _balanced(gain, remaining, windows, immediate=plan["incremental_points"])
        plan["future_roster"] = {"season_gain": gain["season"], "playoff_gain": gain["playoffs"],
                                 "score": round(value, 2)}
        if key != "waivers":
            options[key] = value
    if options:
        streaming["season_balanced_strategy"] = max(options, key=options.get)
    return streaming


def annotate_add_drop(recommendations, valuations):
    analyzer = Analyzer(valuations)
    owner = valuations["own_team_id"]
    active, ir = analyzer.active(owner), analyzer.reserve(owner)
    baseline = analyzer.lineup(active, ir, use_current=True)
    for pair in recommendations["summary"]["ranked_adds"]:
        added, released = pair["player_id"], pair["drop_player_id"]
        if added not in analyzer.players or released not in active:
            continue
        after = [pid for pid in active if pid != released] + [added]
        if analyzer._overpositions(after):
            continue
        gain = _difference(baseline, analyzer.lineup(after, ir, use_current=True))
        pair["season_gain"] = gain["season"]
        pair["playoff_gain"] = gain["playoffs"]
