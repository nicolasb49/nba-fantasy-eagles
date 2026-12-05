"""Calendar-horizon ETown forecasts. Run with python -m forecast."""
import argparse
from contextlib import closing
from datetime import datetime
import fcntl
import json
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from .opportunity import (FRESHNESS, PRESSURE, SEVERITY, SUSTAINABLE, TEMPORARY,
                          WATCH, InjuryHistory, injury_watch, prepare_boxes)
from .opportunity_backtest import OpportunityModel
from .model_cache import load_cache, save_cache, refresh_models

STAT = {0:"pts", 1:"blk", 2:"stl", 3:"ast", 6:"reb", 11:"turnovers",
        14:"fga", 15:"ftm", 16:"fta", 17:"three_pm"}
SIGNALS = ["fp", "minutes", "efficiency", "involvement"]
FEATURES = ["recent", "long", "median", "played", "rest", "starts", "sample",
            "minutes", "efficiency", "involvement", *["delta_"+s for s in SIGNALS]]
EXTENDED_FEATURES = [*FEATURES, "ewm5_fp", "volatility15", "shift_fp_z",
                     "shift_minutes_z", "shift_involvement_z"]
CHANGE_THRESHOLD = 1.5


def scoring_weights(rules):
    if rules["scoringType"] != "H2H_POINTS":
        raise ValueError("A points league is required")
    for item in rules["scoringItems"]:
        if item.get("pointsOverrides") or item.get("isReverseItem"):
            raise ValueError("Unsupported scoring override")
        yield STAT[item["statId"]], item["points"]


def score(frame, rules):
    total = pd.Series(0., index=frame.index)
    for column, weight in scoring_weights(rules):
        total += frame[column] * weight
    return total.mask(frame.dnp.astype(bool), 0.)


def profile(rows, days, cutoff):
    """rows are dated player records on the last known team; days are team opportunities."""
    hist = rows[rows.day < cutoff]
    if hist.empty or cutoff - hist.day.iloc[-1] > 28:
        return None
    recent_days = days[days < cutoff][-15:]
    past = hist.set_index("day").reindex(recent_days)
    if past.fp.isna().any() and hist.fp.isna().any():
        raise ValueError("Incomplete scoring inputs")
    values = past[["fp","minutes","fga","fta","pts","ast","turnovers","starter"]].fillna(0)
    values["involvement"] = values.fga + .44 * values.fta + values.ast + values.turnovers
    def summary(v):
        attempts = 2 * (v.fga.sum() + .44 * v.fta.sum())
        return np.array([v.fp.mean(), v.minutes.mean(), v.pts.sum()/attempts if attempts else 0,
                         v.involvement.mean()])
    recent = values.tail(5)
    current = summary(recent)
    older = values.iloc[:-5]
    delta = current - summary(older) if len(older) else np.zeros(4)
    shifts = {}
    for name, change in (("fp", delta[0]), ("minutes", delta[1]),
                         ("involvement", delta[3])):
        older_std = older[name].std(ddof=0) if len(older) else 0
        shifts[f"shift_{name}_z"] = float(change / (older_std + 1))
    enough_history = len(older) >= 5
    minutes_shift = shifts["shift_minutes_z"]
    involvement_shift = shifts["shift_involvement_z"]
    role_shift = "insufficient history"
    if enough_history:
        role_shift = (
            "role increase" if minutes_shift >= CHANGE_THRESHOLD
            and involvement_shift >= CHANGE_THRESHOLD else
            "role decrease" if minutes_shift <= -CHANGE_THRESHOLD
            and involvement_shift <= -CHANGE_THRESHOLD else "stable")
    production_shift = "insufficient history"
    if enough_history:
        production_shift = (
            "production increase" if shifts["shift_fp_z"] >= CHANGE_THRESHOLD else
            "production decrease" if shifts["shift_fp_z"] <= -CHANGE_THRESHOLD else
            "stable")
    threshold = older.fp.median() if len(older) else np.inf
    repeated = (recent.fp > threshold).sum() >= 4
    supported = enough_history and repeated and delta[0]>0 and delta[1]>0 and delta[3]>0
    return dict(recent=current[0], long=values.fp.mean(), median=recent.fp.median(),
                played=(past.dnp.tail(5)==0).mean(), rest=cutoff-hist.day.iloc[-1],
                starts=recent.starter.mean(), sample=len(values), minutes=current[1],
                efficiency=current[2], involvement=current[3], **dict(zip(
                    ["delta_"+s for s in SIGNALS],delta)), trend="supported rise" if supported else
                ("unconfirmed rise" if delta[0]>0 else "no rise"),
                ewm5_fp=float(values.fp.ewm(halflife=5, adjust=False).mean().iloc[-1]),
                volatility15=float(values.fp.std(ddof=0)), **shifts,
                role_shift=role_shift, production_shift=production_shift)


