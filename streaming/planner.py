"""Construct legal matchup scenarios from an ESPN observation and game forecasts."""
from dataclasses import replace
from datetime import datetime, time, timedelta, timezone

from foundation.http import SourceError
from foundation.league import healthy_on_ir, primary_position_caps
from .espn import NBA_TIME, acquisition_budget
from .optimizer import Day, Player, Problem, optimize

SLOT_NAMES = {0: "PG", 1: "SG", 2: "SF", 3: "PF", 4: "C", 5: "G", 6: "F",
              7: "SG/SF", 8: "G/F", 9: "PF/C", 10: "F/C", 11: "Utility"}
LOCK_TYPES = {"FIRSTGAME_SCORINGPERIOD", "INDIVIDUAL_GAME"}


def requires_ir_clearance(roster):
    return any(healthy_on_ir(entry["lineupSlotId"], entry["playerPoolEntry"]["player"].get("injuryStatus"))
               for entry in roster.values())


def as_datetime(value):
    return datetime.fromisoformat(value).astimezone(NBA_TIME)


def matchup_days(matchup, games, now, roster_settings):
    today = now.astimezone(NBA_TIME).date()
    lineup_lock = roster_settings["lineupLocktimeType"]
    ir_blocked = requires_ir_clearance(matchup.roster)
    days = []
    for offset in range(matchup.last_day - matchup.current_day + 1):
        day = today + timedelta(days=offset)
        schedule = [game for game in games if game["tipoff"].date() == day]
        fallback = datetime.combine(day + timedelta(days=1), time.min, tzinfo=NBA_TIME)
        deadline = min((game["tipoff"] for game in schedule), default=fallback)
        # Transactions are planned before the first league game even under individual locks.
        movable = (deadline > now and matchup.current_day + offset >= matchup.transaction_day
                   and not matchup.transactions_locked and not ir_blocked)
        frozen = {}
        lock_all = offset == 0 and deadline <= now and lineup_lock == "FIRSTGAME_SCORINGPERIOD"
        if offset == 0:
            started = {game[side] for game in schedule if game["tipoff"] <= now
                       for side in ("home_id", "away_id")}
            for pid, row in matchup.roster.items():
                entry = row["playerPoolEntry"]
                if (lock_all or entry.get("lineupLocked") or
                        entry["player"].get("proTeamId") in started):
                    frozen[pid] = row["lineupSlotId"]
        days.append(Day(day, deadline, movable, frozen, lock_all))
    return tuple(days)


def projected_games(events, days, now, games, teams):
    calendar = {game["game_id"]: game for game in games}
    valid_days = {day.date for day in days}
    for event in events:
        pid = int(event["player_id"])
        game = calendar.get(int(event["game_id"]))
        tipoff = as_datetime(event["tipoff"])
        if (game is None or game["tipoff"] != tipoff or game["status"] != "STATUS_SCHEDULED"
                or tipoff <= now or tipoff.date() not in valid_days
                or teams.get(pid) != int(event["nba_team_id"])
                or int(event["nba_team_id"]) not in (game["home_id"], game["away_id"])):
            continue
        yield pid, tipoff.date(), game, event


def _events_by_player(events, days, now, games, teams):
    points, play = {}, {}
    for pid, day, _, event in projected_games(events, days, now, games, teams):
        projected = points.setdefault(pid, {})
        projected[day] = projected.get(day, 0.) + float(event["points"])
        play.setdefault(pid, {})[day] = float(event["play_probability"])
    return points, play


