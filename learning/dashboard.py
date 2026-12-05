"""Render the daily digest, alerts and live evaluation in Streamlit."""
from datetime import datetime
import streamlit as st

from .digest import DEFAULT_ZONE, daily_summary, markdown
from .history import NBA
from .metrics import evaluate


def read_learning(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='learning_runs'").fetchone():
        return {}
    now = datetime.now(DEFAULT_ZONE)
    alerts = db.execute("""
        SELECT observed_at, kind, message FROM learning_alerts ORDER BY id DESC LIMIT 25
    """).fetchall()
    return {"summary": daily_summary(db, now, DEFAULT_ZONE),
            "metrics": evaluate(db, now.astimezone(NBA).date()),
            "alerts": [dict(row) for row in alerts]}


def show_learning(learning, status):
    if status:
        st.caption(f"Latest refresh {status['state']} · "
                   f"{status.get('finished_at', status['started_at'])}")
        if status["state"] in ("failed", "partial"):
            with st.expander("Refresh error"):
                st.code(status["error"])
    summary = learning.get("summary")
    if not summary:
        st.info("Run a learning refresh to start collecting forecasts, advice and alerts.")
        return
    st.markdown(markdown(summary))
    st.subheader("Alert history")
    if learning["alerts"]:
        st.dataframe(learning["alerts"], hide_index=True)
    else:
        st.caption("No material changes have been recorded.")
    st.subheader("Live forecast and recommendation outcomes")
    for horizon, report in learning["metrics"]["horizons"].items():
        with st.expander(f"{horizon}-day horizon", expanded=horizon == 14):
            calibration = report["calibration"]
            st.caption(f"{report['mature_unresolved']} player forecasts have reached the horizon "
                       "and are awaiting complete game evidence.")
            if calibration:
                first, second, third = st.columns(3)
                first.metric("Forecast MAE", f"{calibration['mae']:.1f} pts")
                second.metric("80% interval coverage", f"{calibration['coverage80']:.1%}")
                third.metric("Forecast bias", f"{calibration['bias']:+.1f} pts")
                availability = calibration["availability_brier"]
                st.caption(f"{calibration['rows']:,} settled forecasts over {calibration['origins']} daily origins.")
                if availability is not None:
                    st.caption(f"Availability Brier score {availability:.3f} "
                               f"over {calibration['availability_games']:,} forecast game observations.")
            else:
                st.caption("Calibration appears after the first forecasts reach this horizon.")
            drift = report["drift"]
            if drift["flags"]:
                st.warning(" · ".join(drift["flags"]))
            if drift["reference"]:
                st.caption(f"Recent / reference absolute error per scheduled game "
                           f"{drift['recent']['mae_per_scheduled_game']:.2f} / "
                           f"{drift['reference']['mae_per_scheduled_game']:.2f} points.")
            if report["evaluated_swaps"]:
                st.write(f"{report['evaluated_swaps']} evaluated suggestions averaged "
                         f"{report['mean_observed_gain']:+.1f} observed points per swap "
                         f"({report['positive_gain_rate']:.0%} positive, "
                         f"{report['gain_mae']:.1f} points gain MAE).")
            st.caption("Swap gain compares the players’ observed box-score totals under the issued scoring rules.")
    if learning["metrics"]["recent_swaps"]:
        st.dataframe(learning["metrics"]["recent_swaps"], hide_index=True)
    assessment = summary["assessment"]
    st.caption(f"Model assessment · {assessment['status']}")
    if assessment.get("comparison"):
        st.dataframe([{"horizon": horizon, **result}
                      for horizon, result in assessment["comparison"].items()], hide_index=True)
