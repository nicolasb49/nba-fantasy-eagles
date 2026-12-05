"""Generate read-only ESPN trade valuations and candidate packages."""
import argparse
from contextlib import closing
import csv
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3

from foundation.http import FANTASY, SourceError, fantasy_cookie, fetch
from foundation.league import healthy_on_ir, primary_position_caps
from season_strategy.calendar import resolve_calendar
from season_strategy.roster import build_strategy
from season_strategy.schedule import analyze_schedule
from streaming.__main__ import read_inputs, write_report
from streaming.espn import NBA_TIME
from streaming.planner import SLOT_NAMES
from forecast.opportunity import SEVERITY, status_key
from .analyzer import Analyzer
from .valuation import History, LONG, SHORT, player_projection, replacement_values


def _rules(settings, now):
    trade = settings["tradeSettings"]
    roster = settings["rosterSettings"]
    scoring = settings["scoringSettings"]
    configured = {int(slot): count for slot, count in roster["lineupSlotCounts"].items() if count > 0}
    starters = {slot: cap for slot, cap in configured.items() if slot in SLOT_NAMES}
    if (scoring["scoringType"] != "H2H_POINTS" or roster.get("lineupSlotStatLimits")
            or not starters or set(configured) - {*SLOT_NAMES, 12, 13}):
        raise SourceError("Trade analysis requires supported head-to-head points and NBA lineup slots")
    deadline = datetime.fromtimestamp(trade["deadlineDate"] / 1000, timezone.utc) if trade["deadlineDate"] else None
    hours = int(trade["revisionHours"])
    return {
        "starters": starters, "active_capacity": sum(starters.values()) + configured.get(12, 0),
        "position_caps": primary_position_caps(roster),
        "review_hours": hours, "deadline": deadline.isoformat() if deadline else None,
        "deadline_passed": bool(deadline and now >= deadline), "trade_limit": trade["max"],
        "veto_votes_required": trade.get("vetoVotesRequired"), "earliest_effective": (
            now + timedelta(hours=hours)).isoformat(),
    }


def _pool_rows(pool):
    return {p["player_id"]: {
        "player_id": p["player_id"], "name": p["player"], "status": p["status"], "owner": None,
        "lineup_slot": p["slot"], "slots": sorted(p["positions"]), "default_position": p["default_position"],
        "nba_team_id": p["nba_team_id"], "droppable": bool(p["droppable"]),
        "injury_status": p["injury_status"], "locked": bool(p["roster_locked"]), "espn_percent_owned": None,
    } for p in pool}


def roster_data(db_path, snapshot_id, document, pool):
    settings = document["settings"]
    trade_cap = settings["tradeSettings"]["max"]
    season_cap = settings["acquisitionSettings"]["acquisitionLimit"]
    use_undroppables = settings["rosterSettings"].get("isUsingUndroppableList", False)
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        teams_local = {tid: set() for (tid,) in db.execute(
            "SELECT team_id FROM fantasy_teams WHERE snapshot_id=?", (snapshot_id,))}
        for tid, pid in db.execute("""
            SELECT team_id, player_id FROM fantasy_roster_entries WHERE snapshot_id=?
        """, (snapshot_id,)):
            teams_local[tid].add(pid)

    teams = {}
    players = _pool_rows(pool)
    if {t["id"] for t in document["teams"]} != teams_local.keys():
        raise SourceError("ESPN's league directory has changed. Refresh league and forecasts")
    for team in document["teams"]:
        tid = team["id"]
        entries = team["roster"]["entries"]
        ids = [int(entry["playerId"]) for entry in entries]
        if set(ids) != teams_local[tid] or len(ids) != len(set(ids)):
            raise SourceError("An ESPN fantasy roster changed after the local forecast. Refresh to continue")
        counters = team["transactionCounter"]
        ir_blocked = any(healthy_on_ir(entry["lineupSlotId"],
                                      entry["playerPoolEntry"]["player"].get("injuryStatus"))
                         for entry in entries)
        teams[tid] = {
            "id": tid, "name": team.get("name") or f"Team {tid}", "roster": ids,
            "locked": bool(team["isTransactionLocked"]),
            "at_trade_limit": trade_cap >= 0 and counters["trades"] >= trade_cap,
            "season_adds_possible": not ir_blocked and (season_cap < 0 or counters["acquisitions"] < season_cap),
        }
        for entry in entries:
            pool_entry = entry["playerPoolEntry"]
            p = pool_entry["player"]
            pid = int(entry["playerId"])
            if pid in players and players[pid]["owner"] is not None:
                raise SourceError("ESPN lists a player on multiple fantasy rosters")
            players[pid] = {
                "player_id": pid, "name": p["fullName"], "owner": tid, "status": "ROSTER",
                "lineup_slot": entry["lineupSlotId"], "slots": sorted(p["eligibleSlots"]),
                "default_position": p.get("defaultPositionId"), "nba_team_id": p.get("proTeamId"),
                "droppable": not use_undroppables or bool(p.get("droppable")),
                "injury_status": p.get("injuryStatus"),
                "locked": bool(pool_entry.get("tradeLocked") or entry.get("pendingTransactionIds")),
                "espn_percent_owned": p.get("ownership", {}).get("percentOwned"),
            }
    return teams, players


