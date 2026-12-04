"""League-scored player form, longer-term valuation, and chronological replay."""
from contextlib import closing
from dataclasses import dataclass
from datetime import timedelta
import sqlite3

import numpy as np
import pandas as pd

from forecast.__main__ import score
from forecast.opportunity import SEVERITY, status_key
from streaming.espn import NBA_TIME

SHORT = 14
LONG = 56


@dataclass(frozen=True)
class Form:
    mean: float
    rate: float
    participation: float
    recent: float
    recent_minutes: float
    usual_minutes: float
    error_scale: float
    games: int
    appeared: int


def estimate_form(scored, minutes, played):
    """Separate an appearance's scoring from the chance to appear."""
    if not len(scored) or not played.any():
        return None
    active = scored[played]
    regular = .8 * active[-20:].mean() + .2 * active[-8:].mean()
    participation = float((played.sum() + 4) / (len(played) + 5))
    spread = float(np.clip(.12 + .45 * np.std(active[-20:]) / max(abs(regular), 10), .15, .36))
    return Form(float(regular), float(regular * participation), participation,
                float(scored[-5:].mean()), float(minutes[-5:].mean()),
                float(minutes[played][-20:].mean() * participation), spread,
                len(scored), int(played.sum()))


def form_signal(form, injury):
    if form is None or form.games < 12 or form.appeared < 9:
        return "Insufficient history"
    if SEVERITY.get(status_key(injury), 1.) < 1:
        return "Injury-dependent value"
    delta = form.rate - form.recent
    threshold = max(3.5, .15 * abs(form.rate))
    if (delta >= threshold and form.participation >= .65
            and form.recent_minutes >= form.usual_minutes - 3):
        return "Buy-low candidate"
    if delta <= -threshold and form.recent_minutes <= form.usual_minutes + 3:
        return "Sell-high candidate"
    if delta >= threshold:
        return "Below long-run projection"
    if delta <= -threshold:
        return "Above long-run projection"
    return "In line with recent production"