def samples(games, players, today, horizons=(7,14), live_only=False):
    records = []
    for season, sg in games.groupby("season"):
        if live_only and season != games.season.max():
            continue
        calendar = {}
        for team in set(sg.home_id) | set(sg.away_id):
            teamgames = sg[(sg.home_id==team)|(sg.away_id==team)]
            calendar[team] = (np.sort(teamgames.loc[teamgames.final==1,"day"].values),
                              np.sort(teamgames.loc[teamgames.status=="STATUS_SCHEDULED","day"].values))
        seasonrows = players[players.season==season]
        last = min(today, int(sg.loc[sg.final==1,"day"].max())+1)
        origins = [] if live_only else list(range(int(sg.day.min())+7,last,7))
        if season==games.season.max():
            origins.append(today)
        for pid, rows in seasonrows.groupby("player_id"):
            for day in origins:
                prior = rows[rows.day < day]
                if prior.empty or day-prior.day.iloc[-1]>28:
                    continue
                team = prior.team_id.iloc[-1]
                finished, scheduled = calendar[team]
                live = day==today
                f = profile(prior[prior.team_id==team], finished, day)
                for h in horizons:
                    if not live and day+h>last:
                        continue
                    dates = scheduled if live else finished
                    games_n = int(((dates>=day)&(dates<day+h)).sum())
                    future = rows[(rows.day>=day)&(rows.day<day+h)&(rows.team_id==team)]
                    pace = ((finished>=day-21)&(finished<day)).sum()*h/min(21,day-sg.day.min())
                    records.append(dict(**f, season=season, day=day, horizon=h, player_id=pid,
                        player=prior.player.iloc[-1], team_id=team, games=games_n, pace=pace,
                        target=np.nan if live else future.fp.sum(), live=live))
    return pd.DataFrame(records)


def models():
    return {"ridge":make_pipeline(StandardScaler(), Ridge(alpha=100)),
            "boosting":HistGradientBoostingRegressor(max_iter=70,max_leaf_nodes=15,
                min_samples_leaf=60,early_stopping=False,random_state=42)}


def fit_models(train, features=FEATURES, half_life_days=None):
    train = train[train.games>0]
    weights = None
    if half_life_days is not None:
        age = train.day.max() - train.day.to_numpy()
        weights = np.exp(-np.log(2) * age / half_life_days)
    result = {}
    for name,model in models().items():
        fit_options = {}
        if weights is not None:
            fit_options["ridge__sample_weight" if name == "ridge"
                         else "sample_weight"] = weights
        model.fit(train[features],train.target/train.games,**fit_options)
        result[name] = model
    return result


def model_predictions(train, other, features=FEATURES, half_life_days=None):
    return {name: model.predict(other[features])
            for name, model in fit_models(train, features, half_life_days).items()}


def predictions(train, other):
    result = {"last5":other.recent.to_numpy(),"last15":other.long.to_numpy()}
    result.update(model_predictions(train, other))
    return result


def feature_challengers(train, other):
    experiments = (
        ("extended", EXTENDED_FEATURES, None),
        ("decay_180d", FEATURES, 180),
        ("decay_365d", FEATURES, 365),
    )
    return {
        f"{label}_{model}": rate
        for label, features, half_life in experiments
        for model, rate in model_predictions(train, other, features, half_life).items()
    }


