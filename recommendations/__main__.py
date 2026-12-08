"""Generate advisory roster recommendations. Run with python -m recommendations."""
import argparse
from collections import Counter
from contextlib import closing
import csv
from datetime import datetime
import json
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

from foundation.league import healthy_on_ir, primary_position_caps
from season_strategy.io import valuations_for_snapshot
from .absence import rank_absence_watch

POSITION_NAMES = {0: "PG", 1: "SG", 2: "SF", 3: "PF", 4: "C", 5: "G", 6: "F"}
HORIZONS = (7, 14)


def _number(row, key, default=0.0):
    value = row.get(key)
    if value in (None, ""):
        return default
    return float(value)


def _flag(row, key):
    return str(row.get(key, "")).lower() in ("1", "true", "yes")


def _is_injured(player):
    row = player["forecasts"].get(14, {})
    if "injury_review" in row:
        return _flag(row, "injury_review")
    status = str(player.get("injury_status") or "").upper()
    report = str(player.get("report") or "").strip()
    return bool(report) or status not in ("", "ACTIVE", "HEALTHY", "NORMAL")


def _positions(player):
    return {POSITION_NAMES[slot] for slot in player["eligible_slots"]
            if slot in POSITION_NAMES}


def _rate(player, horizon):
    row = player["forecasts"].get(horizon)
    if row is None:
        return None
    games = _number(row, "games")
    return _number(row, "forecast") / games if games else 0.0


def _opportunity_note(row):
    label = row.get("opportunity")
    if label == "temporary vacancy":
        drivers = row.get("opportunity_drivers")
        context = f" tied to {drivers}" if drivers else ""
        points = row.get("next_game_opportunity_points_delta")
        games = row.get("opportunity_lift_games")
        supplement = ""
        if points not in (None, "") and games not in (None, ""):
            supplement = (f" Next game {_number(row, 'teammate_minutes_delta'):+.1f} minutes and "
                          f"{float(points):+.1f} fantasy points from teammate changes. "
                          f"Modeled lift in {int(float(games))} scheduled games. "
                          f"Evidence: {row.get('opportunity_confidence') or 'limited'}.")
            if direct := int(_number(row, "pbp_direct_replacements")):
                supplement += f" Play-by-play recorded {direct} direct substitutions for the reported teammates."
        return f"Temporary rotation opportunity{context}.{supplement}"
    if label == "sustainable breakout candidate":
        return "Minutes and offensive involvement increased even with the core rotation available."
    if label == "rotation watch":
        return "Recent minutes and involvement increased. Persistence still needs evidence."
    if label == "return pressure":
        return f"Projected role declines as {row.get('opportunity_drivers') or 'teammates'} return."
    return ""


def _risk(candidate, dropped, gain_7, gain_14):
    risks = []
    row = candidate["forecasts"].get(14, {})
    trend = row.get("trend")
    if trend and trend != "supported rise" and not _flag(row, "emerging_candidate"):
        risks.append(f"candidate trend is {trend}; no supported emerging-role signal")
    for player in (candidate, dropped):
        context = player["forecasts"].get(14, {})
        if context.get("opportunity") in ("temporary vacancy", "return pressure"):
            risks.append(f"{player['player']}: {_opportunity_note(context)}")
    for player in (candidate, dropped):
        row = player["forecasts"].get(14)
        if row and _number(row, "sample") < 10:
            risks.append(f"{player['player']} has fewer than 10 recent games in the model sample")
    if _is_injured(candidate):
        risks.append(f"{candidate['player']} has an injury designation or report")
    for horizon, gain in ((7, gain_7), (14, gain_14)):
        add = candidate["forecasts"].get(horizon)
        drop = dropped["forecasts"].get(horizon)
        if add and drop and gain > 0:
            add_low, drop_high = _number(add, "lower80"), _number(drop, "upper80")
            if add_low <= drop_high:
                risks.append(f"{horizon}-day player intervals overlap; the estimated gain is uncertain")
                break
    if gain_7 > 0 and gain_14 < 0:
        risks.append("the short-term schedule advantage reverses over 14 days")
    if candidate["status"] == "WAIVERS":
        risks.append("The replacement is conditional on the waiver claim clearing.")
    risks.append("the 14-day comparison is not a season-long forecast")
    if len(risks) == 1:
        risks.append("NBA role, availability and schedule can change after this snapshot")
    return risks


