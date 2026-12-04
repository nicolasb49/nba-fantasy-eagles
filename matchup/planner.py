"""Simulate current and upcoming ESPN opponents and compare legal streaming decisions."""
from dataclasses import replace
from datetime import datetime, time, timedelta

import numpy as np

from foundation.http import SourceError
from streaming.espn import NBA_TIME, acquisition_budget
from streaming.optimizer import Day, Player, Problem, WinTarget, optimize
from streaming.planner import build_problem, build_report, matchup_days, projected_games, public_plan
from .espn import (ScoringWindow, banked_points, opponent_in, recent_results,
                   scoring_date, scoring_rules)
from .simulation import GameProjection, lineup_total, outcome, simulation_draws

SEARCH = 96
SELECT = 4096
REPORT = 16384


def espn_roster(team):
    return {int(row["playerId"]): row for row in team["roster"]["entries"]}


def nba_team(entry):
    return entry["playerPoolEntry"]["player"].get("proTeamId")


def athlete_name(entry):
    return entry["playerPoolEntry"]["player"]["fullName"]


def active_slot(entry):
    return entry["lineupSlotId"]


def projections_for(entries, events, days, games, now, names=None):
    if names is None:
        names = {pid: athlete_name(entry) for pid, entry in entries.items()}
    mapping = {}
    teams = {pid: nba_team(entry) for pid, entry in entries.items()}
    for pid, day, game, event in projected_games(events, days, now, games, teams):
        key = (day, pid)
        if key in mapping:
            raise SourceError("A player has multiple NBA fixtures on one scoring day")
        mapping[key] = GameProjection(
            pid, names[pid], game["game_id"], day, teams[pid],
            float(event["points"]), float(event["play_probability"]),
        )
    return mapping


def fixed_roster(entries, days, slots, projections):
    roster = []
    for pid, entry in entries.items():
        raw = entry["playerPoolEntry"]["player"]
        forecast = {date: game.points for (date, player_id), game in projections.items() if player_id == pid}
        play = {date: game.play for (date, player_id), game in projections.items() if player_id == pid}
        roster.append(Player(pid, raw["fullName"], "ROSTER", frozenset(raw["eligibleSlots"]),
                             raw.get("defaultPositionId"), entry["lineupSlotId"],
                             True, False, None, forecast, play))
    problem = Problem(tuple(roster), days, slots, len(roster), {})
    result = optimize(problem, 0)
    if result is None:
        raise SourceError("The fixed ESPN roster could not be assigned to any legal lineup")
    return result


def partial_games(entries, games, fractions, now, slots, profiles):
    """Estimate unearned points in games with a clock and a locked scoring starter."""
    by_team = {game[side]: (game["game_id"], fractions[game["game_id"]])
               for game in games if game["game_id"] in fractions
               for side in ("home_id", "away_id")}
    result = {}
    for pid, entry in entries.items():
        if active_slot(entry) not in slots or nba_team(entry) not in by_team or pid not in profiles:
            continue
        game, fraction = by_team[nba_team(entry)]
        if fraction <= 0:
            continue
        raw = entry["playerPoolEntry"]["player"]
        probability = 0. if raw.get("injuryStatus") in ("OUT", "SUSPENSION") else .94
        result[now.date(), pid] = GameProjection(
            pid, athlete_name(entry), game, now.date(), nba_team(entry),
            profiles[pid].mean * fraction * probability, probability, fraction,
        )
    return result


def result_keys(result):
    return [(row["day"].date, player.id) for row in result["days"] for player, _ in row["lineup"]]


def plan_keys(plan):
    return [(datetime.fromisoformat(row["date"]).date(), item["player_id"])
            for row in plan["days"] for item in row["lineup"]]