def conformal_radius(errors, coverage=0.8):
    errors = np.asarray(errors, dtype=float)
    if not len(errors):
        raise ValueError("At least one calibration error is required")
    quantile = min(1, np.ceil(coverage * (len(errors) + 1)) / len(errors))
    return float(np.quantile(errors, quantile, method="higher"))


def volatility_groups(values, cutpoints):
    values = np.asarray(values, dtype=float)
    groups = np.full(len(values), "unknown", dtype=object)
    valid = np.isfinite(values)
    groups[valid & (values < cutpoints[0])] = "low"
    groups[valid & (values >= cutpoints[0]) & (values < cutpoints[1])] = "mid"
    groups[valid & (values >= cutpoints[1])] = "high"
    return groups


def volatility_interval_radii(calibration_volatility, errors, forecast_volatility,
                               min_group=100):
    calibration_volatility = np.asarray(calibration_volatility, dtype=float)
    errors = np.abs(np.asarray(errors, dtype=float))
    forecast_volatility = np.asarray(forecast_volatility, dtype=float)
    if len(calibration_volatility) != len(errors):
        raise ValueError("Calibration volatility and errors must have equal length")
    pooled_radius = conformal_radius(errors)
    valid = calibration_volatility[np.isfinite(calibration_volatility)]
    if not len(valid):
        return {
            "cutpoints": [float("nan"), float("nan")],
            "calibration_group_sizes": {"low": 0, "mid": 0, "high": 0},
            "group_radii": {"low": pooled_radius, "mid": pooled_radius,
                            "high": pooled_radius},
            "forecast_groups": np.full(len(forecast_volatility), "unknown", dtype=object),
            "forecast_radii": np.full(len(forecast_volatility), pooled_radius),
            "pooled_radius": pooled_radius,
        }
    cutpoints = np.quantile(valid, [1 / 3, 2 / 3])
    calibration_groups = volatility_groups(calibration_volatility, cutpoints)
    forecast_groups = volatility_groups(forecast_volatility, cutpoints)
    group_sizes = {}
    group_radii = {}
    for group in ("low", "mid", "high"):
        group_errors = errors[calibration_groups == group]
        group_sizes[group] = len(group_errors)
        group_radii[group] = (
            conformal_radius(group_errors) if len(group_errors) >= min_group
            else pooled_radius)
    forecast_radii = np.array([
        group_radii.get(group, pooled_radius) for group in forecast_groups
    ])
    return {
        "cutpoints": [float(value) for value in cutpoints],
        "calibration_group_sizes": group_sizes,
        "group_radii": group_radii,
        "forecast_groups": forecast_groups,
        "forecast_radii": forecast_radii,
        "pooled_radius": pooled_radius,
    }


def baseline_rates(rows, config):
    if config["estimator"] is not None:
        return config["estimator"].predict(rows[FEATURES])
    return rows[{"last5": "recent", "last15": "long"}[config["selected"]]].to_numpy()


def predict_live(live, config):
    live = live.copy()
    live["forecast"] = baseline_rates(live, config) * live.games
    personalized = config["cutpoints"] is not None
    if personalized:
        live["uncertainty_group"] = volatility_groups(live.volatility15, config["cutpoints"])
        radii = live["uncertainty_group"].map(config["group_radii"]).fillna(config["radius"])
    else:
        live["uncertainty_group"] = "pooled"
        radii = config["radius"]
    live["interval_method"] = "volatility-calibrated" if personalized else "pooled"
    live["uncertainty_half_width"] = np.where(live.games, radii, 0)
    live["lower80"] = live.forecast - live.uncertainty_half_width
    live["upper80"] = live.forecast + live.uncertainty_half_width
    return live