def _make_pair(candidate, dropped):
    if candidate["player_id"] == dropped["player_id"]:
        return None
    candidate_positions = _positions(candidate)
    dropped_positions = _positions(dropped)
    overlap = sorted(candidate_positions & dropped_positions)
    if not overlap:
        return None
    candidate_7 = candidate["forecasts"].get(7)
    dropped_7 = dropped["forecasts"].get(7)
    candidate_14 = candidate["forecasts"].get(14)
    dropped_14 = dropped["forecasts"].get(14)
    if not all((candidate_7, dropped_7, candidate_14, dropped_14)):
        return None
    gain_7 = _number(candidate_7, "forecast") - _number(dropped_7, "forecast")
    gain_14 = _number(candidate_14, "forecast") - _number(dropped_14, "forecast")
    if _is_injured(candidate) or _is_injured(dropped):
        return None
    rate_gain = (_rate(candidate, 14) or 0) - (_rate(dropped, 14) or 0)
    temporary = candidate_14.get("opportunity") == "temporary vacancy"
    if temporary and gain_7 < 8:
        return None
    is_long_term = (not temporary and gain_14 > 0 and rate_gain >= 2
                    and _number(candidate_14, "sample") >= 10)
    is_stream = not is_long_term and gain_7 >= 8
    if not is_long_term and not is_stream and gain_14 < 10:
        return None
    kind = "long_term" if is_long_term else "short_term_stream" if is_stream else "mixed_horizon"
    priority = gain_14 + 0.25 * gain_7 if gain_14 > 0 else gain_7
    return {
        "action": "ADD",
        "player": candidate["player"],
        "player_id": candidate["player_id"],
        "availability": candidate["status"],
        "eligible_positions": sorted(candidate_positions),
        "replaces": dropped["player"],
        "drop_player_id": dropped["player_id"],
        "replacement_positions": overlap,
        "type": kind,
        "expected_gain_7d": round(gain_7, 1),
        "expected_gain_14d": round(gain_14, 1),
        "candidate_games_7d": int(_number(candidate_7, "games")),
        "drop_games_7d": int(_number(dropped_7, "games")),
        "candidate_games_14d": int(_number(candidate_14, "games")),
        "drop_games_14d": int(_number(dropped_14, "games")),
        "candidate_14d_points_per_game": round(_rate(candidate, 14) or 0, 1),
        "drop_14d_points_per_game": round(_rate(dropped, 14) or 0, 1),
        "forecast_trend": candidate_14.get("trend"),
        "opportunity": candidate_14.get("opportunity"),
        "opportunity_drivers": candidate_14.get("opportunity_drivers"),
        "emerging_candidate": _flag(candidate_14, "emerging_candidate"),
        "sample_games": int(_number(candidate_14, "sample")),
        "reason": (
            f"Projects {gain_7:+.1f} points over 7 days and {gain_14:+.1f} over 14 days "
            f"versus {dropped['player']} (games scheduled: "
            f"{_number(candidate_7, 'games'):.0f} vs {_number(dropped_7, 'games')} over 7 days, "
            f"{_number(candidate_14, 'games'):.0f} vs {_number(dropped_14, 'games')} over 14); "
            f"both are eligible at {', '.join(overlap)}."
        ),
        "risks": _risk(candidate, dropped, gain_7, gain_14),
        "_priority": priority,
    }