def build_problem(matchup, pool, forecasts, events, games, now, *, protected_ids=()):
    settings = matchup.settings
    roster_settings = settings["rosterSettings"]
    acquisition = settings["acquisitionSettings"]
    if (settings["scoringSettings"]["scoringType"] != "H2H_POINTS"
            or roster_settings["rosterLocktimeType"] not in LOCK_TYPES
            or roster_settings["lineupLocktimeType"] not in LOCK_TYPES
            or roster_settings.get("lineupSlotStatLimits")
            or roster_settings.get("moveLimit", -1) != -1
            or acquisition["acquisitionType"] not in ("WAIVERS_TRADITIONAL", "WAIVERS_NONE")
            or acquisition.get("isUsingAcquisitionBudget")
            or acquisition.get("transactionLockingEnabled")):
        raise SourceError("The streaming planner cannot verify this league's scoring or roster constraints")
    configured = {int(slot): int(cap) for slot, cap in roster_settings["lineupSlotCounts"].items()
                  if int(cap) > 0}
    slots = {slot: cap for slot, cap in configured.items() if slot in SLOT_NAMES}
    if not slots or set(configured).difference({*SLOT_NAMES, 12, 13}):
        raise SourceError("ESPN uses unsupported lineup slots")
    caps = primary_position_caps(roster_settings)
    undroppables = roster_settings.get("isUsingUndroppableList", True)
    roster_limit = sum(slots.values()) + configured.get(12, 0)
    live_slots = {pid: row["lineupSlotId"] for pid, row in matchup.roster.items()}
    snapshot_slots = {p["player_id"]: p["slot"] for p in pool if p["status"] == "ROSTER"}
    if live_slots != snapshot_slots:
        raise SourceError("The ESPN roster changed after the local sync. Refresh the planner inputs")
    days = matchup_days(matchup, games, now, roster_settings)
    teams = {row["player_id"]: row["nba_team_id"] for row in pool}
    for pid, row in matchup.roster.items():
        teams[pid] = row["playerPoolEntry"]["player"].get("proTeamId", teams[pid])
    points, play = _events_by_player(events, days, now, games, teams)
    initial, candidates = [], []
    rates = {}
    for row in pool:
        pid = row["player_id"]
        forecast = forecasts.get(pid, {})
        games_in_forecast = int(forecast.get("games") or 0)
        if forecast.get("baseline_forecast") and games_in_forecast:
            rates[pid] = float(forecast["baseline_forecast"]) / games_in_forecast
        entry = matchup.roster.get(pid)
        live = entry["playerPoolEntry"] if entry else {}
        roster_player = live.get("player", {})
        pos = roster_player.get("defaultPositionId", row["default_position"])
        injured = str(forecast.get("injury_review", "")).lower() == "true"
        frozen = bool(live.get("rosterLocked", row["roster_locked"]) or
                      pid in days[0].frozen)
        if entry is not None:
            can_drop = (pid in rates and row["slot"] != 13 and not injured
                        and pid not in protected_ids
                        and row["injury_status"] in (None, "", "ACTIVE", "HEALTHY", "NORMAL")
                        and (not undroppables or roster_player.get("droppable", row["droppable"]) == 1)
                        and pid not in matchup.pending_players)
            initial.append(Player(pid, row["player"], "ROSTER", row["positions"], pos,
                                  row["slot"], not can_drop, not frozen, None,
                                  points.get(pid, {}), play.get(pid, {}),
                                  forecast.get("opportunity", ""), max(0., rates.get(pid, 0))))
            continue
        if (not teams[pid] or pid in matchup.pending_players or injured
                or str(forecast.get("confirmed_driver_conflict", "")).lower() == "true"
                or row["injury_status"] not in (None, "", "ACTIVE", "HEALTHY", "NORMAL")
                or not points.get(pid) or not any(v > 0 for v in points[pid].values())
                or not row["positions"].intersection(slots) or pos is None and caps):
            continue
        release = now if row["status"] == "FREEAGENT" else None
        if row["status"] == "WAIVERS" and row["waiver_at_ms"] is not None:
            release = datetime.fromtimestamp(row["waiver_at_ms"] / 1000, timezone.utc)
            if release <= now:
                # A stale waiver listing cannot be treated as cleared.
                continue
        if release is not None and any(day.can_move and release < day.deadline for day in days):
            candidates.append(Player(pid, row["player"], row["status"], row["positions"],
                                     pos, None, False, not frozen, release, points[pid], play[pid],
                                     forecast.get("opportunity", ""),
                                     opportunity_drivers=forecast.get("opportunity_drivers", ""),
                                     opportunity_confidence=forecast.get("opportunity_confidence", ""),
                                     direct_replacements=int(forecast.get("pbp_direct_replacements") or 0)))

    if (not initial or sum(not p.injured_reserve for p in initial) > roster_limit
            or caps and any(p.position is None for p in initial if not p.injured_reserve)
            or any(sum(p.position == pos for p in initial if not p.injured_reserve) > cap
                   for pos, cap in caps.items())):
        raise SourceError("The current ESPN roster cannot be reconciled with the configured slot limits")
    best_free_agent = max((rates[p.id] for p in candidates
                           if p.status == "FREEAGENT" and p.id in rates), default=-float("inf"))
    possible_drops = sorted((p for p in initial if not p.protected
                             and rates[p.id] <= best_free_agent + 2),
                            key=lambda p: (rates[p.id], p.id))
    stream_slots = {p.id for p in possible_drops[:2]}
    initial = [replace(p, protected=p.id not in stream_slots) for p in initial]
    selected = {}
    for status in ("FREEAGENT", "WAIVERS"):
        available = [p for p in candidates if p.status == status]
        for day in days:
            eligible = [p for p in available if any(
                earlier.can_move and p.available_at < earlier.deadline
                for earlier in days if earlier.date <= day.date)]
            for p in sorted(eligible, key=lambda p: (-p.points.get(day.date, 0), p.id))[:8]:
                if p.points.get(day.date, 0) > 0:
                    selected[p.id] = p
        for p in sorted(available, key=lambda p: (-sum(p.points.values()), p.id))[:10]:
            selected[p.id] = p
    return Problem(tuple([*initial, *selected.values()]), days, slots, roster_limit, caps), len(candidates)


