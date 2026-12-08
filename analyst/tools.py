"""Read application evidence and delegate hypotheticals to the existing planners."""
from dataclasses import replace
from contextlib import closing
from datetime import date, datetime, timedelta
from functools import cached_property
import json
from pathlib import Path
import sqlite3
from time import monotonic
from types import SimpleNamespace
import unicodedata
from zoneinfo import ZoneInfo

import pandas as pd

from dashboard import LINEUP_SLOTS, current_roster_decision, inputs_stale, player_history
from forecast.injury_board import filter_injuries, injury_index
from forecast.rotation_analytics import Archive, SITUATIONS, substitution_counts, summarize
from forecast.rotations import rotation_profile
from foundation.http import SourceError, fetch
from recommendations.decision import decision_lines
from recommendations.absence import watch_actions
from streaming.__main__ import load_problem
from streaming.espn import NBA_TIME, acquisition_budget
from streaming.optimizer import optimize
from streaming.planner import public_plan
from trades.analyzer import Analyzer, TradeError

from .chat import Finding, Tool, ToolError


BERLIN = ZoneInfo("Europe/Berlin")


def local_time(stamp):
    return datetime.fromisoformat(stamp).astimezone(BERLIN).strftime("%d %b %Y, %H:%M %Z")


def string(enum=None):
    return {"type": "string", "maxLength": 80, **({"enum": list(enum)} if enum else {})}


def names(minimum=0):
    return {"type": "array", "items": string(), "minItems": minimum, "maxItems": 3}


def registry(evidence):
    tools = (
        Tool("get_team", "Read my current ESPN roster, roles and injuries.", {}, (), evidence.team),
        Tool("get_players", "Look up up to three NBA players by name. The injury view includes next-game play "
             "probabilities. The forecast view includes 7/14-day projections and the next-game-missed scenario. "
             "Other views cover trade valuation and recent observed game results.",
             {"players": names(1), "view": string(("forecast", "injury", "history", "valuation", "all")),
              "horizon": string(("7", "14", "both"))}, ("players",), evidence.players),
        Tool("get_rotation", "Read box-score-validated NBA lineup intervals, substitutions, closing and garbage-time "
             "minutes, and with/without an optional specific teammate.",
             {"player": string(), "teammate": string()}, ("player",), evidence.rotation),
        Tool("get_team_rotation", "Analyze validated NBA team rotations by ESPN NBA team abbreviation, date range "
             "(YYYY-MM-DD), game ID or game situation.",
             {"team": string(), "start": string(), "end": string(), "situation": string(tuple(SITUATIONS)),
              "game_id": {"type": "integer", "minimum": 1, "maximum": 9_999_999_999}}, ("team",), evidence.team_rotation),
        Tool("get_injury_report", "Read the current dashboard injury board by ownership scope and evidence status.",
             {"scope": string(("mine", "league", "available", "all")),
              "status": string(("all", "confirmed", "uncertain", "conflict", "outdated"))}, (), evidence.injury_report),
        Tool("get_absence_watch", "List available replacements benefiting from confirmed teammate injuries, including "
             "their Add, Hold or Watch decision, projected minutes and points, and historical evidence.",
             {"player": string(), "action": string(("all", "add", "hold", "watch"))}, (), evidence.absence_watch),
        Tool("get_advice", "Read the next roster move, protected holds or general watchlist.",
             {"view": string(("adds", "holds", "watchlist")), "player": string()}, (), evidence.advice),
        Tool("get_strategy", "Read the existing streaming, matchup, trade, playoff or calibration report.",
             {"report": string(("streaming", "matchup", "trades", "playoffs", "calibration")),
              "nba_team": string()}, ("report",), evidence.strategy),
        Tool("simulate_streaming", "Re-run the lineup optimizer within the live ESPN acquisition budget. "
             "Use max_adds for a budget, timing wait to skip today, keep for roster protections, "
             "exclude for unavailable free agents, target for a required add, and waivers only if requested.",
             {"max_adds": {"type": "integer", "minimum": 0, "maximum": 10},
              "timing": string(("optional", "now", "wait")), "keep": names(), "exclude": names(),
              "target": string(), "waivers": {"type": "boolean"}}, (), evidence.streaming),
        Tool("simulate_trade", "Analyze a hypothetical trade from my team with the two-sided trade analyzer. "
             "Specify players I send and receive. The app supplies lineups, gains and stress scenarios.",
             {"send": names(1), "receive": names(1)}, ("send", "receive"), evidence.trade),
    )
    return {tool.name: tool for tool in tools}


def normalize(name):
    name = unicodedata.normalize("NFKD", str(name).casefold())
    return "".join(char for char in name if char.isalnum())