def build_recommendations(roster, available, settings, backtest, snapshot, as_of, season_holds=()):
    """Rank feasible replacement pairs and return supporting hold/watchlist decisions."""
    protected = {row["player_id"]: row for row in season_holds}
    roster_settings = settings.get("rosterSettings", {})
    caps = primary_position_caps(roster_settings)
    counts = Counter(p.get("primary_position") for p in roster if p.get("slot") != 13)
    ir_blocked = any(healthy_on_ir(p.get("slot"), p.get("injury_status")) for p in roster)

    def replacement(candidate, dropped):
        if _flag(candidate["forecasts"].get(14, {}), "confirmed_driver_conflict"):
            return None
        add_position, drop_position = (p.get("primary_position") for p in (candidate, dropped))
        if caps and (None in counts or add_position is None):
            return None
        if any(counts[pos] + (add_position == pos) - (drop_position == pos) > cap
               for pos, cap in caps.items()):
            return None
        return _make_pair(candidate, dropped)

    forecast_roster = [p for p in roster if p["forecasts"].get(14)]
    weaknesses = []
    for player in sorted(forecast_roster, key=lambda p: _number(p["forecasts"][14], "forecast"))[:5]:
        row = player["forecasts"][14]
        weaknesses.append({
            "player": player["player"],
            "player_id": player["player_id"],
            "eligible_positions": sorted(_positions(player)),
            "projected_points_14d": round(_number(row, "forecast"), 1),
            "games_14d": int(_number(row, "games")),
            "injury_status": player.get("injury_status"),
            "injury_report": player.get("report"),
            "sample_games": int(_number(row, "sample")),
            "note": ("Season priority hold despite a lower near-term projection."
                     if player["player_id"] in protected else
                     "Injury-affected forecast; protect pending status/return clarity."
                     if _is_injured(player) else
                     "One of the roster's lowest available 14-day projections."),
        })

    safe_roster = [p for p in roster if not ir_blocked and not _is_injured(p)
                   and p["player_id"] not in protected
                   and not p.get("drop_blocked")
                   and p.get("slot") != 13
                   and all(p["forecasts"].get(h) for h in HORIZONS)]
    pairs_by_candidate = {}
    for candidate in available:
        if _is_injured(candidate) or not all(candidate["forecasts"].get(h) for h in HORIZONS):
            continue
        for dropped in safe_roster:
            pair = replacement(candidate, dropped)
            current = pairs_by_candidate.get(candidate["player_id"])
            if pair and (current is None or pair["_priority"] > current["_priority"]):
                pairs_by_candidate[candidate["player_id"]] = pair
    pairs = sorted(pairs_by_candidate.values(),
                   key=lambda p: (p["_priority"], p["expected_gain_14d"]), reverse=True)[:5]
    ranked_adds = []
    for rank, pair in enumerate(pairs, start=1):
        ranked_adds.append({
            **{key: value for key, value in pair.items() if not key.startswith("_")},
            "rank": rank,
        })
    add = ranked_adds[0] if ranked_adds else None
    ranked_candidate_ids = {pair["player_id"] for pair in ranked_adds}
    ranked_drop_ids = {pair["drop_player_id"] for pair in ranked_adds}

    watchlist = []
    for candidate in available:
        if candidate["player_id"] in ranked_candidate_ids:
            continue
        row = candidate["forecasts"].get(14)
        if not row:
            continue
        best = None
        for dropped in safe_roster:
            pair = replacement(candidate, dropped)
            if pair and (best is None or pair["_priority"] > best["_priority"]):
                best = pair
        if best:
            note = best["reason"]
            if _is_injured(candidate):
                note += " Wait for the injury designation to clear."
            elif best["expected_gain_14d"] <= 0:
                note += " This is schedule-driven and is not a long-term upgrade."
        elif _is_injured(candidate):
            note = "Wait for the injury designation/report to clear before considering an add."
        elif _flag(row, "confirmed_driver_conflict"):
            note = "Verify the conflicting teammate injury designations before using an acquisition."
        else:
            note = "No clean same-position replacement with a positive projected gain yet."
        context = _opportunity_note(row)
        if context:
            note = f"{context} {note}"
        watchlist.append({
            "action": "WATCHLIST",
            "player": candidate["player"],
            "player_id": candidate["player_id"],
            "availability": candidate["status"],
            "eligible_positions": sorted(_positions(candidate)),
            "projected_points_14d": round(_number(row, "forecast"), 1),
            "injury_status": candidate.get("injury_status"),
            "trend": row.get("trend"),
            "opportunity": row.get("opportunity"),
            "opportunity_drivers": row.get("opportunity_drivers"),
            "confirmed_absence_driver": _flag(row, "confirmed_absence_driver"),
            "opportunity_confidence": row.get("opportunity_confidence"),
            "next_game_play_probability": (
                _number(row, "next_game_play_probability")
                if row.get("next_game_play_probability") not in (None, "") else None),
            "emerging_candidate": _flag(row, "emerging_candidate"),
            "reason": note,
        })
    watchlist.sort(key=lambda item: (
        item["emerging_candidate"],
        item["opportunity"] == "sustainable breakout candidate",
        item["confirmed_absence_driver"],
        item["opportunity_confidence"] == "supported",
        item["projected_points_14d"]), reverse=True)
    watchlist = watchlist[:5]

    holds = []
    for player in roster:
        if add and player["player_id"] == add["drop_player_id"]:
            continue
        row = player["forecasts"].get(14)
        if player["player_id"] in protected:
            later = protected[player["player_id"]]
            if "remaining_lineup_value" in later:
                reason = (f"Hold for the season: removing this player loses "
                          f"{later['remaining_lineup_value']:.1f} projected usable lineup points.")
            else:
                reason = "The prior season valuation for this roster protects this player. Refresh for new season estimates."
        elif player.get("drop_blocked") or player.get("slot") == 13:
            reason = "Hold: ESPN roster status, an IR slot or missing transaction data blocks a verified drop."
        elif _is_injured(player):
            reason = "Hold: injury status can suppress the near-term projection; reassess when clarified."
            if row and row.get("next_game_play_probability") not in (None, ""):
                reason += f" Estimated next-game play probability: {_number(row, 'next_game_play_probability'):.0%}."
        elif player["player_id"] in ranked_drop_ids:
            reason = "Hold by default; only consider this player as a drop in a lower-ranked alternative."
        elif not row:
            reason = "Hold: no current projection is available; do not drop on missing data alone."
        else:
            reason = "Hold: no higher-confidence, same-position add/drop upgrade was selected."
        holds.append({
            "action": "HOLD",
            "player": player["player"],
            "player_id": player["player_id"],
            "eligible_positions": sorted(_positions(player)),
            "projected_points_14d": round(_number(row, "forecast"), 1) if row else None,
            "injury_status": player.get("injury_status"),
            "availability_evidence": row.get("availability_evidence") if row else None,
            "reason": reason,
        })

    acquisition = settings.get("acquisitionSettings", {})
    lineup_slots = roster_settings.get("lineupSlotCounts", {})
    constraints = {
        "acquisition_type": acquisition.get("acquisitionType"),
        "acquisition_limit": acquisition.get("acquisitionLimit"),
        "matchup_acquisition_limit_raw": acquisition.get("matchupAcquisitionLimit"),
        "matchup_limit_per_scoring_period": acquisition.get("matchupLimitPerScoringPeriod"),
        "waiver_process_days": acquisition.get("waiverProcessDays", []),
        "waiver_process_hour": acquisition.get("waiverProcessHour"),
        "waiver_hours": acquisition.get("waiverHours"),
        "acquisition_budget_enabled": acquisition.get("isUsingAcquisitionBudget"),
        "lineup_locktime_type": roster_settings.get("lineupLocktimeType"),
        "roster_locktime_type": roster_settings.get("rosterLocktimeType"),
        "roster_size": len(roster),
        "lineup_slots": {str(k): int(v) for k, v in lineup_slots.items() if int(v) > 0},
        "position_limits_raw": roster_settings.get("positionLimits", {}),
        "acquisition_blocked_by_ir": ir_blocked,
        "note": ("Resolve the healthy player in IR on ESPN before adding." if ir_blocked else
                 "Streaming verifies live signing capacity and applies lineup constraints."),
    }

    historical = {}
    for horizon in HORIZONS:
        metrics = backtest.get(str(horizon), {})
        models = {item["model"]: item for item in metrics.get("models", [])}
        selected = metrics.get("selected")
        trend = metrics.get("trend_check", {})
        historical[str(horizon)] = {
            "selected_model": selected,
            "test_rows": metrics.get("test_rows"),
            "test_origins": metrics.get("test_origins"),
            "selected_model_mae_points": models.get(selected, {}).get("mae"),
            "supported_rise_future_gain_rate": trend.get("supported rise", {}).get("future_gain_rate"),
            "supported_rise_rows": trend.get("supported rise", {}).get("rows"),
            "unconfirmed_rise_future_gain_rate": trend.get("unconfirmed rise", {}).get("future_gain_rate"),
            "unconfirmed_rise_rows": trend.get("unconfirmed rise", {}).get("rows"),
        }

    return {
        "as_of_date": as_of,
        "league": {"league_id": snapshot["league_id"], "team_id": snapshot["team_id"],
                   "season": snapshot["season"], "scoring_period": snapshot["period"],
                   "snapshot_observed_at": snapshot["observed_at"]},
        "summary": {
            "weaknesses": weaknesses,
            "recommendations": [add] if add else [],
            "ranked_adds": ranked_adds,
            "drops": ([{"action": "DROP", "player": add["replaces"],
                        "player_id": add["drop_player_id"],
                        "reason": f"Pair with the recommended add; projected net gain is "
                                  f"{add['expected_gain_14d']:+.1f} points over 14 days."}]
                      if add else []),
            "holds": holds,
            "watchlist": watchlist,
            "absence_watch": rank_absence_watch(available, pairs_by_candidate, _is_injured, ir_blocked),
        },
        "league_constraints": constraints,
        "valuation_method": ("Undervalued means a positive model-projected replacement gain versus "
                             "the roster player, not a market-price or ownership estimate; those "
                             "historical/current values are not stored."),
        "historical_backtest": {
            "forecast_and_trend_evidence": historical,
            "transaction_level_backtest_available": False,
            "limitation": ("Historical league-pool, roster, eligibility and transaction snapshots "
                           "are unavailable; model and trend backtests are evidence about forecasts, "
                           "not a replay of add/drop decisions."),
        },
        "transactions_executed": False,
    }


