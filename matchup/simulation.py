"""Simulate league-scored NBA starts with common random numbers across strategies."""
from contextlib import closing
from dataclasses import dataclass
from datetime import date, timedelta
import sqlite3

import numpy as np
import pandas as pd
from scipy.special import ndtri

from forecast.__main__ import score
from streaming.espn import NBA_TIME

REFERENCE_SD = 13.
PRIOR_GAMES = 6


@dataclass(frozen=True)
class Profile:
    mean: float
    spread: float


@dataclass(frozen=True)
class GameProjection:
    player_id: int
    name: str
    game_id: int
    day: date
    nba_team_id: int
    points: float
    play: float
    fraction: float = 1.


def historical_profiles(db_path, season, cutoff, rules):
    """Fit the per-appearance noise scale on earlier data and test on later NBA days."""
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        history = pd.read_sql_query("""
            SELECT p.*, g.tipoff FROM player_games p JOIN games g USING (game_id)
            WHERE g.listed AND g.final AND g.box_fetched_at IS NOT NULL AND NOT p.dnp
            AND g.season IN (?, ?) AND julianday(g.tipoff)<julianday(?)
            ORDER BY g.tipoff, p.game_id, p.player_id
        """, db, params=(season - 1, season, cutoff.isoformat()))
    history["points"] = score(history, rules)
    history = history.dropna(subset=["points"]).copy()
    history["date"] = pd.to_datetime(history.tipoff, utc=True).dt.tz_convert(NBA_TIME).dt.date
    groups = history.groupby("player_id").points
    prior = groups.shift().groupby(history.player_id)
    history["prior_mean"] = prior.transform(lambda values: values.rolling(12, min_periods=5).mean())
    variance = prior.transform(lambda values: values.rolling(12, min_periods=5).var(ddof=0))
    n = prior.transform(lambda values: values.rolling(12, min_periods=1).count()).fillna(0)
    history["prior_spread"] = np.sqrt(
        (variance.fillna(0.) * n + PRIOR_GAMES * REFERENCE_SD ** 2) / (n + PRIOR_GAMES))
    recent = history.groupby("player_id").tail(12).groupby("player_id").points
    stats = pd.DataFrame({"n": recent.count(), "mean": recent.mean(),
                          "variance": recent.var(ddof=0).fillna(0.)})
    valid = history[history.prior_mean.notna()].copy()
    valid["error"] = (valid.points - valid.prior_mean).abs()
    split = cutoff.date() - timedelta(days=28)
    train, test = valid[valid.date < split], valid[valid.date >= split]
    z = train.error / train.prior_spread
    scale = float(np.clip(z.quantile(.80) / 1.28155, .7, 1.6)) if len(train) else 1.
    profiles = {
        int(pid): Profile(float(row["mean"]),
                          scale * np.sqrt((row["n"] * row["variance"] + PRIOR_GAMES * REFERENCE_SD ** 2)
                                          / (row["n"] + PRIOR_GAMES)))
        for pid, row in stats.iterrows()
    }
    diagnostics = {
        "fit_played_games": len(train),
        "test_played_games": len(test),
        "test_first_date": split.isoformat(),
        "test_mae": float(test.error.mean()) if len(test) else None,
        "coverage80_unscaled": float((test.error <= 1.28155 * test.prior_spread).mean()) if len(test) else None,
        "coverage80_scaled": float((test.error <= 1.28155 * test.prior_spread * scale).mean()) if len(test) else None,
        "spread_scale": scale,
    }
    return profiles, diagnostics