def public_plan(label, result, baseline):
    if result is None:
        return None
    daily = []
    risks = []
    for day, hold in zip(result["days"], baseline["days"]):
        date = day["day"].date
        actions = []
        drops = day["drops"].copy()
        pairs = {}
        for p in day["adds"]:
            match = next((drop for drop in drops if drop.position == p.position), None)
            if match is not None:
                pairs[p.id] = match
                drops.remove(match)
        for p in day["adds"]:
            status = "Conditional waiver claim" if p.status == "WAIVERS" else "Add free agent"
            replacement = pairs.get(p.id) or (drops.pop(0) if drops else None)
            actions.append({"action": status, "player": p.name, "player_id": p.id,
                            "drop": replacement.name if replacement else None,
                            "drop_player_id": replacement.id if replacement else None,
                            "available_after": (p.available_at.isoformat()
                                                if p.status == "WAIVERS" else None),
                            "opportunity": p.opportunity})
            if p.status == "WAIVERS":
                risks.append(f"Submit a claim for {p.name} before its waiver processing time. "
                             "Include the paired drop in the claim so it depends on a successful award.")
            elif date > result["days"][0]["day"].date:
                risks.append(f"{p.name} may be acquired by another manager before {date.isoformat()}.")
            if p.opportunity in ("temporary vacancy", "return pressure"):
                context = f" Teammate evidence: {p.opportunity_drivers}." if p.opportunity_drivers else ""
                support = f" Confidence: {p.opportunity_confidence}." if p.opportunity_confidence else ""
                sample = f" Observed {p.direct_replacements} direct substitutions." if p.direct_replacements else ""
                risks.append(f"{p.name} has an injury-dependent role ({p.opportunity}).{context}{support}{sample}")
        daily.append({
            "date": date.isoformat(),
            "before": day["day"].deadline.isoformat(),
            "moves_open": day["day"].can_move,
            "actions": actions,
            "points": round(day["points"], 2),
            "hold_points": round(hold["points"], 2),
            "incremental_points": round(day["points"] - hold["points"], 2),
            "lineup": [{"player": p.name, "player_id": p.id, "slot": SLOT_NAMES[slot],
                        "points": round(p.points[date], 2),
                        "play_probability": p.play.get(date)}
                       for p, slot in day["lineup"]],
        })
    if any(row["drops"] for row in result["days"]):
        risks.append("Dropped players may be claimed by another team. Confirm all paired moves in ESPN.")
    if not result["optimal"]:
        risks.append("The solver returned a feasible plan at its time limit. A better sequence may exist.")
    return {"label": label, "acquisitions": result["adds"], "points": round(result["points"], 2),
            "incremental_points": round(result["points"] - baseline["points"], 2),
            "optimal": result["optimal"], "risks": list(dict.fromkeys(risks)), "days": daily}