def opponent_details(entries, mapping, result, days, slots, games):
    starts = set(result_keys(result))
    active_nba_teams = {nba_team(entry) for entry in entries.values() if active_slot(entry) != 13}
    roster = []
    for pid, entry in entries.items():
        opportunities = [game for key, game in mapping.items() if key[1] == pid]
        starting = [game for game in opportunities if (game.day, pid) in starts]
        roster.append({
            "player": athlete_name(entry),
            "injury_status": entry["playerPoolEntry"]["player"].get("injuryStatus"),
            "injured_reserve": active_slot(entry) == 13,
            "projected_games": len(opportunities),
            "usable_starts": len(starting),
            "points": round(sum(game.points for game in starting), 2),
        })
    roster.sort(key=lambda row: (-row["points"], row["player"]))
    availability = []
    for day, lineup in zip(days, result["days"]):
        active = [p for p, _ in lineup["lineup"]]
        remaining_slots = sum(slots.values()) - sum(slot in slots for slot in day.frozen.values())
        required = len([p for p in active if p.id not in day.frozen])
        availability.append({
            "date": day.date.isoformat(),
            "scheduled_games": [f"{game['away']} @ {game['home']}" for game in games
                                if game["tipoff"].date() == day.date and game["status"] == "STATUS_SCHEDULED"
                                and {game["home_id"], game["away_id"]} & active_nba_teams],
            "usable_starts": len(active),
            "open_scoring_slots": max(0, remaining_slots - required),
            "points": round(lineup["points"], 2),
            "at_risk_starts": sum(p.play.get(day.date, 1.) < .75 for p in active),
        })
    return roster, availability


def upcoming_preview(current, upcoming, team_id, now, slots, profiles, events, games):
    opponent = opponent_in(upcoming.pairing, team_id)
    first = scoring_date(now.date(), current.current_day, upcoming.start)
    last = scoring_date(now.date(), current.current_day, upcoming.end)
    limit = min(last, now.date() + timedelta(days=13))
    days = tuple(Day(first + timedelta(days=i), datetime.combine(
        first + timedelta(days=i + 1), time.min, tzinfo=NBA_TIME), False, {})
        for i in range((limit - first).days + 1))
    own_entries = current.roster
    opp_entries = espn_roster(current.teams[opponent])
    result = {"matchup": upcoming.number, "opponent": current.teams[opponent]["name"],
              "start_date": first.isoformat(), "end_date": last.isoformat(),
              "projected_through": limit.isoformat() if days else None,
              "opponent_results": recent_results(current.schedule, opponent, current.number)}
    if not days:
        result["opponent_roster"], result["schedule"] = opponent_details(
            opp_entries, {}, {"days": []}, (), slots, games)
        return result
    ours = projections_for(own_entries, events, days, games, now)
    theirs = projections_for(opp_entries, events, days, games, now)
    own_lineup = fixed_roster(own_entries, days, slots, ours)
    opp_lineup = fixed_roster(opp_entries, days, slots, theirs)
    roster, schedule = opponent_details(opp_entries, theirs, opp_lineup, days, slots, games)
    result.update(opponent_roster=roster, schedule=schedule)
    if limit == last:
        quantum, tiebreak = scoring_rules(current.settings, upcoming, team_id)
        draws = simulation_draws({**ours, **theirs}, profiles, quantum, REPORT, seed=218)
        result["forecast"] = outcome(lineup_total(draws, result_keys(own_lineup), REPORT),
                                     lineup_total(draws, result_keys(opp_lineup), REPORT), tiebreak)
    return result


