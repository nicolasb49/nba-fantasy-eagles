"""Add/drop, streaming, matchup, and season planning views."""
from datetime import datetime
import json

import pandas as pd

from recommendations.decision import action_text
from streaming.planner import SLOT_NAMES

from .ui import card, code, columns, details, filters, local_time, metrics, note, panel, select, table


def add_drop(data, query):
    report = data["recommendations"]
    summary = report.get("summary", {})
    constraints = report.get("league_constraints", {})
    ranked = [{
        "Add": item["player"], "Availability": item["availability"], "Drop": item["replaces"],
        "Type": item["type"], "7d gain": item["expected_gain_7d"], "14d gain": item["expected_gain_14d"],
        "Season gain": item.get("season_gain"), "Playoff gain": item.get("playoff_gain"),
        "7d games (add/drop)": f"{item['candidate_games_7d']}/{item['drop_games_7d']}",
        "14d games (add/drop)": f"{item['candidate_games_14d']}/{item['drop_games_14d']}",
        "Eligible fit": ", ".join(item["replacement_positions"]), "Trend": item.get("forecast_trend"),
        "Opportunity": item.get("opportunity"), "Risks": " · ".join(item["risks"]),
    } for item in summary.get("ranked_adds", [])]
    holds = pd.DataFrame(summary.get("holds", []))
    if not holds.empty:
        holds = holds.sort_values("projected_points_14d", na_position="first")
    blocks = []
    if "absence_watch" in summary:
        blocks.append({"kind": "page_link", "slug": "watch", "label": "View injury-driven Add, Hold and Watch decisions"})
    if data["recommendations_stale"]:
        blocks.append(note("The 7- and 14-day player comparisons use older data.", "warning"))
    if constraints.get("acquisition_blocked_by_ir"):
        blocks.append(note("ESPN requires an eligible player in each occupied IR slot before adding.", "warning"))
    blocks.extend([
        panel("7- and 14-day player comparisons", table(ranked, empty="No replacement cleared the forecast comparison."),
              note(report.get("valuation_method", "")), note(report.get("historical_backtest", {}).get("limitation", "")),
              note="Each row is a separate replacement ranked by projected player totals."),
        columns(panel("Holds", table(holds)), panel("Watchlist", table(summary.get("watchlist", [])))),
    ])
    if constraints:
        blocks.append(details("League transaction and lineup rules", code(json.dumps(constraints, indent=2))))
    return blocks


def _moves(day):
    terms = []
    for action in day["actions"]:
        text = action_text(action)
        if action.get("available_after"):
            text += f" · processes {local_time(action['available_after'], '%d %b %H:%M %Z')}"
        terms.append(text)
    return " · ".join(terms) or "Hold"


def _deadline(day):
    return local_time(day["before"], "%d %b %H:%M %Z") if day["moves_open"] else "Locked"


def _aged(stale, report):
    generated = datetime.fromisoformat(report["generated_at"])
    return stale or generated.date() != datetime.now(generated.tzinfo).date()


def _expired(plan):
    return any(row["actions"] and datetime.fromisoformat(row["before"]) <= datetime.now().astimezone()
               for row in plan["days"])