def _read_forecasts(path, expected_date):
    indexed = {}
    with path.open(newline="") as stream:
        for row in csv.DictReader(stream):
            if row.get("as_of_date") != expected_date:
                raise ValueError(f"Forecasts are not current for {expected_date}; run python -m forecast")
            pid, horizon = int(row["player_id"]), int(row["horizon"])
            indexed.setdefault(pid, {})[horizon] = row
    return indexed


def _players(rows, forecasts, settings):
    result = []
    for row in rows:
        pid = row["player_id"]
        blocked = row["meta_player_id"] is None or bool(row["roster_locked"]) or bool(row["lineup_locked"])
        if settings.get("isUsingUndroppableList", True) and row["droppable"] != 1:
            blocked = True
        result.append({
            "player_id": pid,
            "player": row["player"],
            "status": row["status"],
            "slot": row["slot"],
            "eligible_slots": json.loads(row["positions_json"] or "[]"),
            "injury_status": row["injury_status"],
            "primary_position": row["default_position"],
            "drop_blocked": blocked,
            "report": forecasts.get(pid, {}).get(14, {}).get("report", ""),
            "forecasts": forecasts.get(pid, {}),
        })
    return result


def _load(args, as_of):
    forecast_path = args.forecasts / "players.csv"
    report_path = args.forecasts / "evaluation.json"
    if not forecast_path.is_file() or not report_path.is_file():
        raise FileNotFoundError("Run python -m forecast first to create players.csv and evaluation.json")
    forecasts = _read_forecasts(forecast_path, as_of)
    with closing(sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        snap = db.execute("""
            SELECT id, observed_at, league_id, team_id, season, period, settings_json
            FROM league_snapshots
            WHERE league_id=? AND team_id=? AND season=?
            ORDER BY observed_at DESC, id DESC LIMIT 1
            """, (args.league_id, args.team_id, args.season)).fetchone()
        if snap is None:
            raise ValueError("No matching league snapshot; run python -m foundation league")
        metadata = db.execute("""
            SELECT 1 FROM sqlite_master WHERE type='table' AND name='fantasy_stream_players'
        """).fetchone()
        if metadata:
            rows = db.execute("""
                SELECT p.*, s.player_id AS meta_player_id, s.default_position, s.droppable,
                       s.roster_locked, s.lineup_locked
                FROM fantasy_players p LEFT JOIN fantasy_stream_players s USING (snapshot_id, player_id)
                WHERE p.snapshot_id=? ORDER BY p.status, p.player
            """, (snap["id"],)).fetchall()
        else:
            rows = db.execute("""
                SELECT p.*, NULL AS meta_player_id, NULL AS default_position, NULL AS droppable,
                       NULL AS roster_locked, NULL AS lineup_locked
                FROM fantasy_players p WHERE p.snapshot_id=? ORDER BY p.status, p.player
            """, (snap["id"],)).fetchall()
    settings = json.loads(snap["settings_json"])
    players = _players(rows, forecasts, settings.get("rosterSettings", {}))
    roster = [p for p in players if p["status"] == "ROSTER"]
    available = [p for p in players if p["status"] in ("FREEAGENT", "WAIVERS")]
    backtest = json.loads(report_path.read_text())
    first_forecast = next((row for horizons in forecasts.values() for row in horizons.values()), {})
    stamp = first_forecast.get("forecast_at")
    if not stamp or any(row.get("forecast_at") != stamp
                        or row.get("league_snapshot_id") != str(snap["id"])
                        for horizons in forecasts.values() for row in horizons.values()):
        raise ValueError("Forecasts must match the latest league snapshot; regenerate forecasts first")
    if "forecast_at" in backtest and (backtest["forecast_at"], backtest["league_snapshot_id"]) != (stamp, snap["id"]):
        raise ValueError("Forecast rows and evaluation came from different runs")
    current = datetime.fromisoformat(stamp)
    if current.tzinfo is None:
        raise ValueError("The forecast timestamp requires a timezone")
    valuations = valuations_for_snapshot(getattr(args, "valuations", None), snap["id"], args.team_id)
    forecast_plan = {}
    season_holds = []
    if valuations:
        earlier = valuations.get("forecast_at")
        if earlier == stamp:
            forecast_plan = valuations["season_strategy"]
            season_holds = forecast_plan["holds"]
        elif earlier:
            try:
                old = datetime.fromisoformat(earlier)
            except (TypeError, ValueError):
                old = None
            nba_time = ZoneInfo("America/New_York")
            if old and old.tzinfo and old <= current and old.astimezone(nba_time).date().isoformat() == as_of:
                # Preserve conservative roster protections without attaching superseded estimates.
                season_holds = [{"player_id": row["player_id"]}
                                for row in valuations["season_strategy"]["holds"]]
    report = build_recommendations(
        roster, available, settings, backtest,
        {"league_id": snap["league_id"], "team_id": snap["team_id"],
         "season": snap["season"], "period": snap["period"],
         "observed_at": snap["observed_at"]}, as_of, season_holds)
    report.update(forecast_at=stamp, league_snapshot_id=snap["id"],
                  generated_at=datetime.now(ZoneInfo("UTC")).isoformat())
    if forecast_plan:
        players_by_id = valuations["players"]
        targets = [{"player": players_by_id[str(row["add"])]["name"],
                    "replaces": players_by_id[str(row["drop"])]["name"] if row["drop"] else None,
                    "gain": row["gain"]} for row in forecast_plan["targets"]]
        report["season_strategy"] = {"holds": forecast_plan["holds"], "acquisition_targets": targets,
                                     "playoff_rounds": valuations["window"]["rounds"]}
        from season_strategy.roster import annotate_add_drop
        annotate_add_drop(report, valuations)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("data/fantasy.sqlite"))
    parser.add_argument("--forecasts", type=Path, default=Path("data/forecasts"))
    parser.add_argument("--out", type=Path, default=Path("data/recommendations.json"))
    parser.add_argument("--valuations", type=Path, default=Path("data/trades.json"))
    parser.add_argument("--league-id", type=int, default=1099215579)
    parser.add_argument("--team-id", type=int, default=5)
    parser.add_argument("--season", type=int, default=2027)
    args = parser.parse_args()
    as_of = datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    try:
        report = _load(args, as_of)
    except (OSError, sqlite3.Error, ValueError, KeyError) as exc:
        parser.error(str(exc))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n")
    print(f"Advisory recommendations for {report['league']['league_id']} team "
          f"{report['league']['team_id']} as of {as_of} (no transactions executed).")
    summary = report["summary"]
    if summary["recommendations"]:
        item = summary["recommendations"][0]
        print(f"ADD {item['player']} ({item['availability']}) / DROP {item['replaces']} "
              f"[{item['type']}]: {item['expected_gain_7d']:+.1f} pts/7d, "
              f"{item['expected_gain_14d']:+.1f} pts/14d.")
    else:
        print("No add/drop pair clears the projected-benefit and roster-fit checks.")
    print(f"Report: {args.out}")


if __name__ == "__main__":
    main()
