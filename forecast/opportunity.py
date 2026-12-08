"""Pregame availability and rotation scenarios from ESPN observations and NBA boxes."""
from dataclasses import dataclass
from datetime import timedelta

import numpy as np
import pandas as pd

from foundation.public import INJURY_URL
from .injury import InjuryCalibration, normalize_status as status_key, wilson_interval

SEVERITY = {"out": 0.0, "suspension": 0.0, "injured reserve": 0.0, "inactive": 0.0,
            "doubtful": .20, "questionable": .55, "day to day": .65,
            "game time decision": .55, "probable": .90,
            "available": 1.0, "active": 1.0, "healthy": 1.0, "normal": 1.0}
FRESHNESS = timedelta(hours=36)
TEMPORARY = "temporary vacancy"
SUSTAINABLE = "sustainable breakout candidate"
WATCH = "rotation watch"
PRESSURE = "return pressure"
NO_SIGNAL = "no opportunity signal"


@dataclass(frozen=True)
class Report:
    status: str
    source: str
    observed_at: str
    team_id: int | None = None
    detail: str | None = None
    reported_at: str | None = None
    player: str | None = None
    source_url: str | None = None
    headline: str | None = None
    injury_type: str | None = None
    side: str | None = None
    expected_return: str | None = None


class InjuryHistory:
    def __init__(self, db):
        self.editions = db.execute("""
            SELECT id, season, observed_at, source_at FROM injury_snapshots
            ORDER BY julianday(observed_at) DESC, id DESC
        """).fetchall()
        self.db = db
        self.calibration = InjuryCalibration(db)
        self.metadata = db.execute("SELECT 1 FROM sqlite_master WHERE name='injury_report_metadata'").fetchone()

    def as_of(self, season, cutoff):
        """Use one eligible edition. A missing row does not imply full health."""
        oldest = cutoff - FRESHNESS
        for snapshot_id, year, observed, published in self.editions:
            observed_at, source_at = pd.Timestamp(observed), pd.Timestamp(published)
            if year != season or observed_at >= cutoff or source_at >= cutoff:
                continue
            if observed_at < oldest or source_at < oldest:
                continue
            reports = {}
            extra = "m.source_url,m.headline,m.injury_type,m.body_side,m.expected_return" if self.metadata else "NULL,NULL,NULL,NULL,NULL"
            join = "LEFT JOIN injury_report_metadata m USING(snapshot_id, report_id)" if self.metadata else ""
            rows = self.db.execute(f"""
                SELECT i.player_id,i.status,i.team_id,i.reported_at,i.detail,i.player,{extra}
                FROM injuries i {join}
                WHERE i.snapshot_id=? AND i.player_id IS NOT NULL AND julianday(i.reported_at)<julianday(?)
                ORDER BY julianday(reported_at) DESC, report_id DESC
            """, (snapshot_id, cutoff.isoformat()))
            for pid, status, team, reported, detail, player, url, headline, injury, side, expected in rows:
                reports.setdefault(int(pid), Report(
                    status, "ESPN injury feed", observed, team, detail, reported, player, url or INJURY_URL,
                    headline, injury, side, expected))
            return reports, observed
        return {}, None


def prepare_boxes(players):
    boxes = players.sort_values(["day", "game_id", "player_id"]).copy()
    boxes["involvement"] = boxes.fga + .44 * boxes.fta + boxes.ast + boxes.turnovers
    last_team = boxes.groupby(["season", "player_id"]).team_id.shift()
    boxes["stint"] = (boxes.team_id != last_team).groupby([boxes.season, boxes.player_id]).cumsum()
    return boxes


def team_games(games):
    fields = ["game_id", "season", "day", "tipoff", "final", "status"]
    sides = [games[[*fields, side]].rename(columns={side: "team_id"})
             for side in ("home_id", "away_id")]
    return pd.concat(sides, ignore_index=True).sort_values(["day", "tipoff", "game_id"])