def streaming(data, query, decision):
    report = data["streaming"]
    if not report:
        return [note("Refresh to retrieve the ESPN acquisition budget and build a plan.", "info")]
    budget = report["acquisitions"]
    plans = {key: value for key, value in report["plans"].items() if value}
    preferred = decision["strategy"] if decision else "hold"
    balanced = plans.get(report.get("season_balanced_strategy"))
    if decision:
        matchup = data["matchup"]
        selected = matchup["current"]["plans"][preferred]
        if report["generated_at"] == matchup["generated_at"] and plans.get(preferred, {}).get("future_roster"):
            selected = {**selected, "future_roster": plans[preferred]["future_roster"]}
        plans[preferred] = selected
    chosen = select(query, "plan", "Streaming scenario", {key: plan["label"] for key, plan in plans.items()}, preferred)
    plan = plans[chosen["value"]]
    blocks = []
    if _aged(data["streaming_stale"], report) or _expired(plan):
        blocks.append(note("The scoring day, roster, forecast or deadline has changed. Refresh before using this plan.", "warning"))
    limit, left = budget["matchup_limit"], budget["remaining"]
    blocks.extend([
        metrics(card("Matchup add limit", "Unlimited" if limit is None else limit),
                card("Adds used", budget["used"]), card("Adds remaining", "Unlimited" if left is None else left)),
        note(f"Matchup {report['matchup']} · Updated {local_time(report['generated_at'])}"),
    ])
    if budget["pending"]:
        blocks.append(note(f"Planning budget reserves {budget['pending']} for pending ESPN acquisitions."))
    summary = [{
        "Strategy": value["label"], "Preferred": bool(decision and key == preferred),
        "Adds": value["acquisitions"], "Projected lineup points": value["points"],
        "Gain vs hold": value["incremental_points"],
        "First move": next((row["date"] for row in value["days"] if row["actions"]), "Hold"),
        "Later season gain": value.get("future_roster", {}).get("season_gain"),
        "Later playoff gain": value.get("future_roster", {}).get("playoff_gain"),
    } for key, value in plans.items()]
    if not any(row["Later season gain"] is not None for row in summary):
        for row in summary:
            del row["Later season gain"], row["Later playoff gain"]
    blocks.append(panel("Scenario comparison", table(summary),
                        note(f"Highest season-balanced score · {balanced['label']}. The score includes projected "
                             "roster value after the matchup." if balanced else "")))
    blocks.append(panel("Daily plan", filters(query, chosen, anchor="daily-plan"), table([{
        "NBA scoring date": row["date"], "Moves": _moves(row), "Deadline": _deadline(row),
        "Lineup points": row["points"], "Gain vs hold": row["incremental_points"],
    } for row in plan["days"]]), *(note(risk, "warning") for risk in plan["risks"]),
        note="Scoring dates use NBA Eastern time. Action deadlines use Berlin time.", anchor="daily-plan"))
    lineup = [{"Date": row["date"], "Slot": item["slot"], "Player": item["player"],
               "Expected points": item["points"], "Planning availability weight": item["play_probability"]}
              for row in plan["days"] for item in row["lineup"]]
    blocks.append(details("Lineup assignments and protected players",
                          table(lineup, percents=("Planning availability weight",)),
                          note("Protected · " + ", ".join(report["protected_players"])),
                          note("Eligible to stream · " + ", ".join(report["streamable_roster_players"])
                               if report["streamable_roster_players"] else ""),
                          *(note(risk) for risk in report["risks"])))
    return blocks


def _opponent(report):
    roster = pd.DataFrame(report["opponent_roster"]).rename(columns={
        "player": "Player", "injury_status": "ESPN injury", "injured_reserve": "IR",
        "projected_games": "Games with projection", "usable_starts": "Projected starts",
        "points": "Expected starter points",
    })
    results = pd.DataFrame(report["opponent_results"]).rename(columns={
        "matchup": "Matchup", "points": "Their score", "opponent_points": "Points against", "result": "Result",
    })
    items = [table(roster)]
    if not results.empty:
        items.append(table(results))
    return details(f"{report['opponent']} roster and recent results", *items)


def _matchup_evaluation(report):
    items = []
    evaluation = report["evaluation"]
    if evaluation.get("test_played_games"):
        items.append(note(f"The 80% appearance-score interval covered {evaluation['coverage80_scaled']:.1%} of "
                          f"{evaluation['test_played_games']:,} held-out NBA appearances."))
    replay = evaluation.get("scoreboard_benchmark", {})
    if replay.get("matches"):
        items.append(note(f"The score-only benchmark on {replay['matches']} completed ESPN matchups "
                          f"had a Brier score of {replay['brier']:.3f}."))
        if replay.get("leader_brier") is not None:
            items.append(note(f"Same-match baselines · four-day leader {replay['leader_brier']:.3f} "
                              f"· 50/50 forecast {replay['even_brier']:.3f}."))
    items.append(note("Historical opponent rosters and injuries are insufficient to calibrate the full win model."))
    return details("Historical matchup evaluation", *items)


