"""Chronological opportunity replay on observed NBA outcomes."""
import numpy as np
import pandas as pd

from .opportunity import (FRESHNESS, NO_SIGNAL, Report, SEVERITY, TeamRotation,
                          known_stints, status_key, team_games)


class OpportunityModel:
    def __init__(self, boxes, games, injuries):
        self.boxes = boxes
        self.calendar = team_games(games)
        self.injuries = injuries
        self.rotation_cache = {}

    def live_reports(self, season, cutoff, pool, observed, recent_designations):
        reports, feed_at = self.injuries.as_of(season, cutoff)
        if cutoff - FRESHNESS <= pd.Timestamp(observed) < cutoff:
            for pid, status, name in zip(pool.player_id, pool.injury_status, pool.player):
                # Fantasy tags supplement the injury feed and can lag a clearance.
                if SEVERITY.get(status_key(status), 1) < 1:
                    reports.setdefault(pid, Report(
                        status, "ESPN fantasy designation", observed, player=name))
                elif SEVERITY.get(status_key(status)) == 1 and pid in recent_designations:
                    reports.setdefault(pid, Report(
                        status, "ESPN fantasy clearance", observed, player=name))
        return reports, feed_at

    def _rotations(self, season, day, reports=None, report_teams=None):
        # The box-only backtest reuses each frozen origin across both horizons.
        key = (season, day)
        if reports is None and key in self.rotation_cache:
            return self.rotation_cache[key]
        history, mismatches = known_stints(self.boxes, season, day, reports or {})
        if report_teams is not None:
            history = history[history.team_id.isin(report_teams)]
        completed = self.calendar[(self.calendar.season == season)
                                  & (self.calendar.day < day) & self.calendar.final.eq(1)]
        calendars = dict(tuple(completed.groupby("team_id")))
        availability = (self.injuries.calibration.before(
            pd.Timestamp(day, unit="D").tz_localize("America/New_York").to_pydatetime())
                        if reports and hasattr(self.injuries, "calibration") else {})
        rotations = {team: TeamRotation(records, calendars[team], reports or {}, availability)
                     for team, records in history.groupby("team_id") if team in calendars}
        result = rotations, mismatches
        if reports is None:
            self.rotation_cache[key] = result
        return result

    def _windows(self, season, day, horizon, live):
        c = self.calendar
        in_window = c.season.eq(season) & c.day.ge(day) & c.day.lt(day + horizon)
        complete = c.status.eq("STATUS_SCHEDULED") if live else c.final.eq(1)
        return dict(tuple(c[in_window & complete].groupby("team_id")))

    def adjust_live(self, frame, season, day, reports, daily=None):
        rotations, mismatches = self._rotations(season, day, reports)
        results = []
        for horizon, rows in frame.groupby("horizon"):
            windows = self._windows(season, day, horizon, live=True)
            for team, players in rows[~rows.player_id.isin(mismatches)].groupby("team_id"):
                rotation = rotations[team]
                schedule = windows.get(team)
                scenarios = ([] if schedule is None else
                             [rotation.scenario(offset, first=i == 0)
                              for i, offset in enumerate(schedule.day - day)])
                for row in players.itertuples():
                    result = rotation.summarize(row.player_id, scenarios, row.forecast)
                    result["next_game_tipoff"] = schedule.tipoff.iloc[0] if scenarios else None
                    results.append({"row_index": row.Index, **result})
                    if daily is not None and horizon == 14 and scenarios:
                        index = rotation.index[row.player_id]
                        rate = row.forecast / len(scenarios)
                        for fixture, scenario in zip(schedule.itertuples(), scenarios):
                            daily.append({
                                "player_id": row.player_id, "nba_team_id": team,
                                "game_id": fixture.game_id, "tipoff": fixture.tipoff,
                                "points": rotation.points(rate, index, scenario),
                                "play_probability": float(scenario.play[index]),
                            })
        if not results:
            return frame.iloc[:0]
        adjustments = pd.DataFrame(results).set_index("row_index")
        out = frame.loc[adjustments.index].drop(columns="forecast").join(adjustments)
        out["lower80"] = out.forecast - out.uncertainty_half_width
        out["upper80"] = out.forecast + out.uncertainty_half_width
        return out

    def replay(self, holdout):
        results = []
        for (season, day, horizon), rows in holdout.groupby(["season", "day", "horizon"]):
            rotations, _ = self._rotations(season, day)
            windows = self._windows(season, day, horizon, live=False)
            for team, players in rows.groupby("team_id"):
                rotation = rotations[team]
                if team not in windows:
                    continue
                schedule = windows[team]
                game_ids = schedule.game_id
                outcomes = self.boxes[self.boxes.game_id.isin(game_ids) & self.boxes.team_id.eq(team)]
                workload = ["minutes", "involvement"]
                totals = outcomes.groupby("player_id")[workload].sum()
                followup = schedule[schedule.day >= day + (7 if horizon == 14 else 0)]
                later = (outcomes[outcomes.game_id.isin(followup.game_id)]
                         .groupby("player_id")[workload].sum())
                scenarios = [rotation.scenario(offset, first=i == 0)
                             for i, offset in enumerate(schedule.day - day)]
                for row in players.itertuples():
                    pid = row.player_id
                    i = rotation.index[pid]
                    base_minutes = rotation.recent["minutes"][i] * len(scenarios)
                    base_involvement = rotation.recent["involvement"][i] * len(scenarios)
                    minutes, involvement = totals.loc[pid] if pid in totals.index else (0., 0.)
                    later_minutes, later_involvement = later.loc[pid] if pid in later.index else (0., 0.)
                    result = rotation.summarize(pid, scenarios, row.baseline_forecast)
                    games = len(scenarios)
                    label = result["opportunity"]
                    results.append(dict(
                        group=label, origin=day,
                        baseline_error=abs(row.baseline_forecast - row.target),
                        context_error=abs(result["forecast"] - row.target),
                        baseline_covered=abs(row.baseline_forecast - row.target) <= row.radius,
                        context_covered=abs(result["forecast"] - row.target) <= row.radius,
                        baseline_minutes_error=abs(base_minutes - minutes) / games,
                        context_minutes_error=abs(result["projected_minutes"] - minutes) / games,
                        baseline_involvement_error=abs(base_involvement - involvement) / games,
                        context_involvement_error=abs(result["projected_involvement"] - involvement) / games,
                        changed=abs(result["opportunity_adjustment"]) > .01,
                        role_lift=(minutes - base_minutes >= 3 * games
                                   and involvement - base_involvement >= 2 * games),
                        elevated_role_persisted=(
                            later_minutes >= (row.minutes - row.delta_minutes + 3) * len(followup)
                            and later_involvement >= (row.involvement - row.delta_involvement + 2)
                            * len(followup)) if len(followup) and row.sample >= 10 else None,
                        production_lift=row.target > row.recent * games,
                        production_already_up=(row.delta_fp >= 2),
                    ))
        return replay_metrics(pd.DataFrame(results))

    def reported_game_check(self):
        """Validate genuine statuses at historical tipoff when observed coverage exists."""
        if not self.injuries.editions:
            return report_metrics([], 0)
        first = min(pd.Timestamp(edition[2]) for edition in self.injuries.editions)
        game_tipoffs = pd.to_datetime(self.calendar.tipoff, utc=True)
        complete = self.calendar[self.calendar.final.eq(1) & game_tipoffs.gt(first)]
        covered = 0
        results = []
        for (season, day, tipoff), games in complete.groupby(["season", "day", "tipoff"]):
            reports, edition = self.injuries.as_of(season, pd.Timestamp(tipoff))
            if edition is None:
                continue
            covered += len(games)
            report_teams = set(games.team_id) & {report.team_id for report in reports.values()}
            if not report_teams:
                continue
            rotations, _ = self._rotations(season, day, reports, report_teams)
            for game in games.itertuples():
                rotation = rotations.get(game.team_id)
                if rotation is None:
                    continue
                scenario = rotation.scenario(0, first=True)
                played = self.boxes.loc[(self.boxes.game_id == game.game_id)
                                        & (self.boxes.team_id == game.team_id) & self.boxes.dnp.eq(0)]
                appeared = set(played.player_id)
                for i, report in enumerate(rotation.reports):
                    if report is None or status_key(report.status) not in SEVERITY:
                        continue
                    outcome = rotation.ids[i] in appeared
                    results.append((status_key(report.status), outcome,
                                    scenario.play[i], rotation.base_play[i]))
        return report_metrics(results, covered)