def known_stints(boxes, season, day, reports):
    prior = boxes[(boxes.season == season) & (boxes.day < day)]
    latest = prior.drop_duplicates("player_id", keep="last")
    mismatches = {pid for pid, team in zip(latest.player_id, latest.team_id)
                  if pid in reports and reports[pid].team_id not in (None, team)}
    latest = latest[~latest.player_id.isin(mismatches)]
    return prior.merge(latest[["player_id", "stint"]], on=["player_id", "stint"]), mismatches


def trailing_run(values, target):
    return next((index for index, value in enumerate(values[::-1]) if value != target),
                len(values))


def form(played, minutes):
    """Report consecutive absences and early returns of established rotation players."""
    active_minutes = minutes[played][-8:]
    regular = len(active_minutes) >= 3 and active_minutes.mean() >= 16
    missed = trailing_run(played, False)
    active = trailing_run(played, True)
    gap = trailing_run(played[:-active], False) if 0 < active <= 2 else 0
    before_gap = played[:-(active + gap)] if gap else played
    returning = regular and gap >= 3 and before_gap[-8:].sum() >= 3
    return regular, missed, active if returning else 0


def allocate(amount, weights, capacity):
    """Redistribute a finite workload proportionally, respecting per-player headroom."""
    allocation = np.zeros_like(weights)
    eligible = (weights > 0) & (capacity > 0)
    while amount > 1e-8 and eligible.any():
        weight = np.where(eligible, weights, 0)
        share = amount * weight / weight.sum()
        step = np.minimum(share, np.maximum(0, capacity - allocation))
        allocation += step
        amount -= step.sum()
        eligible &= allocation < capacity - 1e-8
    return allocation


def injury_watch(forecasts, reports):
    """Keep source observations visible even when a player has no usable projection."""
    fields = ["player_id", "player", "team_id", "availability_evidence", "returning",
              "consecutive_misses", "next_game_play_probability", "probability_basis",
              "next_game_play_low", "next_game_play_high", "next_game_tipoff"]
    latest = forecasts.loc[forecasts.horizon.eq(14)].reindex(columns=fields).set_index("player_id")
    changes = latest[latest.returning | latest.availability_evidence.eq("observed absence")]
    columns = ["player_id", "player", "team_id", "status", "source", "observed_at",
               "detail", "reported_at", "source_url", "injury_type", "body_side", "expected_return", *fields[3:]]
    rows = []
    for pid in sorted(set(reports) | set(changes.index)):
        report = reports.get(pid)
        projection = latest.loc[pid].to_dict() if pid in latest.index else {}
        rows.append({
            **projection, "player_id": pid,
            "player": (report.player if report else None) or projection.get("player"),
            "team_id": (report.team_id if report and report.team_id else projection.get("team_id")),
            "status": report.status if report else None,
            "source": report.source if report else "ESPN box scores",
            "observed_at": report.observed_at if report else None,
            "detail": report.detail if report else None,
            "reported_at": report.reported_at if report else None,
            "source_url": report.source_url if report else None,
            "injury_type": report.injury_type if report else None,
            "body_side": report.side if report else None,
            "expected_return": report.expected_return if report else None,
        })
    return pd.DataFrame(rows, columns=columns)


@dataclass
class GameScenario:
    play: np.ndarray
    load: np.ndarray
    minutes: np.ndarray
    involvement: np.ndarray
    minute_transfer: np.ndarray
    involvement_transfer: np.ndarray
    drivers: np.ndarray
    involvement_drivers: np.ndarray
    lead: int = 0


