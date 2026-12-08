"""Model monitoring and historical evaluations for the dashboard."""
from contextlib import closing
import json
import sqlite3

import plotly.express as px

from forecast.model_cache import (COOLDOWN_DAYS, MAX_COVERAGE_LOSS, MIN_MAE_IMPROVEMENT,
                                  MIN_TEST_ROWS, TEST_ORIGINS)
from learning.dashboard import read_learning, scheduled_refresh

from .data import ROOT
from .ui import card, chart, code, details, local_time, metrics, note, number, panel, table


def read_status(folder):
    try:
        state = json.loads((folder / "learning-status.json").read_text())
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def overview(folder, status):
    try:
        with closing(sqlite3.connect((folder / "fantasy.sqlite").resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            learning = read_learning(db)
    except (OSError, sqlite3.Error, ValueError, KeyError) as exc:
        return {}, [note(f"Could not load learning history: {exc}", "error")]

    summary = learning.get("summary")
    schedule = scheduled_refresh(folder, ROOT)
    stamp = status.get("finished_at") or status.get("started_at")
    items = [note(schedule)]
    if stamp:
        items.append(note(f"Latest refresh {status['state']} · {local_time(stamp)}"))
    if status.get("error"):
        items.append(details("Refresh error", code(status["error"])))
    if not summary:
        return {}, [panel("Continuous learning", *items,
                          note("Run a learning refresh to start collecting forecasts, advice and alerts."))]
    results = learning["metrics"]
    assessment = summary["assessment"]
    items.append(metrics(card("Model active since", local_time(summary["model_version"], "%d %b %Y"),
                              local_time(summary["model_version"], "%H:%M %Z")),
                         card("Latest model assessment", assessment["status"].capitalize(),
                              local_time(assessment["at"]) if assessment.get("at") else "")))
    if results["assess_retraining"]:
        items.append(note("Forecast drift detected. A challenger is assessed when enough fresh outcomes are available.", "warning"))
    else:
        checked = sum(row["drift"]["ready"] for row in results["horizons"].values())
        items.append(note(f"No drift detected in {checked} of 2 forecast horizons with enough settled outcomes."
                          if checked else "Collecting settled forecasts before the first live drift check."))
    compare = assessment.get("comparison")
    items.append(details("When the model changes",
        note("Refreshes update forecasts using the latest games, injuries and schedule. An automatic model "
             "assessment becomes eligible when live accuracy or interval coverage deteriorates."),
        note(f"Assessments require a {COOLDOWN_DAYS}-day gap and {TEST_ORIGINS} new mature weekly origins. "
             f"A challenger needs at least {MIN_TEST_ROWS} test forecasts per horizon, at least "
             f"{MIN_MAE_IMPROVEMENT:.0%} lower error and no more than "
             f"{MAX_COVERAGE_LOSS * 100:g} percentage points of coverage loss in both horizons."),
        table([{"Horizon": horizon, **result} for horizon, result in compare.items()]) if compare else None))
    for horizon, group in results["horizons"].items():
        calibration = group["calibration"]
        readings = [note(f"{group['mature_unresolved']} forecasts have reached the horizon and are awaiting complete game evidence.")]
        if calibration:
            readings.extend([
                metrics(card("Forecast MAE", f"{calibration['mae']:.1f} pts"),
                        card("80% interval coverage", f"{calibration['coverage80']:.1%}"),
                        card("Forecast bias", f"{calibration['bias']:+.1f} pts")),
                note(f"{calibration['rows']:,} settled forecasts over {calibration['origins']} daily origins."),
            ])
            if calibration["availability_brier"] is not None:
                readings.append(note(f"Availability Brier score {calibration['availability_brier']:.3f} "
                                     f"over {calibration['availability_games']:,} forecast game observations."))
        else:
            readings.append(note("Calibration appears after the first forecasts reach this horizon."))
        drift = group["drift"]
        if drift["flags"]:
            readings.append(note(" · ".join(drift["flags"]), "warning"))
        if drift["reference"]:
            readings.append(note("Recent / reference absolute error per scheduled game "
                                 f"{drift['recent']['mae_per_scheduled_game']:.2f} / "
                                 f"{drift['reference']['mae_per_scheduled_game']:.2f} points."))
        if group["evaluated_swaps"]:
            readings.append(note(f"{group['evaluated_swaps']} evaluated player comparisons averaged "
                                 f"{group['mean_observed_gain']:+.1f} points per swap "
                                 f"({group['positive_gain_rate']:.0%} positive, {group['gain_mae']:.1f} points gain MAE)."))
        readings.append(note("Swap gain compares the players’ observed box-score totals for the forecast shortlist."))
        items.append(details(f"{horizon}-day live outcomes", *readings))
    if results["recent_swaps"]:
        items.append(details("Recent evaluated player comparisons", table(results["recent_swaps"])))
    alerts = [{**row, "observed_at": local_time(row["observed_at"])} for row in learning["alerts"]]
    return summary, [panel("Continuous learning", *items, anchor="learning"),
                     details("Alert history", table(alerts, search=True, empty="No material changes have been recorded."))]


def backtest(data, query):
    evaluation = data["evaluation"]
    if not evaluation:
        return [note("Update forecasts to build the historical backtest.", "info")]
    by_horizon = {horizon: evaluation.get(horizon, {}) for horizon in ("7", "14")}
    headline = []
    for horizon, report in by_horizon.items():
        name = report.get("selected")
        model = next((row for row in report.get("models", []) if row["model"] == name), {})
        items = [metrics(card("Selected model", name or "—"), card("Held-out MAE", number(model.get("mae")))),
                 note(f"{report.get('test_rows', 0):,} player-windows · {report.get('test_origins', 0)} held-out "
                      f"origins · 80% interval coverage {report.get('coverage', 0):.1%}")]
        if interval := report.get("volatility_interval_experiment"):
            items.append(note(f"Volatility-band experiment · {interval.get('test_coverage', 0):.1%} coverage, "
                              f"{number(interval.get('test_mean_half_width'))} point mean half-width "
                              f"({'applied' if interval.get('applied') else 'not applied'})."))
        if (replay := report.get("opportunity_replay", {})).get("rows"):
            items.append(note(f"Rotation replay MAE {number(replay['context_fp_mae'])} vs "
                              f"{number(replay['baseline_fp_mae'])} baseline across {replay['rows']:,} player-windows."))
        headline.append(panel(f"{horizon}-day backtest", *items))
    injury = evaluation.get("opportunity", {}).get("injury_report_replay")
    if injury is not None:
        count = injury["reported_player_games"]
        headline.append(panel("Injury report replay", note(
            f"{count:,} player-games · Brier score {number(injury['availability_brier'], 3)} vs "
            f"{number(injury['recent_participation_brier'], 3)} recent-participation baseline."
            if count else "No completed player-games had an eligible pregame injury report in the archive.")))
    blocks = list(headline)
    if rotation := evaluation.get("rotation_experiment"):
        rows = []
        for horizon, group in rotation["horizons"].items():
            for name, result in group.get("paired_by_estimator", {group.get("estimator", "—"): group}).items():
                rows.append({"Horizon": f"{horizon} days", "Estimator": name, "Status": group["status"],
                             "Holdout player-windows": group["test_rows"], "Holdout origins": group["tested_origins"],
                             "Existing MAE": result.get("baseline", {}).get("mae"),
                             "Rotation MAE": result.get("rotation", {}).get("mae"),
                             "Existing coverage": result.get("baseline", {}).get("coverage80"),
                             "Rotation coverage": result.get("rotation", {}).get("coverage80")})
        blocks.append(panel("Play-by-play feature comparison",
                            note(f"{rotation['validated_games']} games validated at evaluation time. "
                                 "The live fitted model still uses its existing features."),
                            table(rows, percents=("Existing coverage", "Rotation coverage"))))
    if calibration := evaluation.get("opportunity", {}).get("injury_status_calibration"):
        blocks.append(panel("Injury availability calibration",
                            note(f"{calibration['eligible_cases']} resolved uncertain designations. "
                                 f"{calibration['holdout_cases']} holdout estimates met sample requirements."),
                            note(f"Brier score {calibration['estimated_brier']:.3f} vs "
                                 f"{calibration['incumbent_brier']:.3f} for the previous fixed weights.")
                            if calibration["holdout_cases"] else None))
    models = [{"Horizon": f"{horizon} days", "Model": row["model"], "MAE": row["mae"], "RMSE": row["rmse"],
               "Conditional MAE": row["conditional_mae"]}
              for horizon, details in by_horizon.items() for row in details.get("models", [])]
    if models:
        blocks.append(panel("Held-out forecast MAE",
                            chart(px.bar(models, x="Model", y="MAE", color="Horizon", barmode="group")),
                            table(models)))
    trend = [{"Horizon": f"{horizon} days", "Trend": label, "Future gain rate": stats["future_gain_rate"],
              "Sample rows": stats["rows"]}
             for horizon, report in by_horizon.items() for label, stats in report.get("trend_check", {}).items()]
    if trend:
        figure = px.bar(trend, x="Trend", y="Future gain rate", color="Horizon", barmode="group")
        figure.update_yaxes(tickformat=".0%")
        blocks.append(panel("Historical trend persistence", chart(figure), table(trend, percents=("Future gain rate",))))
    change = [{"Horizon": f"{horizon} days", "Signal": signal, "Change": label, "Sample rows": stats["rows"],
               "Median future change": stats["median_future_change"],
               "Directional persistence": stats["directional_persistence_rate"]}
              for horizon, report in by_horizon.items() for signal, groups in report.get("change_check", {}).items()
              for label, stats in groups.items()]
    if change:
        blocks.append(panel("Role and production change persistence", table(change, percents=("Directional persistence",)),
                            note="Future per-team-game fantasy points versus the pre-origin 15-opportunity average."))
    blocks.append(note("Chronological holdout uses historical schedule pace where archived pregame schedules are unavailable."))
    return blocks
