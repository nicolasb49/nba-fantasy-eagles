"""Chronological ablation of rotation features against the existing forecast methods."""
import argparse
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3

import numpy as np
import pandas as pd

from foundation.config import add_manager_args
from .__main__ import FEATURES as BASE, models, predictions, samples, score, conformal_radius
from .rotations import EPOCH, FEATURES, NBA, RotationFeatures


def _metrics(cal, held, cal_rate, held_rate):
    errors = abs(held_rate * held.games - held.target)
    radius = conformal_radius(abs(cal_rate * cal.games - cal.target))
    return {"mae": float(errors.mean()), "coverage80": float((errors <= radius).mean()),
            "pace_mae": float(abs(held_rate * held.pace - held.target).mean())}


def compare(rows):
    results = {}
    for h, horizon in rows.groupby("horizon"):
        days = sorted(horizon.day.unique())
        if len(days) < 15:
            continue
        validation, calibration, test = [days[int(fraction * len(days))] for fraction in (.45, .64, .80)]
        train = horizon[(horizon.day + h <= calibration) & horizon.games.gt(0)]
        cal = horizon[(horizon.day >= calibration) & (horizon.day + h <= test) & horizon.pbp_games.ge(3)]
        held = horizon[horizon.day.ge(test) & horizon.pbp_games.ge(3) & horizon.games.gt(0)]
        covered_train = train[train.pbp_games.ge(3)]
        if (len(cal) < 200 or len(held) < 200 or held.day.nunique() < 3
                or len(covered_train) < 200 or covered_train.day.nunique() < 3):
            results[str(h)] = {"status": "insufficient rotation-covered data", "test_rows": len(held),
                               "tested_origins": int(held.day.nunique()), "calibration_rows": len(cal)}
            continue
        valid = horizon[(horizon.day >= validation) & (horizon.day + h <= calibration)]
        rates = predictions(horizon[horizon.day + h <= validation], valid)
        incumbent = min(rates, key=lambda key: abs(rates[key] * valid.pace - valid.target).mean())
        paired = {}
        for family in models():
            paired[family] = {}
            for name, inputs in (("baseline", list(BASE)), ("rotation", [*BASE, *FEATURES])):
                estimator = models()[family].fit(train[inputs], train.target / train.games)
                paired[family][name] = _metrics(cal, held, estimator.predict(cal[inputs]),
                                                estimator.predict(held[inputs]))
        family = incumbent if incumbent in paired else "ridge"
        result = {"status": "evaluated", "incumbent": incumbent, "estimator": family, "test_rows": len(held),
                  "tested_origins": int(held.day.nunique()), "calibration_rows": len(cal),
                  "train_rotation_rows": len(covered_train),
                  "holdout_start": datetime.fromordinal(int(test) + EPOCH).date().isoformat(),
                  "paired_by_estimator": paired, **paired[family]}
        if incumbent not in paired:
            rate_field = "recent" if incumbent == "last5" else "long"
            result["baseline"] = _metrics(cal, held, cal[rate_field], held[rate_field])
        results[str(h)] = result
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("data/fantasy.sqlite"))
    parser.add_argument("--out", type=Path, default=Path("data/forecasts/rotation-evaluation.json"))
    add_manager_args(parser)
    args = parser.parse_args()
    now = datetime.now(NBA)
    today = now.date().toordinal() - EPOCH
    with closing(sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        with db:
            db.execute("BEGIN")
            row = db.execute("""
                SELECT scoring_json FROM league_snapshots WHERE league_id=? AND team_id=? AND season=?
                ORDER BY observed_at DESC,id DESC LIMIT 1
            """, (args.league_id, args.team_id, args.season)).fetchone()
            if not row:
                parser.error("Sync the ESPN league to obtain scoring rules")
            games = pd.read_sql("SELECT * FROM games WHERE listed AND season<=?", db, params=(args.season,))
            games["day"] = pd.to_datetime(games.tipoff, utc=True).dt.tz_convert(NBA).dt.date.map(
                lambda value: value.toordinal() - EPOCH)
            players = pd.read_sql("SELECT * FROM player_games", db).merge(
                games[["game_id", "season", "day"]]).sort_values(["day", "game_id"])
            players["fp"] = score(players, json.loads(row[0]))
            rotation = RotationFeatures(db)
    rows = samples(games, players, today)
    rows = rotation.add(rows.loc[~rows.live])
    report = {"validated_games": len(rotation.games), "evaluated_at": now.isoformat(),
              "horizons": compare(rows), "applied_to_model": False}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    from learning.__main__ import atomic_text

    atomic_text(args.out, json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