def resolve(name, catalog, label="player"):
    key = normalize(name)
    exact = [identifier for identifier, known in catalog.items() if key == normalize(known)]
    candidates = exact or [identifier for identifier, known in catalog.items() if key and key in normalize(known)]
    if len(candidates) == 1:
        return candidates[0]
    if candidates:
        options = ", ".join(sorted(catalog[identifier] for identifier in candidates)[:6])
        raise ToolError(f"Which {label} did you mean? Matching names: {options}.")
    raise ToolError(f"No matching {label} was found in the selected app data. Try the full name.")


def seen(value):
    return value is not None and pd.notna(value) and str(value) != ""


def num(value, fmt=".1f"):
    return format(float(value), fmt) if seen(value) else "unavailable"


def records(frame):
    return frame.to_dict("records") if frame is not None else []


def point_deltas(gains, window, include_playoffs=True):
    labels = [("short", f"{window['short_days']}-day"), ("long", f"{window['long_days']}-day"),
              ("season", "remaining fantasy season")]
    if include_playoffs:
        labels.append(("playoffs", "playoffs"))
    return ", ".join(f"{label} {num(gains[key], '+.1f')}" for key, label in labels if key in gains)


def plan_moves(plan):
    return [
        f"{day['date']}: {action['action']} {action['player']}"
        + (f" for {action['drop']}" if action["drop"] else "")
        + (f" (deadline {local_time(day['before'])})" if day["moves_open"] else "")
        for day in plan["days"] for action in day["actions"]
    ]