def current_preview(current, team_id, pool, forecasts, events, games, profiles, fractions, now):
    window = ScoringWindow(current.number, current.first_day, current.last_day, current.pairing)
    quantum, tiebreak = scoring_rules(current.settings, window, team_id)
    opponent = opponent_in(current.pairing, team_id)
    opp_entries = espn_roster(current.teams[opponent])
    if current.roster.keys() & opp_entries.keys():
        raise SourceError("ESPN reports a player on both sides. Refresh after the roster update")
    owned = {pid for team in current.teams.values() for pid in espn_roster(team)}
    pool = [row for row in pool if row["status"] == "ROSTER" or row["player_id"] not in owned]
    our_banked, opp_banked = (banked_points(current.pairing, owner) for owner in (team_id, opponent))
    problem, eligible = build_problem(current, pool, forecasts, events, games, now)
    streaming = build_report(current, problem, eligible)
    opp_days = matchup_days(replace(current, roster=opp_entries), games, now,
                             current.settings["rosterSettings"])
    opp_projection = projections_for(opp_entries, events, opp_days, games, now)
    opp_lineup = fixed_roster(opp_entries, opp_days, problem.slots, opp_projection)

    # Free-agent choices use the same validated fixtures and basketball team as Task 7.
    metadata = {p["player_id"]: p for p in pool}
    selected = {p.id: p.name for p in problem.players}
    universe = dict(current.roster)
    for pid in selected.keys() - universe.keys():
        universe[pid] = {"playerPoolEntry": {"player": {"proTeamId": metadata[pid]["nba_team_id"]}}}
    own_projection = projections_for(universe, events, problem.days, games, now, selected)
    our_partial = partial_games(current.roster, games, fractions, now, problem.slots, profiles)
    opp_partial = partial_games(opp_entries, games, fractions, now, problem.slots, profiles)
    size = SEARCH + SELECT + REPORT
    draws = simulation_draws({**own_projection, **opp_projection, **our_partial, **opp_partial},
                             profiles, quantum, size, seed=781)
    opponent_keys = result_keys(opp_lineup)
    opp_total = opp_banked + lineup_total(draws, [*opponent_keys, *opp_partial], size)
    own_fixed = our_banked + lineup_total(draws, our_partial, size)
    hold = optimize(problem, 0)
    hold_keys = result_keys(hold)
    locked = [(day.date, pid) for day in problem.days for pid in day.frozen
              if (day.date, pid) in hold_keys]
    locks_total = lineup_total(draws, locked, size)
    cap = acquisition_budget(current)
    plans = {key: plan for key, plan in streaming["plans"].items() if plan}
    solver_status = "no signing capacity"
    if cap.usable != 0 and any(day.can_move for day in problem.days):
        target = WinTarget(
            opp_total[:SEARCH] - own_fixed[:SEARCH] - locks_total[:SEARCH] +
            (0. if tiebreak == 1 else quantum),
            {key: values[:SEARCH] for key, values in draws.items()},
        )
        winner = optimize(problem, cap.usable, seconds=10, win_target=target)
        if winner is not None:
            plans["win_probability"] = public_plan("Optimize matchup wins", winner, hold)
            solver_status = "optimal on search scenarios" if winner["optimal"] else "feasible at time limit"
        else:
            solver_status = "no incumbent returned"

    scores = {}
    selection = slice(SEARCH, SEARCH + SELECT)
    reporting = slice(SEARCH + SELECT, None)
    for key, plan in plans.items():
        our_total = own_fixed + lineup_total(draws, plan_keys(plan), size)
        metrics = outcome(our_total[reporting], opp_total[reporting], tiebreak)
        metrics["win_if_opponent_adds_15_points"] = outcome(
            our_total[reporting], opp_total[reporting] + 15., tiebreak)["win"]
        pick = outcome(our_total[selection], opp_total[selection], tiebreak)
        scores[key] = (pick["win"], pick["own_mean"])
        plan["matchup"] = metrics

    # A half-point win-rate tolerance avoids overreacting to scenario sampling variation.
    actionable = {key: values for key, values in scores.items() if key != "waivers"}
    highest = max(win for win, _ in actionable.values())
    top = [key for key, (win, _) in actionable.items() if highest - win <= .005]
    best = max(top, key=lambda key: (-plans[key]["acquisitions"], scores[key][1]))
    baseline = plans["hold"]["matchup"]["win"]
    for plan in plans.values():
        plan["matchup"]["win_gain_pp"] = (plan["matchup"]["win"] - baseline) * 100.

    opp_roster, schedule = opponent_details(opp_entries, opp_projection, opp_lineup,
                                            opp_days, problem.slots, games)
    our_by_day = {row["date"]: row for row in plans[best]["days"]}
    for day in schedule:
        own = our_by_day[day["date"]]
        day["own_points"] = own["points"]
        day["projected_owner_edge"] = round(own["points"] - day["points"], 2)
    gaps = [row for row in schedule if row["open_scoring_slots"] and row["projected_owner_edge"] > 0]
    risk = [row for row in schedule if row["projected_owner_edge"] < 0]
    return {
        "matchup": current.number,
        "opponent": current.teams[opponent]["name"],
        "own_banked": our_banked, "opponent_banked": opp_banked,
        "start_date": scoring_date(now.date(), current.current_day, current.first_day).isoformat(),
        "end_date": problem.days[-1].date.isoformat(),
        "opponent_results": recent_results(current.schedule, opponent, current.number),
        "opponent_roster": opp_roster, "schedule": schedule,
        "opportunities": sorted(gaps, key=lambda row: -row["projected_owner_edge"]),
        "difficult_days": sorted(risk, key=lambda row: row["projected_owner_edge"]),
        "strategy": best, "plans": plans,
        "solver_status": solver_status,
        "search_draws": SEARCH, "selection_draws": SELECT, "reporting_draws": REPORT,
        "partial_games": len(fractions),
        "partial_starters": len(our_partial) + len(opp_partial),
        "acquisitions": streaming["acquisitions"],
    }, problem.slots
