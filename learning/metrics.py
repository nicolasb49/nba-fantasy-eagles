"""Summarize live forecast calibration, drift and observed add/drop opportunity gains."""
from datetime import date, timedelta
import json


def performance(rows):
    if not rows:
        return None
    errors = [row["points"] - row["actual"] for row in rows]
    count = len(errors)
    games = sum(row["games"] for row in rows)
    brier_games = sum(row["brier_games"] for row in rows)
    return {
        "rows": count, "origins": len({row["local_day"] for row in rows}),
        "mae": sum(map(abs, errors)) / count, "bias": sum(errors) / count,
        "mae_per_scheduled_game": sum(map(abs, errors)) / games,
        "coverage80": sum(row["lower80"] <= row["actual"] <= row["upper80"] for row in rows) / count,
        "availability_brier": sum(row["brier_sum"] for row in rows) / brier_games if brier_games else None,
        "availability_games": brier_games,
    }


def drift(rows, horizon):
    origins = sorted({row["local_day"] for row in rows})
    recent = origins[-4:]
    reference = []
    if recent:
        cutoff = (date.fromisoformat(recent[0]) - timedelta(days=horizon)).isoformat()
        reference = [day for day in origins if day <= cutoff][-10:]
    recent_metrics = performance([row for row in rows if row["local_day"] in recent])
    reference_metrics = performance([row for row in rows if row["local_day"] in reference])
    flags = []
    ready = all(group and group["rows"] >= 200 and group["origins"] >= 4
                for group in (recent_metrics, reference_metrics))
    if ready:
        current, previous = (group["mae_per_scheduled_game"] for group in (recent_metrics, reference_metrics))
        if current - previous >= max(1., previous * .2):
            flags.append("Live MAE increased")
        if recent_metrics["coverage80"] < min(.70, reference_metrics["coverage80"] - .10):
            flags.append("80% interval coverage fell")
    return {"recent": recent_metrics, "reference": reference_metrics, "ready": ready, "flags": flags}


def gain_rows(db):
    query = """
        WITH first_issue AS (
          SELECT min(id) AS id FROM learning_runs GROUP BY local_day
        )
        SELECT o.* FROM learning_recommendation_outcomes o JOIN first_issue f ON f.id=o.run_id
        WHERE o.observed_gain IS NOT NULL ORDER BY o.local_day DESC, o.horizon
    """
    for row in db.execute(query):
        move = json.loads(row["move"])
        horizon = row["horizon"]
        expected = move[f"expected_gain_{horizon}d"]
        observed = row["observed_gain"]
        yield {"day": row["local_day"], "horizon": horizon, "add": move["player"],
               "drop": move["replaces"], "expected": expected, "observed": observed,
               "error": expected - observed}


def evaluate(db, today):
    latest = db.execute("SELECT model_version FROM learning_runs ORDER BY id DESC LIMIT 1").fetchone()
    if not latest:
        return {"horizons": {}, "recent_swaps": [], "assess_retraining": False}
    gains = list(gain_rows(db))
    horizons = {}
    pendings = dict(db.execute("""
        SELECT p.horizon, count(*) FROM learning_predictions p JOIN learning_runs r ON r.id=p.run_id
        WHERE p.actual IS NULL AND date(r.local_day, '+' || p.horizon || ' days') <= ?
        GROUP BY p.horizon
    """, (today.isoformat(),)))
    for horizon in (7, 14):
        rows = db.execute("""
            WITH first_issue AS (
              SELECT min(id) AS id FROM learning_runs WHERE model_version=? GROUP BY local_day
            )
            SELECT r.local_day, p.points, p.actual, p.lower80, p.upper80, p.games,
                   p.brier_sum, p.brier_games
            FROM learning_predictions p JOIN learning_runs r ON r.id=p.run_id
            JOIN first_issue f ON f.id=p.run_id
            WHERE p.horizon=? AND p.actual IS NOT NULL AND p.games>0
            ORDER BY r.local_day
        """, (latest[0], horizon)).fetchall()
        swaps = [row for row in gains if row["horizon"] == horizon]
        horizons[horizon] = {
            "calibration": performance(rows), "drift": drift(rows, horizon),
            "mature_unresolved": pendings.get(horizon, 0), "evaluated_swaps": len(swaps),
            "mean_observed_gain": sum(row["observed"] for row in swaps) / len(swaps) if swaps else None,
            "positive_gain_rate": sum(row["observed"] > 0 for row in swaps) / len(swaps) if swaps else None,
            "gain_mae": sum(abs(row["error"]) for row in swaps) / len(swaps) if swaps else None,
        }
    return {"horizons": horizons, "recent_swaps": gains[:12], "assess_retraining": any(
        result["drift"]["flags"] for result in horizons.values())}