def replay_metrics(frame):
    if frame.empty:
        return {"rows": 0}
    columns = {
        "baseline_error": "baseline_fp_mae", "context_error": "context_fp_mae",
        "baseline_minutes_error": "baseline_minutes_mae_per_game",
        "context_minutes_error": "context_minutes_mae_per_game",
        "baseline_involvement_error": "baseline_involvement_mae_per_game",
        "context_involvement_error": "context_involvement_mae_per_game",
        "baseline_covered": "baseline_interval_coverage",
        "context_covered": "context_interval_coverage",
        "role_lift": "future_role_lift_rate", "production_lift": "future_production_lift_rate",
        "elevated_role_persisted": "elevated_role_persistence_rate",
    }

    def metrics(subset):
        stats = {name: float(subset[field].dropna().mean()) if subset[field].notna().any() else None
                 for field, name in columns.items()}
        return {"rows": len(subset), "origins": int(subset.origin.nunique()),
                "persistence_rows": int(subset.elevated_role_persisted.notna().sum()), **stats}

    early = frame[~frame.production_already_up & frame.group.ne(NO_SIGNAL)]
    return {**metrics(frame), "adjusted_rows": metrics(frame[frame.changed]),
            "by_signal": {name: metrics(group) for name, group in frame.groupby("group")},
            "before_production_rise": {name: metrics(group)
                                       for name, group in early.groupby("group")}}


def report_metrics(results, covered):
    if not results:
        return {"covered_team_games": covered, "reported_player_games": 0,
                "availability_brier": None, "recent_participation_brier": None, "by_status": {}}
    frame = pd.DataFrame(results, columns=["status", "played", "probability", "recent"])

    def metrics(rows):
        return {"reported_player_games": len(rows), "played_rate": float(rows.played.mean()),
                "mean_play_probability": float(rows.probability.mean()),
                "availability_brier": float(np.mean((rows.probability - rows.played) ** 2)),
                "recent_participation_brier": float(np.mean((rows.recent - rows.played) ** 2))}

    return {"covered_team_games": covered, **metrics(frame),
            "by_status": {name: metrics(group) for name, group in frame.groupby("status")}}
