"""Reuse the fitted forecast bundle and compare challengers on unused chronological data."""
from datetime import date
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import joblib
import sklearn


CACHE_FORMAT = 2
COOLDOWN_DAYS = 21
TEST_ORIGINS = 3
MIN_TEST_ROWS = 200
MIN_MAE_IMPROVEMENT = .03
MAX_COVERAGE_LOSS = .05


def load_cache(path, scoring_key):
    if not path.is_file():
        return None
    # This file is generated locally by the forecast command and must be trusted.
    payload = joblib.load(path)
    if payload["key"] != (CACHE_FORMAT, sklearn.__version__, scoring_key):
        return None
    return payload["bundle"]


def save_cache(path, bundle, scoring_key):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            joblib.dump({"key": (CACHE_FORMAT, sklearn.__version__, scoring_key),
                         "bundle": bundle}, stream)
            stream.flush()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def refresh_models(active, today, now, assess, dataset, evaluate, predict, opportunity):
    """Promotion requires fresh origins, a material MAE gain and a coverage guardrail."""
    if active and not assess:
        return active, active["decision"]
    if active and today - active["last_assessed"] < COOLDOWN_DAYS:
        return active, active["decision"]

    rows = dataset()
    if rows.empty or set(rows.horizon) != {7, 14}:
        raise ValueError("Both horizons need historical observations before fitting the model")
    past = rows[~rows.live]
    origins = {horizon: set(group.day) for horizon, group in past.groupby("horizon")}
    common = origins.get(7, set()) & origins.get(14, set())
    if not common:
        raise ValueError("Both horizons need mature historical forecast dates")
    tested_through = max(past.day)
    test_start = None
    if active:
        fresh = sorted(day for day in common if day > active["last_tested_origin"])
        if len(fresh) < TEST_ORIGINS:
            return active, {"status": "waiting for fresh holdout origins", "origins": len(fresh)}
        test_start = fresh[-TEST_ORIGINS]
        # Compare the same mature dates for both horizons and avoid reusing a shorter-horizon holdout.
        holdout = set(fresh[-TEST_ORIGINS:])
        rows = rows[rows.live | rows.day.lt(test_start) | rows.day.isin(holdout)]
        tested_through = max(holdout)

    configurations, evaluation, comparison = {}, {}, {}
    for horizon, group in rows.groupby("horizon"):
        horizon = int(horizon)
        config = {}
        _, result = evaluate(group, opportunity, test_start=test_start, fitted=config)
        configurations[horizon] = config
        evaluation[horizon] = result
        if active:
            held = group[~group.live & group.day.ge(test_start)]
            incumbent = active["models"][horizon]
            unit = predict(held.assign(games=1), incumbent)
            incumbent_rates = unit["forecast"]
            incumbent_mae = float(abs(incumbent_rates * held.pace - held.target).mean())
            # Historical calibration uses the unmasked radii, including zero-game rows.
            widths = unit["uncertainty_half_width"]
            incumbent_coverage = float((abs(incumbent_rates * held.games - held.target) <= widths).mean())
            comparison[horizon] = {
                "rows": len(held), "origins": int(held.day.nunique()),
                "incumbent_mae": incumbent_mae, "challenger_mae": result["test_baseline_mae"],
                "incumbent_coverage": incumbent_coverage, "challenger_coverage": result["coverage"],
            }

    promoted = not active or all(
        item["rows"] >= MIN_TEST_ROWS and item["origins"] >= TEST_ORIGINS
        and item["challenger_mae"] <= item["incumbent_mae"] * (1 - MIN_MAE_IMPROVEMENT)
        and item["challenger_mae"] < item["incumbent_mae"]
        and item["challenger_coverage"] >= item["incumbent_coverage"] - MAX_COVERAGE_LOSS
        for item in comparison.values()
    )
    decision = {"status": "initialized" if not active else "promoted" if promoted else "retained",
                "at": now.isoformat(), "holdout_start": (
                    date.fromordinal(test_start + 719163).isoformat() if test_start is not None else None),
                "comparison": comparison}
    bundle = (dict(version=now.isoformat(), models=configurations, evaluation=evaluation)
              if promoted else dict(active))
    bundle.update(last_assessed=today, last_tested_origin=int(tested_through), decision=decision)
    return bundle, decision