class Evidence:
    def __init__(self, data, db_path, forecast_dir, *, now=None):
        self.data = data
        self.snapshot = data["snapshot"]
        self.db_path = Path(db_path)
        self.forecast_dir = Path(forecast_dir)
        self.now = now or datetime.now(NBA_TIME)
        self.pool = {int(row["player_id"]): row for row in records(data["players"])}
        self.injuries = {int(row["player_id"]): row for row in records(data["injury_watch"])
                         if seen(row["player_id"])}
        self.catalog = {int(pid): row["name"] for pid, row in data["trades"].get("players", {}).items()}
        self.catalog.update({pid: row["player"] for pid, row in self.injuries.items() if seen(row["player"])})
        self.catalog.update({pid: row["player"] for pid, row in self.pool.items()})
        self.forecasts = {}
        for row in records(data["forecasts"]):
            self.forecasts.setdefault(int(row["player_id"]), {})[int(row["horizon"])] = row

    def stale(self, stamp):
        if not stamp:
            return True
        issued = datetime.fromisoformat(stamp).astimezone(NBA_TIME)
        return issued.date() != self.now.astimezone(NBA_TIME).date() or self.now - issued > timedelta(hours=3)

    def stale_forecast(self, stamp, league_snapshot):
        version = (datetime.fromisoformat(stamp), league_snapshot) if stamp else None
        sources = (self.data.get("latest_injury_at"), self.data.get("schedule_fetched_at"))
        return inputs_stale(version, self.snapshot["id"], self.now, sources)

    def report(self, name):
        report = self.data[name]
        if not report:
            raise ToolError(f"The {name} report is unavailable. Refresh it in the dashboard.")
        stale = (self.data.get(f"{name}_stale", False)
                 or self.stale_forecast(report.get("forecast_at"), report.get("league_snapshot_id")))
        return report, "This report uses older inputs. Refresh before acting." if stale else ""

    def team(self):
        roster = [row for row in self.pool.values() if row["status"] == "ROSTER"]
        teams = {row["team_id"]: row["team_name"] for row in records(self.data.get("fantasy_teams"))}
        name = teams.get(self.snapshot["team_id"], "Your fantasy team")
        if not roster:
            raise ToolError("The current ESPN snapshot has no roster entries for this team.")
        lines = tuple(
            f"{row['player']} – {LINEUP_SLOTS.get(row['slot'], 'Unspecified slot')}, "
            f"{row['positions']}; ESPN designation {row['injury_status'] if seen(row['injury_status']) else 'unavailable'}."
            for row in sorted(roster, key=lambda row: (row["slot"], row["player"]))
        )
        return [Finding(f"{name} · {len(roster)} players", lines, "ESPN roster snapshot",
                        self.snapshot["observed_at"],
                        "The roster snapshot is older than today's refresh window."
                        if self.stale(self.snapshot["observed_at"]) else "")]

    def _forecast(self, player, rows, horizon):
        keys = (7, 14) if horizon == "both" else (int(horizon),)
        for key in keys:
            row = rows.get(key)
            if not row:
                continue
            stamp = row["forecast_at"]
            lines = [
                f"{num(row['forecast'])} projected fantasy points across {num(row['games'], '.0f')} scheduled games.",
                f"80% model interval {num(row['lower80'])} to {num(row['upper80'])} points. "
                f"Expected appearances {num(row.get('expected_games'))}.",
            ]
            evidence = self.injury_board.get(int(row["player_id"]), {}) if seen(row.get("player_id")) else {}
            questionable = evidence.get("conflict") or evidence.get("outdated")
            if not questionable and seen(row.get("next_game_play_probability")):
                lines.append(f"Next-game play estimate {num(row['next_game_play_probability'], '.0%')}; "
                             f"if that game is missed, the horizon projects {num(row.get('if_next_game_missed'))} points.")
            for field, label in (("role_shift", "Role evidence"), ("opportunity", "Opportunity"),
                                 ("opportunity_drivers", "Teammate drivers"), ("availability_evidence", "Availability basis"),
                                 ("probability_basis", "Play estimate evidence")):
                if seen(row.get(field)) and not (field == "probability_basis" and questionable):
                    lines.append(f"{label}: {row[field]}.")
            if seen(row.get("opportunity_confidence")):
                lines.append(f"Opportunity evidence {row['opportunity_confidence']}. Teammate changes project "
                             f"{num(row.get('teammate_minutes_delta'), '+.1f')} minutes and "
                             f"{num(row.get('next_game_opportunity_points_delta'), '+.1f')} fantasy points next game. "
                             f"Modeled lift in {row['opportunity_lift_games']} scheduled games.")
            stale = self.stale_forecast(stamp, int(row["league_snapshot_id"]))
            caveat = "Individual player total. Intervals describe historical uncertainty, and roles or schedules can change."
            if stale:
                caveat = "This forecast uses older inputs. Refresh before acting. " + caveat
            yield Finding(f"{player} · {key}-day forecast", tuple(lines), "Player forecast model", stamp, caveat)

    def _injury(self, pid, player, rows):
        if "injury_reports" in self.data and pid in self.injury_board:
            return self._injury_finding(self.injury_board[pid])
        injury = self.injuries.get(pid, {})
        pool = self.pool.get(pid, {})
        forecast = rows.get(14, rows.get(7, {}))
        designation = pool.get("injury_status")
        lines = [f"ESPN fantasy designation: {designation if seen(designation) else 'unavailable'}."]
        if seen(injury.get("status")):
            lines.append(f"Latest eligible report: {injury['status']} ({injury['source']}).")
            if seen(injury.get("reported_at")):
                lines.append(f"Published {local_time(injury['reported_at'])}.")
            if seen(injury.get("detail")):
                lines.append(str(injury["detail"])[:600])
            if seen(injury.get("expected_return")):
                lines.append(f"ESPN estimated return field: {injury['expected_return']}.")
        else:
            lines.append("No eligible injury report is present in the current export.")
        if seen(forecast.get("availability_evidence")):
            lines.append(f"Model availability basis: {forecast['availability_evidence']}.")
        if seen(forecast.get("next_game_play_probability")):
            lines.append(f"Next-game play estimate {num(forecast['next_game_play_probability'], '.0%')}.")
        if seen(forecast.get("probability_basis")):
            lines.append(str(forecast["probability_basis"]) + ".")
        stamp = injury.get("observed_at")
        if not seen(stamp):
            stamp = forecast.get("forecast_at") or self.snapshot["observed_at"]
        caveat = "A missing report does not establish health. Start decisions depend on updated ESPN status."
        if self.stale(stamp):
            caveat = "The available evidence is older than today's refresh window. " + caveat
        url = injury.get("source_url")
        return Finding(f"{player} · injury and availability", tuple(lines), "ESPN injuries and rotation model",
                       stamp, caveat, url if seen(url) else "")

    @cached_property
    def injury_board(self):
        return injury_index(self.data, self.now)

    def _injury_finding(self, row):
        lines = [f"Published report: {row.get('status') or 'unavailable'}. "
                 f"ESPN Fantasy designation: {row['fantasy_status'] or 'unavailable'} "
                 f"at {local_time(row['fantasy_observed_at'])}."]
        if row.get("reported_at"):
            lines.append(f"Report published {local_time(row['reported_at'])}.")
        for flag, text in (("confirmed", "ESPN currently lists the player absent."),
                           ("conflict", "The published report and fantasy designation disagree."),
                           ("outdated", "The report is outdated or superseded."),
                           ("old_update", "The report was published more than seven days ago.")):
            if row[flag]:
                lines.append(text)
        if row.get("later"):
            lines.append(f"A subsequent finalized box score records an appearance on {local_time(row['later_appearance'])}.")
        if row.get("detail"):
            lines.append(row["detail"][:600])
        if row.get("expected_return"):
            lines.append(f"ESPN's estimated return is {row['expected_return']}.")
        if row["probability"] is not None:
            value = f"{row['probability']:.0%}"
            if row["low"] is not None and row["high"] is not None:
                value += f" (95% sample interval {row['low']:.0%}–{row['high']:.0%})"
            lines.append(f"Next game {local_time(row['next_game'])} · availability {value}.")
            if row["basis"]:
                lines.append(row["basis"] + ".")
        else:
            lines.append("No supported next-game percentage is available.")
        return Finding(f"{row['player']} · injury and availability", tuple(lines), "ESPN injury and fantasy reports",
                       row.get("observed_at", ""), "", row.get("source_url", ""))

    def injury_report(self, scope="mine", status="all"):
        rows = filter_injuries(self.injury_board, scope, status)
        summary = Finding("Injury report", (f"{len(rows)} matching players. Showing up to five reports.",),
                          "ESPN injury and fantasy reports")
        return [summary, *(self._injury_finding(row) for row in rows[:5])]

    def team_rotation(self, team, start=None, end=None, situation="all", game_id=None):
        try:
            start = date.fromisoformat(start).isoformat() if start else None
            end = date.fromisoformat(end).isoformat() if end else None
        except ValueError:
            raise ToolError("Use YYYY-MM-DD for the dates.") from None
        try:
            with closing(sqlite3.connect(self.db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                db.execute("BEGIN")
                archive = Archive(db, self.now)
                team_id = resolve(team, archive.teams, "NBA team abbreviation")
                dates = [game.day for game in archive.games if team_id in (game.home, game.away)]
                last = end or (dates[-1] if dates else self.now.date().isoformat())
                first = start or ((date.fromisoformat(last) - timedelta(days=27)).isoformat() if not game_id
                                  else dates[0] if dates else last)
                games = archive.team_games(team_id, first, last)
                if game_id:
                    games = [game for game in games if game.id == game_id]
                stints, swaps, names = archive.read(team_id, games)
        except (OSError, sqlite3.Error):
            raise ToolError("The validated rotation archive is unavailable.") from None
        source = "ESPN play-by-play reconciled with final box scores"
        title = f"{team.upper()} · {SITUATIONS[situation].lower()}"
        if not games:
            return [Finding(title, ("No validated games match this selection.",), source)]
        lines = [f"{len(games)} validated games · {games[0].day} through {games[-1].day}."]
        pooled = [stint for item in games for stint in stints[item.id]]
        _, minutes, _, _, lineups = summarize(pooled, situation)
        for pid, seconds in minutes.most_common(5):
            lines.append(f"{names.get(pid, str(pid))}: {seconds / 60:.1f} minutes in the selected situation.")
        counts = {}
        for game in games:
            for pair, amount in substitution_counts(stints[game.id], swaps[game.id], situation).items():
                counts[pair] = counts.get(pair, 0) + amount
        for (out, inc), count in sorted(counts.items(), key=lambda pair: -pair[1])[:3]:
            lines.append(f"{names.get(inc, str(inc))} entered for {names.get(out, str(out))} {count} times.")
        if lineups:
            lineup, seconds = lineups.most_common(1)[0]
            lines.append(f"Most-used lineup ({seconds / 60:.1f} minutes): "
                         + " · ".join(names.get(pid, str(pid)) for pid in lineup) + ".")
        return [Finding(title, tuple(lines), source, source_url=f"https://www.espn.com/nba/game/_/gameId/{games[-1].id}")]

    def rotation(self, player, teammate=None):
        pid = resolve(player, self.catalog)
        teammate_id = resolve(teammate, self.catalog) if teammate else None
        try:
            with closing(sqlite3.connect(self.db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                result = rotation_profile(db, pid, self.now, teammate_id, json.loads(self.snapshot["scoring_json"]))
        except (ValueError, KeyError, OSError, sqlite3.Error):
            raise ToolError("The validated rotation archive is unavailable.") from None
        evidence = "ESPN play-by-play reconciled with final box scores"
        if not result or not result["appearances"]:
            return [Finding(f"{player} · rotation", ("No validated recent lineup sample is available.",), evidence)]
        minutes = result["minutes"]
        rows = [f"{result['appearances']} appearances in {result['team_games']} validated team games; "
                f"{sum(row['Closing minutes'] for row in minutes):.1f} closing minutes and "
                f"{sum(row['Garbage minutes'] for row in minutes):.1f} garbage-time minutes.",
                *(f"{row['Entered']} entered for {row['Exited']} {row['Substitutions']} times."
                  for row in result["replacements"][:3])]
        if result["lineups"]:
            top = result["lineups"][0]
            rows.append(f"Most-used lineup ({top['Minutes']:.1f} minutes): {top['Lineup']}.")
        if result["closing_lineups"]:
            top = result["closing_lineups"][0]
            rows.append(f"Most-used competitive closing lineup ({top['Minutes']:.1f} minutes): {top['Lineup']}.")
        if result["teammate"]:
            for row in result["on_off"]:
                rows.append(f"{row['Teammate']} {result['teammate']}: {row['Shared situation minutes']:.1f} "
                            f"on-court minutes; team scoring {num(row['Team points / 48'])} per 48 minutes; "
                            f"individual fantasy points {num(row['Player fantasy points / appearance'])} "
                            f"per appearance ({row['Fantasy box sample'] or 0} games).")
        elif teammate:
            rows.append(f"{teammate} has no matched team sample in the validated window.")
        return [Finding(f"{result['player']} · observed rotation", tuple(rows), evidence, result["observed_at"],
                        "On-court rates need ten minutes per split. Individual fantasy points compare whole games "
                        "where the teammate appeared or had an explicit DNP.", result["source_url"])]

    def _history(self, pid, player):
        try:
            games = player_history(self.db_path, pid, json.loads(self.snapshot["scoring_json"])).tail(5)
        except (ValueError, KeyError, OSError, sqlite3.Error):
            raise ToolError("The league-scored box-score history is unavailable.") from None
        lines = tuple(
            f"{game.game_date}: DNP" if game.dnp else
            f"{game.game_date}: {num(game.fantasy_points)} fantasy points, {num(game.minutes)} minutes."
            for game in games.itertuples()
        )
        return Finding(f"{player} · recent results", lines or ("No completed box scores in the local archive.",),
                       "Final NBA box scores with current league weights",
                       str(games.iloc[-1]["tipoff"]) if not games.empty else "")

    def _valuation(self, pid, player):
        report, caveat = self.report("trades")
        row = report["players"].get(str(pid))
        if not row:
            return Finding(f"{player} · valuation", ("No trade valuation is available.",),
                           "Trade value model", report["generated_at"], caveat)
        lines = (f"League trade-value index {num(row['trade_value'])}; "
                 f"14-day points above replacement {num(row['long_above_replacement'])}.",
                 f"Valuation signal: {row['signal']}. Evidence quality: {row['forecast_quality']}.")
        note = "The index reflects modeled league production and fit. Market acceptance is uncertain."
        return Finding(f"{player} · valuation", lines, "Trade value model", report["generated_at"],
                       (caveat + " " if caveat else "") + note)

    def players(self, players, view="all", horizon="both"):
        findings = []
        for name in players:
            try:
                pid = resolve(name, self.catalog)
            except ToolError as exc:
                findings.append(Finding("Player lookup", (str(exc),), "Local player catalog"))
                continue
            player = self.catalog[pid]
            rows = self.forecasts.get(pid, {})
            if view in ("forecast", "all"):
                forecasts = list(self._forecast(player, rows, horizon))
                findings.extend(forecasts or [Finding(f"{player} · forecast",
                                                       ("No forecast for the requested horizon.",),
                                                       "Player forecast model")])
            if view in ("injury", "all"):
                findings.append(self._injury(pid, player, rows))
            if view in ("history", "all"):
                findings.append(self._history(pid, player))
            if view == "valuation":
                findings.append(self._valuation(pid, player))
        return findings

    def advice(self, view="adds", player=None):
        pid = resolve(player, self.catalog) if player else None
        if view == "adds":
            decision = current_roster_decision(self.data, self.now)
            lines = decision_lines(decision)
            move = decision["move"] if decision else None
            if pid is not None and decision and not any(
                pid in (action["player_id"], action["drop_player_id"]) for action in (move or {}).get("actions", ())
            ):
                lines = (f"{self.catalog[pid]} is outside the next roster move.", *lines)
            return [Finding("Next roster move", lines, "Live ESPN matchup plan",
                            decision["generated_at"] if decision else "")]

        report, caveat = self.report("recommendations")
        summary = report["summary"]
        stamp = report.get("generated_at") or report["forecast_at"]
        if view == "holds":
            rows = [row for row in summary["holds"] if pid is None or pid == row["player_id"]]
            lines = tuple(f"{row['player']}: {row['reason']}" for row in rows[:8])
        else:
            rows = [row for row in summary["watchlist"] if pid is None or pid == row["player_id"]]
            lines = tuple(f"{row['player']}: {row['reason']}" for row in rows[:5])
        return [Finding(f"Current {view}", lines or ("No entries in the current report.",),
                        "Add/Drop model", stamp, caveat)]

    def absence_watch(self, player=None, action="all"):
        pid = resolve(player, self.catalog) if player else None
        report, caveat = self.report("recommendations")
        stamp = report.get("generated_at") or report["forecast_at"]
        decision = current_roster_decision(self.data, self.now)
        rows = watch_actions(report, decision, self.injury_board, stale=bool(caveat))
        matching = [row for row in rows if (pid is None or row["player_id"] == pid)
                    and action in ("all", row["action"].lower())]
        findings = []
        for row in matching[:5]:
            drivers = " · ".join(row["driver_names"])
            facts = (f"Published teammate absence: {drivers}. "
                     f"Next-game lift {row['minutes']:+.1f} minutes and {row['points']:+.1f} fantasy points.",
                     f"Modeled lift in {row['lift_games']} scheduled games over 14 days. "
                     f"{row['confidence'].capitalize()} evidence · {row['substitutions']} observed substitutions "
                     f"in {row['substitution_games']} validated games.", row["reason"])
            source_url = next((driver["source_url"] for driver in row["sources"] if driver.get("source_url")), "")
            findings.append(Finding(f"{row['action']} · {row['player']}", facts,
                                    "ESPN injury reports and fantasy opportunity model", stamp, caveat, source_url))
        return findings or [Finding("Players to Watch", ("No confirmed-absence prospects match the selection.",),
                                    "Fantasy opportunity model", stamp, caveat)]

    def strategy(self, report, nba_team=None):
        if report == "calibration":
            return self._calibration()
        if report == "streaming":
            return self._streaming_report()
        if report == "matchup":
            return self._matchup_report()
        valuations, caveat = self.report("trades")
        if report == "playoffs":
            return self._playoffs(valuations, caveat, nba_team)
        stamp = valuations["generated_at"]
        if not valuations["suggestions"]:
            return [Finding("Trade shortlist", ("No package cleared the report's search criteria.",),
                            "Trade analyzer", stamp, caveat)]
        return [self._trade_result(valuations, proposal, stamp, caveat)
                for proposal in valuations["suggestions"][:3]]

    def _calibration(self):
        report = self.data["evaluation"]
        stamp = report.get("model", {}).get("version", "")
        findings = []
        for horizon in ("7", "14"):
            row = report.get(horizon)
            if not row:
                continue
            replay = row.get("opportunity_replay", {})
            findings.append(Finding(
                f"{horizon}-day historical forecast evaluation",
                (f"Selected model {row['selected']}. Held-out baseline MAE {num(row['test_baseline_mae'])} points "
                 f"over {row['test_rows']:,} player-windows.",
                 f"In the rotation replay, adjusted MAE was {num(replay.get('context_fp_mae'))} points, "
                 f"with {num(replay.get('context_interval_coverage'), '.1%')} observed interval coverage."),
                "Chronological forecast evaluation", stamp,
                "Historical replay uses observed game outcomes. Live performance can differ.",
            ))
        if not findings:
            raise ToolError("The forecast evaluation report is unavailable.")
        return findings

    def _streaming_report(self):
        report, caveat = self.report("streaming")
        stamp = report["generated_at"]
        plans = report["plans"]
        budget = report["acquisitions"]
        remaining = budget["budget_for_new_moves"]
        summaries = [f"Budget for new moves after pending claims: {remaining if remaining is not None else 'unlimited'}."]
        for plan in plans.values():
            if plan:
                summaries.append(f"{plan['label']}: {plan['points']:.1f} projected starter points, "
                                 f"{plan['incremental_points']:+.1f} vs hold, {plan['acquisitions']} adds.")
        summaries.append(f"Protected roster players: {', '.join(report['protected_players']) or 'none'}.")
        return [*self.advice(),
                Finding("Streaming points scenarios", tuple(summaries), "Streaming optimizer", stamp, caveat)]

    def _matchup_report(self):
        report, caveat = self.report("matchup")
        current = report["current"]
        plans = current["plans"]
        best = plans[current["strategy"]]
        odds = best["matchup"]
        if any(day["actions"] and datetime.fromisoformat(day["before"]) <= self.now for day in best["days"]):
            caveat = "A move deadline has passed. Refresh matchup analysis before using these odds."
        stamp = report["generated_at"]
        lines = [
            f"ESPN score {current['own_banked']:g}–{current['opponent_banked']:g}; scoring window ends {current['end_date']}.",
            f"{best['label']}: {odds['win']:.1%} simulated win chance ({odds['win_gain_pp']:+.1f} percentage points vs hold).",
            f"With a top-quartile opponent result, the same plan wins in {odds['win_if_opponent_high']:.1%} of simulations.",
        ]
        lines.extend(f"{plan['label']}: {plan['matchup']['win']:.1%} simulated win chance."
                     for key, plan in plans.items() if key != current["strategy"])
        findings = [*self.advice(),
                    Finding(f"Current matchup · {current['opponent']}", tuple(lines), "Matchup simulation", stamp,
                            (caveat + " " if caveat else "") + "Odds depend on forecasts and current lineups.")]
        next_match = report.get("upcoming")
        if next_match:
            preview = next_match.get("forecast")
            estimate = (f"{preview['win']:.1%} simulated win chance with current rosters." if preview
                        else "Daily projections cover only part of the upcoming window.")
            findings.append(Finding(f"Next matchup · {next_match['opponent']}",
                                    (f"{next_match['start_date']} to {next_match['end_date']}.", estimate),
                                    "Matchup simulation", stamp, caveat))
        return findings

    def _playoffs(self, report, caveat, nba_team):
        stamp = report["generated_at"]
        calendar = report["calendar"]
        rounds = calendar["rounds"]
        if nba_team:
            teams = {row["team_id"]: row for row in report["schedule"]["teams"]}
            team = teams[resolve(nba_team, {tid: row["team"] for tid, row in teams.items()}, "NBA team")]
            lines = [f"Schedule grade {team['grade']} based on published games and light slates."]
            for row in team["rounds"]:
                lines.append(f"{row['name']}: {row['games']} games, {row['light_games']} on light slates, "
                             f"{row['back_to_backs']} back-to-backs.")
            return [Finding(f"{team['team']} · playoff schedule", tuple(lines),
                            "Season strategy / NBA schedule", stamp, caveat)]
        strategy = report["season_strategy"]
        baseline = strategy["baseline"]
        lines = [f"ESPN fantasy final scoring date: {calendar['fantasy_end']}.",
                 f"Your remaining season projects {baseline['season']:.1f} eligible starter points."]
        for row in rounds:
            result = baseline["rounds"][row["name"]]
            lines.append(f"{row['name']}: {row['start']} to {row['end']}; "
                         f"{result['points']:.1f} projected starter points across {result['starts']} starts.")
        if not rounds:
            lines.append(calendar.get("playoff_issue") or "Verified playoff rounds are unavailable.")
        coverage = "Playoff projections assume qualification and the published NBA schedule."
        findings = [Finding("Verified fantasy playoff calendar", tuple(lines), "Season strategy / ESPN calendar",
                            stamp, (caveat + " " if caveat else "") + coverage)]
        player = lambda pid: report["players"][str(pid)]["name"] if pid is not None else "an open roster slot"
        if strategy["holds"]:
            holds = sorted(strategy["holds"], key=lambda row: -row["playoff_lineup_value"])[:4] if rounds else strategy["holds"][:4]
            lines = tuple(
                f"{row['player']}: releasing projects a loss of {row['remaining_lineup_value']:.1f} eligible "
                "starter points over the rest of the fantasy season"
                + (f", including {row['playoff_lineup_value']:.1f} in the playoffs." if rounds else ".")
                for row in holds
            )
            findings.append(Finding("Priority holds", lines, "Season strategy / lineup model", stamp, caveat))
        if strategy["targets"]:
            targets = sorted(strategy["targets"], key=lambda row: -row["gain"]["playoffs"])[:3] if rounds else strategy["targets"][:3]
            lines = tuple(f"{player(row['add'])} for {player(row['drop'])}: "
                          f"{point_deltas(row['gain'], report['window'], bool(rounds))} projected starter points."
                          for row in targets)
            findings.append(Finding("Season acquisition scenarios", lines, "Season strategy / lineup model", stamp, caveat))
        return findings

    def _trade_result(self, report, result, stamp, caveat=""):
        player = lambda pid: report["players"][str(pid)]["name"]
        sides = (result["own"], result["other"])
        own = result["own"]
        sends = ", ".join(map(player, own["sends"]))
        receives = ", ".join(map(player, own["receives"]))
        lines = []
        window = report["window"]
        long_days = window["long_days"]
        for side in sides:
            lines.append(f"{side['team_name']}: {point_deltas(side['gain'], window, bool(window['rounds']))} "
                         "projected eligible starter points vs keeping the roster.")
            if side.get("stress_gain"):
                lines.append(f"{side['team_name']} stress and upside ({long_days}-day): "
                             f"{side['stress_gain']['long']:+.1f} / {side['upside_gain']['long']:+.1f} points.")
            if side["cuts"]:
                lines.append(f"{side['team_name']} required cuts: {', '.join(map(player, side['cuts']))}.")
            if side["pickups"]:
                lines.append(f"{side['team_name']} conditional pickups: {', '.join(map(player, side['pickups']))}; "
                             f"{long_days}-day gain with pickups {side['gain_with_pickups']['long']:+.1f} points.")
        lines.extend(list(dict.fromkeys(risk for side in sides for risk in side.get("risks", [])))[:4])
        note = "Stress and upside are scenario estimates. Acceptance and subsequent availability are uncertain."
        return Finding(f"Send {sends} · receive {receives}", tuple(lines), "Two-sided trade analyzer",
                       stamp, (caveat + " " if caveat else "") + note)

    @cached_property
    def analyzer(self):
        report, stale = self.report("trades")
        if stale:
            raise ToolError("Refresh Trades before evaluating a new package. The valuation inputs are stale.")
        deadline = report["rules"].get("deadline")
        if deadline and datetime.fromisoformat(deadline) <= self.now:
            raise ToolError("The ESPN trade deadline has passed.")
        return Analyzer(report)

    def trade(self, send, receive):
        analyzer = self.analyzer
        report = self.data["trades"]
        own = self.snapshot["team_id"]
        roster = analyzer.teams[own]["roster"]
        own_names = {pid: analyzer.players[pid]["name"] for pid in roster}
        other_names = {pid: analyzer.players[pid]["name"]
                       for team, row in analyzer.teams.items() if team != own for pid in row["roster"]}
        sends = [resolve(name, own_names, "player on your roster") for name in send]
        receives = [resolve(name, other_names, "player on another roster") for name in receive]
        teams = [tid for tid, row in analyzer.teams.items() if tid != own
                 and set(receives).issubset(row["roster"])]
        if len(teams) != 1:
            raise ToolError("This scenario needs one trade partner. The incoming players are on different teams.")
        try:
            result = analyzer.evaluate(own, teams[0], sends, receives)
        except TradeError as exc:
            raise ToolError(str(exc)) from None
        return [self._trade_result(report, result, report["generated_at"])]

    @cached_property
    def streaming_inputs(self):
        args = SimpleNamespace(db=self.db_path, forecasts=self.forecast_dir,
                               valuations=self.db_path.parent / "trades.json",
                               league_id=self.snapshot["league_id"], team_id=self.snapshot["team_id"],
                               season=self.snapshot["season"])
        deadline = monotonic() + 15

        def espn(url, headers):
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise SourceError("The live ESPN lookup reached its time limit.")
            return fetch(url, headers, timeout=min(remaining, 5), attempts=1)

        try:
            planning = load_problem(args, get=espn)
        except (ValueError, KeyError, OSError, sqlite3.Error):
            raise ToolError("Current ESPN and forecast inputs could not be verified. "
                            "Refresh Streaming and try the scenario again.") from None
        if self.stale_forecast(planning.forecast_at, planning.snapshot["id"]):
            raise ToolError("The roster or forecast changed. Refresh the dashboard and try the scenario again.")
        return planning.matchup, planning.problem, planning.forecast_at, planning.now

    def streaming(self, max_adds=None, timing="optional", keep=(), exclude=(), target=None, waivers=False):
        matchup, problem, stamp, now = self.streaming_inputs
        owned = {player.id: player.name for player in problem.players if player.initial}
        available = {pid: row["player"] for pid, row in self.pool.items() if row["status"] in ("FREEAGENT", "WAIVERS")}
        protected = {resolve(name, owned, "player on your roster") for name in keep}
        excluded = {resolve(name, available, "available player") for name in exclude}
        required = resolve(target, available, "available player") if target else None
        if required in excluded:
            raise ToolError("Choose either to require or exclude that player.")
        shortlisted = {player.id for player in problem.players if not player.initial}
        if required is not None and required not in shortlisted:
            raise ToolError("That player has no eligible placement in the optimizer's current shortlist.")
        scenario = replace(problem, players=tuple(
            replace(player, protected=True) if player.id in protected else player
            for player in problem.players if player.id not in excluded
        ))
        usable = acquisition_budget(matchup).usable
        cap = usable
        if max_adds is not None:
            cap = min(max_adds, usable) if usable is not None else max_adds
        baseline = optimize(problem, 0)
        if baseline is None:
            raise ToolError("The current roster and lineup constraints leave no feasible hold baseline.")
        result = optimize(scenario, cap, first_day=timing, allow_waivers=waivers, required_add=required)
        if result is None:
            raise ToolError("The optimizer found no feasible result for that combination of budget, player, and timing.")
        plan = public_plan("Hypothetical streaming plan", result, baseline)
        timing_label = {"optional": "optimizer choice", "now": "require an add today", "wait": "skip adds today"}[timing]
        lines = [
            f"{plan['points']:.1f} projected remaining starter points, {plan['incremental_points']:+.1f} vs hold.",
            f"{plan['acquisitions']} adds planned. Budget applied: {cap if cap is not None else 'unlimited'}. "
            f"Timing: {timing_label}.",
            f"Forecast issued {local_time(stamp)}.",
        ]
        if protected:
            lines.append(f"Keep: {', '.join(owned[pid] for pid in sorted(protected))}.")
        if excluded:
            lines.append(f"Exclude: {', '.join(available[pid] for pid in sorted(excluded))}.")
        lines.extend(plan_moves(plan) or ["The optimized scenario holds the roster."])
        lines.extend(plan["risks"][:4])
        return [Finding(plan["label"], tuple(lines), "Streaming optimizer / current ESPN limits", now.isoformat(),
                        "This scenario uses expected eligible starter points and the optimizer's shortlisted pool.")]