def matchup(data, query):
    report = data["matchup"]
    if not report:
        return [note("Refresh to retrieve the ESPN score and compare simulated matchup strategies.", "info")]
    current = report["current"]
    plans = current["plans"]
    best = plans[current["strategy"]]
    odds = best["matchup"]
    blocks = []
    if _aged(data["matchup_stale"], report) or _expired(best):
        blocks.append(note("The scoring day, inputs or move deadlines may have changed. Refresh before using these odds.", "warning"))
    blocks.append(panel(f"Matchup {current['matchup']} · {current['opponent']}",
                        metrics(card("ESPN score", f"{current['own_banked']:g}–{current['opponent_banked']:g}"),
                                card("Projected win chance", f"{odds['win']:.1%}", f"{odds['win_gain_pp']:+.1f} pp vs hold"),
                                card("Projected final", f"{odds['own_mean']:.0f}–{odds['opponent_mean']:.0f}")),
                        note(f"Through {current['end_date']} (NBA scoring date) · Updated {local_time(report['generated_at'])}")))
    if current["partial_games"]:
        blocks.append(note(f"{current['partial_games']} NBA games in progress. Remaining points for "
                           f"{current['partial_starters']} locked starters use the live game clock."))
    blocks.append(details("Score ranges and opponent scenarios", table([
        {"Score": label, **dict(zip(("10th percentile", "Median", "90th percentile"), odds[key]))}
        for label, key in (("Your final score", "own_range"), ("Opponent final score", "opponent_range"),
                           ("Final margin", "margin_range"))]),
        note(f"Loss {odds['loss']:.1%} · Tie {odds['tie']:.1%}"),
        note(f"Win chance with a top-quartile opponent result {odds['win_if_opponent_high']:.1%} · "
             f"Bottom quartile {odds['win_if_opponent_low']:.1%} · "
             f"Opponent scores 15 extra points {odds['win_if_opponent_adds_15_points']:.1%}")))
    blocks.append(panel("Win probability by strategy", table([{
        "Strategy": plan["label"], "Adds": plan["acquisitions"], "Win chance": plan["matchup"]["win"],
        "Win gain vs hold (pp)": round(plan["matchup"]["win_gain_pp"], 1),
        "Expected final points": round(plan["matchup"]["own_mean"], 1),
    } for plan in plans.values()], percents=("Win chance",)),
        note(f"Win optimizer {current['solver_status']} · {current['reporting_draws']:,} reporting scenarios")))
    scenario = select(query, "plan", "Matchup scenario", {key: value["label"] for key, value in plans.items()},
                      current["strategy"])
    plan = plans[scenario["value"]]
    blocks.append(panel("Matchup by scoring day", filters(query, scenario, anchor="daily-plan"), table([{
        "NBA scoring date": row["date"], "Moves": _moves(row), "Deadline (Berlin)": _deadline(row),
        "Your projected starter points": row["points"], "Opponent projected starter points": rival["points"],
        "Opponent unused slots": rival["open_scoring_slots"],
        "Opponent starts below 75% play estimate": rival["at_risk_starts"],
        "Opponent NBA games": ", ".join(rival["scheduled_games"]),
    } for row, rival in zip(plan["days"], current["schedule"])]),
        *(note(f"{item['date']} · Opponent has {item['open_scoring_slots']} unused slots and the preferred plan "
               f"projects {item['projected_owner_edge']:+.1f} points on the day.")
          for item in current["opportunities"][:2]),
        *(note(f"{item['date']} · Opponent projects {abs(item['projected_owner_edge']):.1f} more starter points.")
          for item in current["difficult_days"][:2]), *(note(risk) for risk in plan["risks"]), anchor="daily-plan"))
    blocks.append(_opponent(current))
    blocks.append(note("Opponent projections assume eligible lineup choices from the current roster."))
    if upcoming := report.get("upcoming"):
        preview = upcoming.get("forecast")
        blocks.append(panel(f"Next · {upcoming['opponent']}",
                            note(f"Matchup {upcoming['matchup']} · {upcoming['start_date']} to {upcoming['end_date']}"),
                            note(f"With current rosters · {preview['win']:.1%} win chance · "
                                 f"projected final {preview['own_mean']:.0f}–{preview['opponent_mean']:.0f}"
                                 if preview else "The daily forecast covers only part of this matchup."),
                            table([{
                                "NBA scoring date": row["date"], "Opponent projected starts": row["usable_starts"],
                                "Opponent projected points": row["points"], "Opponent unused slots": row["open_scoring_slots"],
                                "Opponent NBA games": ", ".join(row["scheduled_games"]),
                            } for row in upcoming["schedule"]]) if upcoming["schedule"] else None,
                            _opponent(upcoming)))
    else:
        blocks.append(note(report.get("upcoming_issue") or "ESPN has no upcoming opponent published for this team."))
    blocks.append(_matchup_evaluation(report))
    return blocks


def _playoff_schedule(report, query):
    schedule = report["schedule"]
    options = ["All rounds", *(row["name"] for row in report["calendar"]["rounds"])]
    round_filter = select(query, "round", "Playoff round", options)
    period = round_filter["value"]
    rows = []
    for team in schedule["teams"]:
        chosen = next((row for row in team["rounds"] if row["name"] == period), None)
        rows.append({
            "NBA team": team["team"], "NBA remaining": team["nba_remaining"],
            "Through fantasy final": team["fantasy_remaining"],
            "Playoff games": chosen["games"] if chosen else team["playoff_games"],
            "Light-slate games": chosen["light_games"] if chosen else team["light_playoff_games"],
            "Back-to-backs": chosen["back_to_backs"] if chosen else team["playoff_back_to_backs"],
            "Overall playoff grade": team["grade"],
        })
    rows.sort(key=lambda row: (row["Playoff games"], row["Light-slate games"]), reverse=True)
    return panel("NBA playoff schedules", filters(query, round_filter, anchor="playoff-schedule"), table(rows),
                 note(f"A light slate has at most {schedule['light_slate_threshold']} scheduled NBA games. "
                      "Grades compare games plus half a point per light-slate game. "
                      f"The latest published NBA game date is {schedule['nba_end']}."),
                 anchor="playoff-schedule")