class TeamRotation:
    def __init__(self, history, completed, reports, availability=None):
        self.ids = history.player_id.drop_duplicates().to_numpy()
        self.index = {pid: i for i, pid in enumerate(self.ids)}
        self.names = history.drop_duplicates("player_id", keep="last").set_index("player_id").player
        active = history.loc[history.dnp.eq(0)].groupby("player_id").tipoff.last()
        self.reports = []
        for pid in self.ids:
            report = reports.get(pid)
            if (report and report.reported_at and pid in active
                    and SEVERITY.get(status_key(report.status), 1) < .90
                    and pd.Timestamp(report.reported_at) < pd.Timestamp(active[pid])):
                report = None
            self.reports.append(report)
        self.keys = [status_key(report.status) if report else "" for report in self.reports]
        calendar = completed.tail(36)
        games = calendar.game_id.to_numpy()
        first = history.groupby("player_id").day.min().reindex(self.ids).to_numpy()
        known = calendar.day.to_numpy()[:, None] >= first
        self.known = known
        box = history.set_index(["game_id", "player_id"])
        self.played = box.dnp.unstack().reindex(index=games, columns=self.ids).eq(0).to_numpy()
        self.lines = {field: box[field].unstack().reindex(index=games, columns=self.ids)
                      .fillna(0).to_numpy(dtype=float)
                      for field in ("minutes", "involvement", "fp")}
        self.recent = {field: values[-5:].mean(axis=0) for field, values in self.lines.items()}
        self.base_play = self.played[-5:].mean(axis=0)
        shape = len(self.ids)
        self.typical = {field: np.zeros(shape) for field in self.lines}
        self.regular = np.zeros(shape, dtype=bool)
        self.missed = np.zeros(shape, dtype=int)
        self.return_games = np.zeros(shape, dtype=int)
        self.evidence = np.full(shape, "recent participation", dtype=object)
        self.next_play = self.base_play.copy()
        self.later_play = self.base_play.copy()
        self.performance = np.ones(shape)
        self.decay = np.zeros(shape)
        self.availability = availability or {}
        self.play_estimates = [None] * shape
        self.play_intervals = [(None, None)] * shape
        self.probability_basis = [""] * shape
        for i in range(shape):
            played = self.played[known[:, i], i]
            minutes = self.lines["minutes"][known[:, i], i]
            regular, missed, returned = form(played, minutes)
            self.regular[i], self.missed[i], self.return_games[i] = regular, missed, returned
            # Keep pre-absence workload for a player in the first two games back.
            own = self.played[:, i].copy()
            if returned:
                own[-returned:] = False
            last = np.flatnonzero(own)[-8:]
            if len(last):
                for field, values in self.lines.items():
                    self.typical[field][i] = values[last, i].mean()
            self._availability(i, returned, history_available=bool(len(last)))
            self._availability_estimate(i, played)
        self.role_rate = np.divide(self.typical["fp"], np.maximum(self.typical["minutes"], 8))
        self.usage_rate = self.typical["involvement"] / np.maximum(self.typical["minutes"], 8)
        self.core = np.argsort(-self.typical["minutes"])[:6]
        self.core = self.core[self.regular[self.core] & (self.typical["minutes"][self.core] >= 22)]
        self.role_gain, self.independent_gain = self._role_evidence()
        self.minute_weights, self.minute_evidence = self._weights("minutes")
        self.involvement_weights, self.involvement_evidence = self._weights("involvement")

    def _availability(self, i, returned, history_available):
        key = self.keys[i]
        severity = SEVERITY.get(key)
        probability = severity
        missed = self.missed[i]
        if severity is not None and 0 < severity < 1:
            probability = self.availability.get(key, {}).get("rate", self.base_play[i])
        if probability is not None:
            self.evidence[i] = self.reports[i].source
            self.next_play[i] = probability
            self.decay[i] = 8 if severity == 0 else 4
            if probability > 0 and probability < 1:
                self.performance[i] = .94
            if probability == 1 and self.regular[i] and missed >= 3:
                self.performance[i] = .82
        elif self.regular[i] and missed >= 2:
            self.evidence[i] = "observed absence"
            self.next_play[i] = min(self.base_play[i], .20)
            self.decay[i] = 5
        elif returned:
            self.evidence[i] = "observed return"
            self.next_play[i] = max(.90, self.base_play[i])
            self.decay[i] = 5
        if (returned and severity not in (0., .20)
                or severity == 1 and self.regular[i] and missed >= 3):
            self.later_play[i] = max(.85, self.base_play[i])
        if returned and (probability is None or probability > 0):
            # Avoid penalizing someone already playing their usual minutes.
            usual = self.typical["minutes"][i]
            latest = self.lines["minutes"][-returned:, i].mean()
            ratio = np.clip(latest / max(usual, 1), .70, 1)
            self.performance[i] = min(self.performance[i], ratio if returned == 1 else (1 + ratio) / 2)
        if not history_available:
            self.performance[i] = 1

    def _availability_estimate(self, i, played):
        status = SEVERITY.get(self.keys[i])
        report = self.reports[i]
        if status == 0:
            self.probability_basis[i] = f"Listed {report.status.lower()} by {report.source}; handled as absent in the plan"
        elif status is not None and 0 < status < 1:
            cohort = self.availability.get(self.keys[i])
            if cohort:
                self.play_estimates[i] = cohort["rate"]
                self.play_intervals[i] = wilson_interval(cohort["appearances"], cohort["games"])
                self.probability_basis[i] = (f"Historical {report.status.lower()} reports across "
                                             f"{cohort['games']} resolved player-games on {cohort['dates']} dates")
            else:
                self.probability_basis[i] = "Insufficient resolved pregame reports for this designation"
        elif self.evidence[i] != "observed absence" and len(played) >= 5:
            if self.return_games[i]:
                observed = played[:-self.return_games[i]]
                gap = trailing_run(observed, False)
                played = observed[:-gap] if gap else observed
            recent = played[-10:]
            if len(recent) >= 5:
                self.play_estimates[i] = float((recent.sum() + .5) / (len(recent) + 1))
                self.play_intervals[i] = wilson_interval(int(recent.sum()), len(recent))
                self.probability_basis[i] = f"Observed participation in {len(recent)} recent comparable team games"

    def _role_evidence(self):
        minutes, usage = self.lines["minutes"], self.lines["involvement"]
        if len(minutes) < 10:
            zero = np.zeros(len(self.ids), dtype=bool)
            return zero, zero
        older_minutes, older_usage = minutes[-15:-5].mean(axis=0), usage[-15:-5].mean(axis=0)
        elevated = (minutes[-5:] >= older_minutes + 3) & (usage[-5:] >= older_usage + 2)
        rise = (elevated.sum(axis=0) >= 3) & (self.known[-15:-5].sum(axis=0) >= 5)
        rise &= self.played[-15:-5].sum(axis=0) >= 3
        core_absent = self.known[-5:, self.core] & ~self.played[-5:, self.core]
        missing_count = core_absent.sum(axis=1)
        without_vacancy = np.broadcast_to((missing_count == 0)[:, None], elevated.shape).copy()
        for index, player in enumerate(self.core):
            without_vacancy[:, player] = missing_count == core_absent[:, index]
        independent = (elevated & without_vacancy).sum(axis=0) >= 2
        return rise, rise & independent

    def _weights(self, field):
        """Compare shared team games with and without each teammate, shrunk toward role."""
        typical = self.typical[field]
        values = self.lines[field]
        weights = np.zeros((len(self.ids), len(self.ids)))
        support = np.zeros_like(weights)
        for driver in np.flatnonzero(self.regular):
            comparable = self.known & self.known[:, driver, None]
            present = comparable & self.played[:, driver, None]
            absent = comparable & ~self.played[:, driver, None]
            with_count, without_count = present.sum(axis=0), absent.sum(axis=0)
            with_mean = (present * values).sum(axis=0) / np.maximum(with_count, 1)
            without_mean = (absent * values).sum(axis=0) / np.maximum(without_count, 1)
            evidence = np.minimum(with_count, without_count)
            scale = 1.5 if field == "minutes" else 1.0
            lift = np.maximum(0, without_mean - with_mean) * evidence / (evidence + 5)
            # Favor similar shot-creation rates when with/without evidence is sparse.
            similarity = 1 / (1 + 3 * np.abs(self.usage_rate - self.usage_rate[driver]))
            weights[driver] = (typical ** .7) * similarity * (1 + lift / scale)
            weights[driver, driver] = 0
            support[driver] = np.where(evidence >= 2, without_mean - with_mean, 0)
        return weights, support

    def scenario(self, days_ahead, first=False):
        lead = 0 if first and days_ahead <= 1 else days_ahead
        effect = np.exp(-lead / np.maximum(self.decay, 1))
        play = self.later_play + (self.next_play - self.later_play) * effect
        loss = (1 - self.performance) * np.exp(-lead / 4)
        load = play * (1 - loss)
        # Compare with the last five team games. Workload already absorbed by the rotation
        # remains in the baseline. A return releases a negative change for replacements.
        change = self.base_play - load
        drivers = np.zeros((len(self.ids), len(self.ids)))
        involvement_drivers = np.zeros_like(drivers)
        transfers = {}
        projected = {}
        for field, weights, cap, ceiling in (
            ("minutes", self.minute_weights, 8, 42),
            ("involvement", self.involvement_weights, 6, 40),
        ):
            baseline = self.recent[field] + (load - self.base_play) * self.typical[field]
            baseline = np.clip(baseline, 0, ceiling * play)
            transfer = np.zeros(len(self.ids))
            for driver in np.flatnonzero(self.regular & (np.abs(change) >= .02)):
                amount = change[driver] * self.typical[field][driver]
                up = amount > 0
                remaining = ceiling * play - baseline - transfer if up else baseline + transfer
                capacity = np.minimum(remaining, cap * play - (transfer if up else -transfer))
                step = allocate(abs(amount), weights[driver] * play, capacity)
                transfer += step if up else -step
                if field == "minutes":
                    drivers[driver] = step if up else -step
                else:
                    involvement_drivers[driver] = step if up else -step
            transfers[field] = transfer
            projected[field] = baseline + transfer
        return GameScenario(play, load, projected["minutes"], projected["involvement"],
                            transfers["minutes"], transfers["involvement"], drivers, involvement_drivers, lead)

    def opportunity(self, i, next_game):
        if next_game is None:
            return NO_SIGNAL, []
        changes = next_game.drivers[:, i]
        donors = np.argsort(-np.abs(changes))
        # Also surface vacancies whose workload is already in the recent baseline.
        recurring = [j for j in self.core if j != i and next_game.play[j] < .45
                     and self.missed[j] >= 2 and self.minute_evidence[j, i] >= 2
                     and self.involvement_evidence[j, i] >= 1]
        if next_game.minute_transfer[i] <= -1.5:
            label = PRESSURE
            drivers = [j for j in donors if changes[j] < -.25][:3]
        elif self.independent_gain[i]:
            label = SUSTAINABLE
            drivers = []
        elif (next_game.minute_transfer[i] >= 1.5 and next_game.involvement_transfer[i] >= .75
              or self.role_gain[i] and recurring):
            label = TEMPORARY
            drivers = [j for j in donors if changes[j] > .25][:3] or recurring[:3]
        else:
            label = WATCH if self.role_gain[i] else NO_SIGNAL
            drivers = []
        return label, drivers

    def points(self, baseline_rate, i, game):
        base_play, load = self.base_play[i], game.load[i]
        if game.play[i] == 0 and self.evidence[i] != "recent participation":
            return 0.
        if load < base_play:
            points = baseline_rate * load / base_play
        else:
            points = baseline_rate + (load - base_play) * self.typical["fp"][i]
        added_minutes = game.minute_transfer[i]
        involvement = game.involvement_transfer[i] - added_minutes * self.usage_rate[i]
        return points + .65 * (added_minutes * self.role_rate[i] + .30 * involvement)

    def summarize(self, player_id, scenarios, baseline):
        i = self.index[player_id]
        first = scenarios[0] if scenarios else None
        count = len(scenarios)
        forecast = [self.points(baseline / count, i, game) for game in scenarios]
        report = self.reports[i]
        status_probability = SEVERITY.get(self.keys[i])
        review = (status_probability is not None and status_probability < 1
                  or self.evidence[i] == "observed absence" or self.performance[i] < .90)
        label, driver_ids = self.opportunity(i, first)
        projected_lift = sum(g.minute_transfer[i] >= 1.5 and g.involvement_transfer[i] >= .75 for g in scenarios)
        confirmed_drivers = [j for j in driver_ids if self.reports[j] and self.reports[j].source == "ESPN injury feed"
                             and SEVERITY.get(self.keys[j]) == 0]
        confirmed = bool(confirmed_drivers)
        absence_lifts = [(float(game.drivers[confirmed_drivers, i].sum()),
                         float(game.involvement_drivers[confirmed_drivers, i].sum())) for game in scenarios] if confirmed else []
        absence_minutes, absence_involvement = absence_lifts[0] if absence_lifts else (0., 0.)
        absence_points = .65 * (absence_minutes * self.role_rate[i] + .30 * (
            absence_involvement - absence_minutes * self.usage_rate[i]))
        historical = any(self.minute_evidence[j, i] >= 2 and self.involvement_evidence[j, i] >= 1
                         for j in driver_ids)
        confidence = ("supported" if label == SUSTAINABLE or (confirmed and historical)
                      else "limited" if label != NO_SIGNAL else "")
        playable = first is not None and (status_probability is None or status_probability == 1 or first.lead <= 1)
        returning = bool(status_probability != 0 and (
            self.return_games[i] or (status_probability == 1 and self.performance[i] < 1)))
        return {
            "forecast": sum(forecast), "baseline_forecast": baseline,
            "opportunity_adjustment": sum(forecast) - baseline,
            "if_next_game_missed": sum(forecast[1:]), "opportunity": label,
            "opportunity_drivers": ", ".join(str(self.names.loc[self.ids[j]]) for j in driver_ids),
            "opportunity_driver_ids": ",".join(str(self.ids[j]) for j in driver_ids), "returning": returning,
            "consecutive_misses": int(self.missed[i]),
            "availability_evidence": self.evidence[i],
            "injury_review": bool(review),
            "report": report.status if report else "",
            "injury_detail": report.detail if report else "",
            "injury_observed_at": report.observed_at if report else "",
            "injury_reported_at": report.reported_at if report else "",
            "injury_source_url": report.source_url if report else "",
            "injury_expected_return": report.expected_return if report else "",
            "probability_basis": self.probability_basis[i] if playable else "",
            "next_game_play_probability": self.play_estimates[i] if playable else None,
            "next_game_play_low": self.play_intervals[i][0] if playable else None,
            "next_game_play_high": self.play_intervals[i][1] if playable else None,
            "confirmed_absence_driver_ids": ",".join(str(self.ids[j]) for j in confirmed_drivers),
            "confirmed_absence_driver_names": " · ".join(str(self.names.loc[self.ids[j]]) for j in confirmed_drivers),
            "confirmed_absence_minutes": absence_minutes,
            "confirmed_absence_involvement": absence_involvement,
            "confirmed_absence_points": float(absence_points),
            "confirmed_absence_lift_games": sum(minutes >= 1.5 and usage >= .75 for minutes, usage in absence_lifts),
            "next_game_minutes_if_playing": (
                float(first.minutes[i] / first.play[i]) if first and first.play[i] > 0 else None),
            "next_game_workload_factor": (
                float(first.load[i] / first.play[i]) if first and first.play[i] > 0 else None),
            "expected_games": sum(float(g.play[i]) for g in scenarios),
            "projected_minutes": sum(float(g.minutes[i]) for g in scenarios),
            "projected_involvement": sum(float(g.involvement[i]) for g in scenarios),
            "teammate_minutes_delta": float(first.minute_transfer[i]) if first else 0,
            "teammate_involvement_delta": float(first.involvement_transfer[i]) if first else 0,
            "next_game_opportunity_points_delta": (
                .65 * (first.minute_transfer[i] * self.role_rate[i] + .30 * (
                    first.involvement_transfer[i] - first.minute_transfer[i] * self.usage_rate[i])) if first else 0.),
            "opportunity_lift_games": int(projected_lift),
            "opportunity_confidence": confidence,
            "confirmed_absence_driver": confirmed,
        }