def scoreboard_replay(schedule, current_number):
    """Benchmark a score-only rule on real completed seven-day ESPN matchups."""
    rounds = {}
    for pair in schedule:
        week = pair["matchupPeriodId"]
        if (week >= current_number or pair.get("winner") not in ("HOME", "AWAY", "TIE")
                or not pair.get("home") or not pair.get("away")):
            continue
        h = pair["home"].get("pointsByScoringPeriod", {})
        a = pair["away"].get("pointsByScoringPeriod", {})
        days = sorted(set(h) & set(a), key=int)
        if len(days) != 7:
            continue
        through_four = sum(h[day] - a[day] for day in days[:4])
        remaining = sum(h[day] - a[day] for day in days[4:])
        rounds.setdefault(week, []).append((through_four, remaining, pair["winner"] == "HOME"))
    errors = []
    leader_errors = []
    even_errors = []
    residuals = []
    for week in sorted(rounds):
        if len(residuals) >= 10:
            prior = np.array([*residuals, *[-value for value in residuals]])
            for margin, _, won in rounds[week]:
                probability = ((prior + margin > 0).sum() + 1) / (len(prior) + 2)
                errors.append(float((probability - won) ** 2))
                leader_probability = .5 if margin == 0 else float(margin > 0)
                leader_errors.append((leader_probability - won) ** 2)
                even_errors.append((.5 - won) ** 2)
        residuals.extend(remaining for _, remaining, _ in rounds[week])
    return {"matches": len(errors),
            "brier": float(np.mean(errors)) if errors else None,
            "leader_brier": float(np.mean(leader_errors)) if errors else None,
            "even_brier": float(np.mean(even_errors)) if errors else None}


def simulation_draws(projections, profiles, quantum, count, seed):
    rng = np.random.default_rng(seed)
    player_form, player_absence, game_pace = {}, {}, {}
    samples = {}

    def shared(cache, key):
        if key not in cache:
            cache[key] = rng.standard_normal(count)
        return cache[key]

    for key, game in sorted(projections.items()):
        profile = profiles.get(game.player_id, Profile(15., REFERENCE_SD))
        # A player-game can have a positive point model estimate and a very low
        # participation prior. Preserve the points mean without extreme scores on rare starts.
        upper = max(25., abs(profile.mean) + 3 * profile.spread) * game.fraction
        probability = float(np.clip(max(game.play, abs(game.points) / max(upper, 1)), 0, 1))
        if not probability:
            samples[key] = np.zeros(count)
            continue
        appears = (.65 * shared(player_absence, game.player_id)
                   + np.sqrt(1 - .65 ** 2) * rng.standard_normal(count)) < ndtri(probability)
        error = (np.sqrt(.12) * shared(game_pace, game.game_id)
                 + np.sqrt(.13) * shared(player_form, game.player_id)
                 + np.sqrt(.75 * 5 / 7) * rng.standard_t(7, count))
        scores = game.points / probability + np.sqrt(game.fraction) * profile.spread * error
        samples[key] = np.where(appears, np.rint(scores / quantum) * quantum, 0)
    return samples


def lineup_total(samples, keys, count):
    total = np.zeros(count)
    for key in dict.fromkeys(keys):
        total += samples[key]
    return total


def outcome(own, opponent, tie_winner=0):
    margin = own - opponent
    tied = np.isclose(margin, 0., rtol=0., atol=1e-7)
    win = (margin > 1e-7) | (tied & (tie_winner == 1))
    loss = (margin < -1e-7) | (tied & (tie_winner == -1))
    q1, q3 = np.quantile(opponent, [.25, .75])
    return {
        "win": float(win.mean()), "loss": float(loss.mean()),
        "tie": float((~win & ~loss).mean()),
        "own_mean": float(own.mean()), "opponent_mean": float(opponent.mean()),
        "own_range": np.round(np.quantile(own, [.10, .50, .90]), 2).tolist(),
        "opponent_range": np.round(np.quantile(opponent, [.10, .50, .90]), 2).tolist(),
        "margin_range": np.round(np.quantile(margin, [.10, .50, .90]), 2).tolist(),
        "win_if_opponent_low": float(win[opponent <= q1].mean()),
        "win_if_opponent_high": float(win[opponent >= q3].mean()),
    }