def build_report(matchup, problem, eligible_count, *, hold=None, budget=None):
    cap = budget if budget is not None else acquisition_budget(matchup)
    if hold is None:
        hold = optimize(problem, 0)
    if hold is None:
        raise SourceError("The roster and lineup constraints prevented a feasible hold baseline")
    can_move = cap.usable != 0 and any(day.can_move for day in problem.days)
    best_found = optimize(problem, cap.usable) if can_move else hold
    choices = {"optimizer": best_found or hold, "hold": hold}
    labels = {"optimizer": "Best free-agent plan" if best_found else "Hold while optimizer is unavailable",
              "hold": "Hold the current roster"}
    if can_move:
        choices["wait"] = optimize(problem, cap.usable, first_day="wait")
        choices["immediate"] = optimize(problem, cap.usable, first_day="now")
        labels.update(wait="Wait until a later day", immediate="Use an add today")
        target = next((p for day in choices["optimizer"]["days"] for p in day["adds"]), None)
        if target is not None:
            fallback = replace(problem, players=tuple(p for p in problem.players if p.id != target.id))
            choices["backup"] = optimize(fallback, cap.usable)
            labels["backup"] = f"If {target.name} is unavailable"
        if cap.usable is not None:
            choices["reserve"] = optimize(problem, cap.usable - 1)
            labels["reserve"] = "Reserve one acquisition"
        if any(p.status == "WAIVERS" for p in problem.players):
            conditional = optimize(problem, cap.usable, allow_waivers=True)
            if conditional and any(p.status == "WAIVERS" for d in conditional["days"] for p in d["adds"]):
                choices["waivers"] = conditional
                labels["waivers"] = "Conditional waiver upside"
    plans = {key: public_plan(labels[key], plan, hold) for key, plan in choices.items()}
    best = plans["optimizer"]
    first_move = next((row["date"] for row in best["days"] if row["actions"]), None)
    if first_move is None:
        if best_found is None:
            decision = "Hold the roster. The optimizer did not return a feasible alternative."
        elif cap.usable == 0:
            decision = "Hold the roster. The planning budget leaves no acquisitions for new moves."
        elif requires_ir_clearance(matchup.roster):
            decision = "Hold the roster. ESPN requires an eligible player in each occupied IR slot before adding."
        elif not can_move:
            decision = "Hold the roster. The remaining scoring days are closed to acquisitions."
        else:
            decision = "Hold the roster. The eligible additions offer no projected lineup gain."
    elif first_move == best["days"][0]["date"]:
        decision = f"Use an acquisition today. The best plan adds {best['incremental_points']:+.1f} projected lineup points."
    else:
        decision = (f"Wait until {first_move} for a projected lineup gain of "
                    f"{best['incremental_points']:+.1f} points.")
        if plans.get("immediate") and plans["immediate"]["points"] == best["points"]:
            decision += " Using an add today projects the same total."
    return {
        "matchup": matchup.number,
        "scoring_period": matchup.current_day,
        "matchup_days": matchup.last_day - matchup.first_day + 1,
        "acquisitions": {"matchup_limit": cap.matchup_limit, "espn_settings_limit": cap.settings_limit, "used": matchup.used,
                         "pending": matchup.pending_adds, "remaining": cap.remaining,
                         "budget_for_new_moves": cap.usable},
        "protected_players": [p.name for p in problem.players if p.initial and p.protected],
        "streamable_roster_players": [p.name for p in problem.players if p.initial and not p.protected],
        "eligible_pool_size": eligible_count,
        "shortlisted_players": sum(not p.initial for p in problem.players),
        "decision": decision,
        "plans": plans,
        "risks": [
            "Points use the latest injury-adjusted forecast and can change with news or schedule revisions.",
            "Expected points count remaining eligible starts. Completed games are common to all strategies.",
            "Roster slots with a game already started remain fixed for today.",
        ],
        "transactions_executed": False,
    }