def evaluate(rows, opportunity_model=None, test_start=None, fitted=None):
    past = rows[~rows.live]
    days = np.sort(past.day.unique())
    validation, calibration, test = days[[int(len(days)*p) for p in (.45,.64,.8)]]
    if test_start is not None:
        test = test_start
        # Leave four weekly origins before the test for calibration and the horizon embargo.
        eligible = days[days + int(rows.horizon.iloc[0]) <= test]
        calibration = eligible[-4]
    def earlier(cut):
        return past[past.day+past.horizon<=cut]
    valid = earlier(calibration).query("day >= @validation")
    preds = predictions(earlier(validation), valid)
    winner = min(preds,key=lambda k: np.abs(preds[k]*valid.pace-valid.target).mean())
    cal = earlier(test).query("day >= @calibration")
    hold = past[past.day>=test]
    train = earlier(calibration)
    other = pd.concat([cal, hold])
    estimators = fit_models(train)
    pred = {"last5": other.recent.to_numpy(), "last15": other.long.to_numpy()}
    pred.update({name: model.predict(other[FEATURES]) for name, model in estimators.items()})
    scores = []
    for name, rates in pred.items():
        rate = rates[len(cal):len(cal)+len(hold)]
        error = rate*hold.pace-hold.target
        scores.append(dict(model=name,mae=abs(error).mean(),rmse=np.sqrt((error**2).mean()),
                           conditional_mae=abs(rate*hold.games-hold.target).mean()))
    rates = pred[winner]
    deviations = abs(cal.target-rates[:len(cal)]*cal.games)
    radius = conformal_radius(deviations)
    held = rates[len(cal):len(cal)+len(hold)]*hold.games
    horizon = int(rows.horizon.iloc[0])
    volatility_intervals = volatility_interval_radii(
        cal.volatility15, deviations, hold.volatility15)
    candidate_radii = volatility_intervals["forecast_radii"]
    candidate_groups = volatility_intervals["forecast_groups"]
    candidate_coverage = (
        abs(held-hold.target) <= candidate_radii).mean()
    candidate_group_check = {}
    for group in ("low", "mid", "high"):
        mask = candidate_groups == group
        candidate_group_check[group] = dict(
            rows=int(mask.sum()),
            coverage=float((abs(held[mask]-hold.target.to_numpy()[mask])
                            <= candidate_radii[mask]).mean()) if mask.any() else None,
            half_width=float(candidate_radii[mask].mean()) if mask.any() else None)
    apply_personalized = horizon == 14
    selected_radii = candidate_radii if apply_personalized else np.full(len(hold), radius)
    selected_coverage = (abs(held-hold.target) <= selected_radii).mean()
    group_radii = volatility_intervals["group_radii"]
    config = dict(selected=winner, estimator=estimators.get(winner), radius=radius,
                  cutpoints=volatility_intervals["cutpoints"] if apply_personalized else None,
                  group_radii=group_radii)
    if fitted is not None:
        fitted.update(config)
    live = predict_live(rows[rows.live], config)
    trend_check = {}
    for label, group in hold[hold.games>0].groupby("trend"):
        gain = group.target/group.games - (group.recent-group.delta_fp)
        trend_check[label] = dict(rows=len(group), future_gain_rate=(gain>0).mean(),
                                  median_gain=float(gain.median()))
    change_check = {}
    for feature in ("role_shift", "production_shift"):
        change_check[feature] = {}
        for label, group in hold[hold.games>0].groupby(feature):
            gain = group.target/group.games - group.long
            direction = (
                1 if label in ("role increase", "production increase") else
                -1 if label in ("role decrease", "production decrease") else 0)
            change_check[feature][label] = dict(
                rows=len(group), median_future_change=float(gain.median()),
                future_change_positive_rate=float((gain > 0).mean()),
                directional_persistence_rate=(
                    float((gain * direction > 0).mean()) if direction else None))
    validation_baseline_mae = abs(
        preds[winner]*valid.pace-valid.target).mean()
    test_baseline_mae = abs(
        pred[winner][len(cal):len(cal)+len(hold)]*hold.pace-hold.target).mean()
    challenger_results = []
    challenger_valid = feature_challengers(earlier(validation), valid)
    challenger_hold = feature_challengers(train, hold)
    for name, valid_rates in challenger_valid.items():
        validation_mae = abs(valid_rates*valid.pace-valid.target).mean()
        test_mae = abs(challenger_hold[name]*hold.pace-hold.target).mean()
        challenger_results.append(dict(
            model=name, validation_mae=float(validation_mae), test_mae=float(test_mae),
            validation_delta=float(validation_mae-validation_baseline_mae),
            test_delta=float(test_mae-test_baseline_mae)))
    report = dict(trend_check=trend_check, selected=winner,test_rows=len(hold),test_origins=int(hold.day.nunique()),
        change_check=change_check, model_challengers=challenger_results,
        validation_baseline_mae=float(validation_baseline_mae),
        test_baseline_mae=float(test_baseline_mae),
        radius=radius, pooled_coverage=float((abs(held-hold.target)<=radius).mean()),
        coverage=float(selected_coverage),
        volatility_interval_experiment=dict(
            applied=apply_personalized,
            method="volatility tertiles" if apply_personalized else "not applied",
            calibration_group_sizes=volatility_intervals["calibration_group_sizes"],
            calibration_half_widths=volatility_intervals["group_radii"],
            test_coverage=float(candidate_coverage),
            test_mean_half_width=float(candidate_radii.mean()),
            test_groups=candidate_group_check),
        models=scores,
        boundaries=[str(pd.Timestamp("1970-01-01")+pd.Timedelta(days=int(d)))[:10] for d in (validation,calibration,test)])
    if opportunity_model is not None:
        report["opportunity_replay"] = opportunity_model.replay(
            hold.assign(baseline_forecast=held, radius=selected_radii))
    return live, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",type=Path,default=Path("data/fantasy.sqlite"))
    parser.add_argument("--out",type=Path,default=Path("data/forecasts"))
    parser.add_argument("--model-cache", type=Path, help="Local fitted model file (default: in --out)")
    parser.add_argument("--assess-retraining", action="store_true",
                        help="Compare a challenger against the active model on fresh, mature origins")
    args=parser.parse_args()
    now=datetime.now(ZoneInfo("America/New_York"))
    today=now.date().toordinal()-datetime(1970,1,1).toordinal()
    with closing(sqlite3.connect(args.db.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        db.execute("BEGIN")
        snap=db.execute("""SELECT id, scoring_json, observed_at FROM league_snapshots
            WHERE league_id=1099215579 AND team_id=5 AND season=2027
              AND julianday(observed_at) < julianday(?)
            ORDER BY observed_at DESC, id DESC LIMIT 1""", (now.isoformat(),)).fetchone()
        if not snap:
            parser.error("Sync the private league first")
        games=pd.read_sql("SELECT * FROM games WHERE listed",db)
        tipoffs = pd.to_datetime(games.tipoff, utc=True)
        games["day"] = tipoffs.dt.tz_convert("America/New_York").dt.date.map(
            lambda d: d.toordinal() - 719163)
        if games.loc[games.final.eq(1) & games.day.lt(today), "box_fetched_at"].isna().any():
            parser.error("Sync missing final box scores from previous days first")
        games.loc[games.status.eq("STATUS_SCHEDULED") & tipoffs.le(now), "status"] = "LEAD_TIME_PASSED"
        players=pd.read_sql("SELECT * FROM player_games",db).merge(
            games[["game_id","season","day","tipoff"]]).sort_values(["day","game_id"])
        players["fp"]=score(players,json.loads(snap[1]))
        pool=pd.read_sql("SELECT player_id,player,status AS availability,injury_status FROM fantasy_players WHERE snapshot_id=?",db,params=(snap[0],))
        roster_table = db.execute("""
            SELECT 1 FROM sqlite_master WHERE type='table' AND name='fantasy_roster_entries'
        """).fetchone()
        designation_rows = "SELECT snapshot_id, player_id, injury_status FROM fantasy_players"
        injury_pool = pool
        if roster_table:
            designation_rows += """
                UNION ALL SELECT snapshot_id, player_id, injury_status FROM fantasy_roster_entries
            """
            opponent_tags = pd.read_sql("""
                SELECT player_id, player, injury_status FROM fantasy_roster_entries
                WHERE snapshot_id=? AND team_id<>5
            """, db, params=(snap[0],))
            injury_pool = pd.concat([pool, opponent_tags])
        risky_tags = [tag for tag, probability in SEVERITY.items() if probability < 1]
        placeholders = ",".join("?" for _ in risky_tags)
        recent_designations = {row[0] for row in db.execute(f"""
            SELECT DISTINCT f.player_id FROM ({designation_rows}) f
            JOIN league_snapshots s ON s.id=f.snapshot_id
            WHERE s.league_id=1099215579 AND s.team_id=5 AND s.season=2027
              AND julianday(s.observed_at) < julianday(?)
              AND julianday(s.observed_at) >= julianday(?)
              AND lower(replace(replace(f.injury_status, '_', ' '), '-', ' ')) IN ({placeholders})
            """, (snap[2], (now - FRESHNESS).isoformat(), *risky_tags))}
        opportunity = OpportunityModel(prepare_boxes(players), games, InjuryHistory(db))
        reports, feed_at = opportunity.live_reports(
            2027, pd.Timestamp(now), injury_pool, snap[2], recent_designations)
        reported_game_check = opportunity.reported_game_check()
    model_path = args.model_cache or args.out / "model.joblib"
    cache_key = json.dumps(sorted(scoring_weights(json.loads(snap[1]))))
    model_path.parent.mkdir(parents=True, exist_ok=True)
    with model_path.with_suffix(model_path.suffix + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        active = load_cache(model_path, cache_key)
        if active and datetime.fromisoformat(active["version"]) > now:
            parser.error("A newer model was initialized after this forecast started. Retry the forecast.")
        cache, decision = refresh_models(
            active, today, now, args.assess_retraining,
            lambda: samples(games, players, today), evaluate, predict_live, opportunity)
        if cache is not active:
            save_cache(model_path, cache, cache_key)
    report = {**cache["evaluation"], "model": {"version": cache["version"], "assessment": decision}}
    report["opportunity"] = {"injury_report_replay": reported_game_check,
                             "injury_feed_observed_at": feed_at}
    live = samples(games, players, today, live_only=True)
    outputs = [predict_live(rows, cache["models"][int(h)]) for h, rows in live.groupby("horizon")]
    daily = []
    contextual = opportunity.adjust_live(pd.concat(outputs), 2027, today, reports, daily)
    out = contextual.merge(pool.drop(columns="player"), on="player_id", how="inner")
    if out.empty:
        parser.error("No live pool players have a usable NBA team and rotation")
    out["as_of_date"] = now.date().isoformat()
    out["forecast_at"] = now.isoformat()
    out["league_snapshot_id"] = snap[0]
    role_signal = out.opportunity.isin([TEMPORARY, SUSTAINABLE, WATCH])
    out["emerging_candidate"] = (
        (role_signal | out.trend.eq("supported rise")) & ~out.injury_review
        & out.opportunity.ne(PRESSURE) & out.games.gt(0)
        & out.availability.isin(["FREEAGENT", "WAIVERS"]))
    args.out.mkdir(parents=True,exist_ok=True)
    out.drop(columns=["target","live"]).sort_values(["horizon","forecast"],ascending=[True,False]).to_csv(args.out/"players.csv",index=False)
    pd.DataFrame(daily, columns=["player_id", "nba_team_id", "game_id", "tipoff", "points",
                                 "play_probability"]).assign(
        forecast_at=now.isoformat(), league_snapshot_id=snap[0]).to_csv(
            args.out/"daily_games.csv", index=False)
    injury_watch(contextual, reports).to_csv(args.out/"injury_watch.csv", index=False)
    (args.out/"evaluation.json").write_text(json.dumps(report,indent=2))
    print(json.dumps(report,indent=2),flush=True)

if __name__=="__main__":
    main()