def season(data, query):
    report = data["trades"]
    calendar = report.get("calendar")
    if not calendar:
        return [note("Refresh to build rest-of-season projections and verify your ESPN playoff calendar.", "info")]
    blocks = []
    if _aged(data["trades_stale"], report):
        blocks.append(note("These projections use an older roster or NBA schedule.", "warning"))
    blocks.append(note(f"Updated {local_time(report['generated_at'])} · NBA scoring dates"))
    if deadline := report["rules"].get("deadline"):
        blocks.append(note(f"ESPN trade deadline {local_time(deadline)}"))
    if calendar["rounds"]:
        blocks.append(panel("Fantasy playoff calendar", table([{
            "Round": window["name"], "ESPN matchup": window["matchup_period"],
            "ESPN weeks": ", ".join(map(str, window["espn_weeks"])),
            "Starts": window["start"], "Ends": window["end"],
        } for window in calendar["rounds"]]),
            note(f"ESPN has yet to seed the {calendar['playoff_teams']}-team championship. "
                 "Playoff figures assume qualification." if not calendar["bracket_seeded"] else "")))
    elif calendar["playoff_issue"]:
        blocks.append(note(calendar["playoff_issue"], "warning"))
    strategy = report["season_strategy"]
    baseline = strategy["baseline"]
    blocks.append(panel("Projected usable roster points", metrics(
        card("Fantasy season remaining", f"{baseline['season']:,.1f}"),
        card("Remaining usable starts", f"{baseline['season_starts']:,}"),
        *(card(name, f"{row['points']:,.1f}", f"{row['starts']} starts")
          for name, row in baseline["rounds"].items()))))
    player_map = report["players"]
    roster = [player_map[str(pid)] for pid in report["teams"][str(report["own_team_id"])]["roster"]]
    blocks.append(details("Individual rest-of-season projections", table([{
        "Player": p["name"], "NBA remaining games": p["season_games"],
        "NBA season points": p["season_points"], "NBA stress": p["season_stress"],
        "NBA upside": p["season_upside"], "Fantasy season points": p["fantasy_points"],
        **p["round_points"], "Coverage": p["forecast_quality"],
    } for p in sorted(roster, key=lambda p: (p["fantasy_points"] is not None, p["fantasy_points"] or 0), reverse=True)]),
        note("Individual totals count all projected games. Team totals above use eligible starters.")))
    if calendar["rounds"]:
        blocks.append(panel("Playoff lineup depth", table([{
            "Lineup slot": name,
            "Currently active players eligible": sum(slot in p["slots"] and p["lineup_slot"] != 13 for p in roster),
            "Open slots on playoff slate days": baseline["playoff_open_slots"].get(name, 0),
        } for slot, cap in report["rules"]["starters"].items()
            for name in (SLOT_NAMES[int(slot)],) if cap])))
    blocks.append(panel("Priority holds", table([{
        "Priority hold": row["player"], "ESPN injury": row["injury"],
        "Remaining lineup points lost if released": row["remaining_lineup_value"],
        "Playoff lineup points lost if released": row["playoff_lineup_value"], **row["round_lineup_value"],
    } for row in strategy["holds"]])))
    priorities = {"balanced": "Balanced", "short": "Next 14 days", "season": "Fantasy season", "playoffs": "Playoffs"}
    order = select(query, "rank", "Rank scenarios by", priorities)
    key = order["value"]
    targets = strategy["targets"]
    if key != "balanced":
        targets = sorted(targets, key=lambda row: -row["gain"][key])
    blocks.append(panel("Season acquisition scenarios", filters(query, order, anchor="season-acquisitions"), table([{
        "Acquire": player_map[str(row["add"])]["name"],
        "Release": player_map[str(row["drop"])]["name"] if row["drop"] is not None else "Open roster slot",
        "14d gain": row["gain"]["short"], "Season gain": row["gain"]["season"],
        "Playoff gain": row["gain"]["playoffs"], **row["round_gain"],
    } for row in targets], empty="No shortlisted replacement improved the remaining season or playoffs."),
        note(f"Compared {strategy['plans_evaluated']} individual roster changes."), anchor="season-acquisitions"))
    if strategy["trade_targets"]:
        blocks.append(panel("Season trade scenarios", table([{
            "Trade partner": row["team"],
            "Send": ", ".join(player_map[str(pid)]["name"] for pid in row["sends"]),
            "Receive": ", ".join(player_map[str(pid)]["name"] for pid in row["receives"]),
            "Your 14d gain": row["gain"]["short"], "Your season gain": row["gain"]["season"],
            "Your playoff gain": row["gain"]["playoffs"],
            "Their playoff gain": row["other_gain"]["playoffs"],
        } for row in strategy["trade_targets"]])))
    blocks.append(_playoff_schedule(report, query))
    return blocks