def _confirmed_reports(forecasts):
    watch = forecasts / "injury_watch.csv"
    if not watch.is_file():
        return {}
    with watch.open(newline="") as stream:
        return {int(row["player_id"]): row["status"] for row in csv.DictReader(stream)
                if row["source"] == "ESPN injury feed"
                and row["availability_evidence"] in ("", "ESPN injury feed")
                and SEVERITY.get(status_key(row["status"]), 1.) < 1}


def generate(args):
    started = datetime.now(NBA_TIME)
    endpoint = f"{FANTASY}/seasons/{args.season}/segments/0/leagues/{args.league_id}"
    headers = fantasy_cookie()
    document = fetch(endpoint + "?view=mSettings&view=mRoster&view=mTeam&view=mStatus", headers)
    now = datetime.now(NBA_TIME)
    if now.date() != started.date():
        raise SourceError("The scoring day changed while fetching ESPN trade inputs")
    snapshot, pool, _, events, _, forecast_at = read_inputs(args, now.date())
    if (document["id"] != args.league_id or document["seasonId"] != args.season
            or document["scoringPeriodId"] != snapshot["period"]):
        raise SourceError("Refresh forecasts to match the current ESPN scoring period")
    settings = document["settings"]
    rules = _rules(settings, now)
    teams, players = roster_data(args.db, snapshot["id"], document, pool)
    history = History(args.db, args.season, settings["scoringSettings"])
    calendar = resolve_calendar(document, now, headers)
    schedule = analyze_schedule(history, calendar, now.date(), now)
    by_game = history.games.set_index("game_id")
    daily = {(int(row["player_id"]), int(row["game_id"])):
             (float(row["points"]), float(row["play_probability"]))
             for row in events if int(row["game_id"]) in by_game.index
             and row["tipoff"] == by_game.loc[int(row["game_id"]), "tipoff"]
             and players.get(int(row["player_id"]), {}).get("nba_team_id") == int(row["nba_team_id"])}
    statuses = _confirmed_reports(args.forecasts)
    for pid, row in players.items():
        if pid in statuses:
            p = SEVERITY.get(status_key(row["injury_status"]), 1.)
            if SEVERITY[status_key(statuses[pid])] < p:
                row["injury_status"] = statuses[pid]
    earliest = datetime.fromisoformat(rules["earliest_effective"])
    players = {pid: player_projection(row, history, now.date(), earliest, daily, now, calendar)
               for pid, row in players.items()}
    grades = {t["team_id"]: t["grade"] for t in schedule["teams"]}
    for player in players.values():
        player["playoff_schedule_grade"] = grades.get(player["nba_team_id"], "Unavailable")
    overall, replacements = replacement_values(players)
    days = (datetime.fromisoformat(calendar["fantasy_end"]).date() - now.date()).days + 1
    report = {
        "generated_at": now.isoformat(), "forecast_at": forecast_at, "league_snapshot_id": snapshot["id"],
        "league_id": args.league_id, "own_team_id": args.team_id,
        "rules": rules, "teams": teams, "players": players,
        "window": {"dates": [(now.date() + timedelta(days=i)).isoformat() for i in range(days)],
                   "short_days": SHORT, "long_days": LONG, "fantasy_end": calendar["fantasy_end"],
                   "rounds": calendar["rounds"], "slate_days": list(schedule["slates"])},
        "calendar": calendar, "schedule": schedule,
        "replacement": {"overall": overall, "by_position": replacements},
        "trades_executed": False,
    }
    analyzer = Analyzer(report)
    report["projection_count"] = sum(p["forecast_quality"] != "No projection" for p in players.values())
    report["suggestions"], report["packages_evaluated"] = analyzer.suggest(args.team_id)
    report["roster_valuations"] = {tid: analyzer.lineup(analyzer.active(tid), analyzer.reserve(tid))
                                  for tid in teams}
    report["season_strategy"] = build_strategy(report, analyzer)
    report["evaluation"] = history.backtest()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("data/fantasy.sqlite"))
    parser.add_argument("--forecasts", type=Path, default=Path("data/forecasts"))
    parser.add_argument("--out", type=Path, default=Path("data/trades.json"))
    parser.add_argument("--season", type=int, default=2027)
    parser.add_argument("--league-id", type=int, default=1099215579)
    parser.add_argument("--team-id", type=int, default=5)
    args = parser.parse_args()
    try:
        report = generate(args)
        write_report(report, args.out)
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as exc:
        parser.error(str(exc))
    print(f"Estimated values for {report['projection_count']} of {len(report['players'])} cataloged ESPN players "
          f"across {len(report['teams'])} teams. "
          f"Evaluated {report['packages_evaluated']} packages and saved "
          f"{len(report['suggestions'])} proposals to {args.out}.")


if __name__ == "__main__":
    main()