class History:
    def __init__(self, path, season, rules):
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            games = pd.read_sql_query("""
                SELECT game_id, season, tipoff, status, final, box_fetched_at, home_id, away_id, home, away
                FROM games WHERE listed AND season IN (?, ?) ORDER BY tipoff, game_id
            """, db, params=(season - 1, season))
            players = pd.read_sql_query("""
                SELECT p.*, g.season, g.tipoff FROM player_games p JOIN games g USING (game_id)
                WHERE g.listed AND g.final AND g.box_fetched_at IS NOT NULL AND g.season IN (?, ?)
                ORDER BY g.tipoff, g.game_id, p.player_id
            """, db, params=(season - 1, season))
        self.season = season
        self.games = games
        games["day"] = pd.to_datetime(games.tipoff, utc=True).dt.tz_convert(NBA_TIME).dt.date
        players["day"] = pd.to_datetime(players.tipoff, utc=True).dt.tz_convert(NBA_TIME).dt.date
        players["points"] = score(players, rules)
        players = players[players.points.notna()].copy()
        self.players = players
        self.by_player = dict(tuple(players.groupby("player_id")))
        prior = games[games.final.eq(1) & games.box_fetched_at.notna()]
        self.prior = self._calendar(prior)
        self.future = self._calendar(games[games.status.eq("STATUS_SCHEDULED")])

    @staticmethod
    def _calendar(games):
        both = pd.concat([games.assign(team_id=games.home_id), games.assign(team_id=games.away_id)])
        return dict(tuple(both.sort_values(["day", "tipoff", "game_id"]).groupby(["season", "team_id"])))

    def form(self, pid, team, season, day):
        records = self.by_player.get(pid)
        calendar = self.prior.get((season, team))
        if records is None or calendar is None:
            return None
        roster = records[records.season.eq(season) & records.day.lt(day)]
        if roster.empty or roster.team_id.iloc[-1] != team:
            return None
        # A previous stint with the same franchise cannot create false DNPs between trades.
        other = roster[roster.team_id.ne(team)]
        if not other.empty:
            roster = roster[roster.day.gt(other.day.iloc[-1])]
        opportunities = calendar[calendar.day.ge(roster.day.iloc[0]) & calendar.day.lt(day)].tail(30)
        rows = roster.set_index("game_id").reindex(opportunities.game_id)
        return estimate_form(rows.points.fillna(0.).to_numpy(), rows.minutes.fillna(0.).to_numpy(),
                             rows.dnp.eq(0).to_numpy())

    def backtest(self):
        """Use completed weekly windows and strictly earlier box scores as inputs."""
        season = self.season - 1
        completed = self.games[self.games.season.eq(season) & self.games.final.eq(1)]
        if completed.empty:
            return {"rows": 0}
        first, last = completed.day.min(), completed.day.max()
        last_origin = last - timedelta(days=LONG - 1)
        origins = [last_origin - timedelta(weeks=i) for i in range(8)][::-1]
        rows = []
        season_errors = []
        ending_errors = []
        season_records = self.players[self.players.season.eq(season)]
        ending_start = last - timedelta(days=27)
        ending = season_records[season_records.day.ge(ending_start)]
        ending_realized = ending.groupby(["player_id", "team_id"]).points.sum().to_dict()
        ending_games = completed[completed.day.ge(ending_start)]
        ending_counts = pd.concat([ending_games.home_id, ending_games.away_id]).value_counts()
        for origin in origins:
            prior = season_records[season_records.day.lt(origin)].drop_duplicates("player_id", keep="last")
            actual = season_records[season_records.day.ge(origin)
                                    & season_records.day.lt(origin + timedelta(days=LONG))]
            realized = actual.groupby(["player_id", "team_id"]).points.sum().to_dict()
            calendars = completed[completed.day.ge(origin) & completed.day.lt(origin + timedelta(days=LONG))]
            games_n = pd.concat([calendars.home_id, calendars.away_id]).value_counts()
            remaining = season_records[season_records.day.ge(origin)]
            rest_realized = remaining.groupby(["player_id", "team_id"]).points.sum().to_dict()
            rest_games = completed[completed.day.ge(origin)]
            rest_counts = pd.concat([rest_games.home_id, rest_games.away_id]).value_counts()
            for row in prior.itertuples():
                if origin < first + timedelta(days=30) or (origin - row.day).days > 28:
                    continue
                context = self.form(row.player_id, row.team_id, season, origin)
                count = games_n.get(row.team_id, 0)
                if context is None or context.games < 12 or not count:
                    continue
                key = (row.player_id, row.team_id)
                target = realized.get(key, 0.)
                rows.append((form_signal(context, "ACTIVE"), abs(target - context.rate * count),
                             abs(target - context.recent * count),
                             target / count - context.recent))
                rest = rest_realized.get(key, 0.)
                n_rest = rest_counts.get(row.team_id, 0)
                season_errors.append((abs(rest - context.rate * n_rest),
                                      abs(rest - context.recent * n_rest)))
                finish = ending_realized.get(key, 0.)
                n_finish = ending_counts.get(row.team_id, 0)
                ending_errors.append((abs(finish - context.rate * n_finish),
                                      abs(finish - context.recent * n_finish)))
        data = pd.DataFrame(rows, columns=["signal", "model_error", "recent_error", "future_delta"])
        if data.empty:
            return {"rows": 0}
        return {
            "rows": len(data), "weekly_origins": len(origins),
            "model_mae": float(data.model_error.mean()), "recent_mae": float(data.recent_error.mean()),
            "rest_of_season": {"rows": len(season_errors),
                               "model_mae": float(np.mean(season_errors, axis=0)[0]),
                               "recent_mae": float(np.mean(season_errors, axis=0)[1])},
            "final_28_days": {"rows": len(ending_errors),
                             "model_mae": float(np.mean(ending_errors, axis=0)[0]),
                             "recent_mae": float(np.mean(ending_errors, axis=0)[1])},
            "signals": {signal: {"rows": len(group),
                                  "future_above_recent": float(group.future_delta.gt(0.).mean()),
                                  "mean_delta_per_game": float(group.future_delta.mean())}
                        for signal, group in data.groupby("signal")},
        }


def player_projection(row, history, today, earliest, daily, now=None, calendar=None):
    team, pid = row["nba_team_id"], row["player_id"]
    status = row.get("injury_status")
    severity = SEVERITY.get(status_key(status), 1.)
    form = history.form(pid, team, history.season, today)
    short, long, season = {}, {}, {}
    short_games = long_games = season_games = fantasy_games = 0
    calendar = calendar or {}
    fantasy_end = calendar.get("fantasy_end", (today + timedelta(days=LONG - 1)).isoformat())
    rounds = calendar.get("rounds", ())
    playoff_games = {round_["name"]: 0 for round_ in rounds}
    now = earliest if now is None else now
    activation = None
    on_ir = row["lineup_slot"] == 13
    schedule = history.future.get((history.season, team))
    risk = max(.35, form.error_scale if form else .35) if severity < 1 else (
        form.error_scale if form else .35)
    if schedule is not None:
        for game in schedule.itertuples():
            offset = (game.day - today).days
            tipoff = pd.Timestamp(game.tipoff)
            if offset < 0 or tipoff <= now or (not calendar and offset >= LONG):
                continue
            key = game.day.isoformat()
            trade_eligible = tipoff > earliest and key <= fantasy_end
            projected = daily.get((pid, game.game_id))
            points, play = projected if projected else (None, None)
            if offset < SHORT:
                short_games += int(trade_eligible)
                if points is None and form is not None:
                    play = min(severity, form.participation)
                    points = play * form.mean
                if on_ir and activation is None and (play or 0.) >= .65:
                    activation = key
                if on_ir and activation is None:
                    points = 0. if points is not None else None
                if points is not None and trade_eligible:
                    short[key] = short.get(key, 0.) + float(points)
            elif form is not None:
                # The longer horizon does not assume a return date for currently out players.
                factor = .68 if severity < .5 else .9 if severity < 1. else 1.
                points = form.rate * factor
                if on_ir and activation is None and form.appeared >= 9 and form.participation >= .40:
                    activation = key
                if on_ir and activation is None:
                    points = 0.
            long_games += int(trade_eligible and offset < LONG)
            season_games += 1
            fantasy_games += int(key <= fantasy_end)
            for round_ in rounds:
                if round_["start"] <= key <= round_["end"]:
                    playoff_games[round_["name"]] += 1
            if points is not None:
                season[key] = season.get(key, 0.) + float(points)
                if trade_eligible and offset < LONG:
                    long[key] = long.get(key, 0.) + float(points)
    playoff = {round_["name"]: round(sum(value for day, value in season.items()
                                         if round_["start"] <= day <= round_["end"]), 2)
               for round_ in rounds} if form else {}
    fantasy_points = round(sum(value for day, value in season.items() if day <= fantasy_end), 2)
    season_points = round(sum(season.values()), 2) if form and season else None
    return {
        **row, "short": short, "long": long, "short_games": short_games, "long_games": long_games,
        "forecast_quality": "Established" if form and form.appeared >= 9 else (
            "Limited NBA history" if form else "Near-term only" if short else "No projection"),
        "risk": risk, "sample_games": form.appeared if form else 0,
        "sustainable_rate": form.rate if form else None, "recent_rate": form.recent if form else None,
        "healthy_role_rate": (form.mean * max(.83, form.participation)
                              if form and severity < 1. and form.usual_minutes >= 17
                              else form.rate if form else None),
        "activation_date": activation,
        "season": season, "season_games": season_games, "fantasy_games": fantasy_games,
        "season_points": season_points,
        "fantasy_points": fantasy_points if season_points is not None else None,
        "playoff_points": round(sum(playoff.values()), 2) if playoff else None,
        "round_points": playoff, "round_games": playoff_games,
        "season_stress": round(season_points * (1 - risk * .70), 2) if season_points is not None else None,
        "season_upside": round(season_points * (1 + risk * .55), 2) if season_points is not None else None,
        "signal": form_signal(form, status),
    }


def replacement_values(players):
    """Use the median of the five highest available longer-run rates per primary position."""
    candidates = [p for p in players.values() if p["status"] == "FREEAGENT"
                  and p["forecast_quality"] == "Established" and p["long_games"]
                  and SEVERITY.get(status_key(p["injury_status"]), 1.) == 1.]
    def benchmark(group):
        rates = sorted((sum(p["long"].values()) / p["long_games"] for p in group), reverse=True)[:5]
        return float(np.median(rates)) if rates else 0.
    overall = benchmark(candidates)
    roles = {pos: benchmark(group) for pos in {p["default_position"] for p in candidates}
             if (group := [p for p in candidates if p["default_position"] == pos])}
    for player in players.values():
        level = roles.get(player["default_position"], overall)
        player["replacement_rate"] = level
        rate = player["healthy_role_rate"]
        owned = player["espn_percent_owned"] or 0
        player["trade_value"] = (round(26 * max(0., rate - level) + .6 * max(0., owned - 60.), 2)
                                 if rate is not None else None)
        for period in ("short", "long"):
            model = player[period]
            player[f"{period}_points"] = round(sum(model.values()), 2) if model else None
            player[f"{period}_above_replacement"] = (
                round(sum(model.values()) - level * player[f"{period}_games"], 2) if model else None)
        for period in ("season", "fantasy"):
            total = player.get(f"{period}_points")
            player[f"{period}_above_replacement"] = (
                round(total - level * player[f"{period}_games"], 2) if total is not None else None)
        player["playoff_above_replacement"] = (round(
            player["playoff_points"] - level * sum(player["round_games"].values()), 2)
            if player.get("playoff_points") is not None else None)
    return overall, roles
