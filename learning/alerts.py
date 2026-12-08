"""Generate durable in-app alerts on material signal transitions."""
from datetime import timedelta, timezone
import json

from forecast.opportunity import NO_SIGNAL, SEVERITY, status_key
from recommendations.decision import decision_lines


def signals(pool, injury_watch, roster, report):
    summary = report["summary"]
    top = next(iter(summary["recommendations"]), None)
    owned = {str(pid): (name, designation) for pid, name, designation in roster}
    watch = {str(row["player_id"]) for row in summary["watchlist"] + summary["ranked_adds"]}
    decision = report.get("roster_decision")
    move = decision["move"] if decision else None
    if move:
        watch.update(str(action["player_id"]) for action in move["actions"])
    injury_rows = {row["player_id"]: row for row in injury_watch}
    current = {"injury": {}, "emerging": {}, "rotation": {}, "recommendation": {}}
    for pid in sorted(owned.keys() | watch, key=lambda pid: (pid not in owned, int(pid))):
        row = pool.get(pid, {})
        injury = injury_rows.get(pid, {})
        name = row.get("player") or injury.get("player") or owned.get(pid, (pid,))[0]
        designation = owned.get(pid, (None, row.get("injury_status")))[1]
        source = row.get("report") or injury.get("status") or designation
        status = status_key(source)
        severity = SEVERITY.get(status)
        if severity is not None and severity < 1:
            band = "out" if severity == 0 else "doubtful" if severity <= .2 else (
                "uncertain" if severity < .9 else "probable")
            current["injury"][pid] = [band, f"{name}: ESPN lists {status}."]
        elif severity == 1 or row.get("returning") == "True":
            current["injury"][pid] = ["active", f"{name}: active designation or observed return."]

        emerging = row.get("emerging_candidate") == "True"
        if emerging and pid not in owned:
            role = row["opportunity"]
            label = "supported production rise" if role == NO_SIGNAL else role
            current["emerging"][pid] = [label, f"Watch {name}: {label}, "
                                       f"{float(row['forecast']):.0f} projected points in 14 days."]
        if row.get("role_shift") in ("role increase", "role decrease") and int(row["games"]):
            shift = row["role_shift"]
            current["rotation"][pid] = [shift, f"{name}: {shift}, "
                                        f"{float(row['delta_minutes']):+.1f} recent minutes per opportunity."]
        elif row.get("opportunity") == "return pressure" and int(row["games"]):
            current["rotation"][pid] = ["return pressure", f"{name}: returning teammates may reduce minutes."]
    if move:
        actions = move["actions"]
        current["recommendation"]["top"] = [
            [[action["player_id"] for action in actions], [action["drop_player_id"] for action in actions],
             move["date"], decision["lineup_gain"], decision["win_gain_pp"]],
            " ".join(decision_lines(decision)),
        ]
    elif top and "roster_decision" not in report:
        current["recommendation"]["top"] = [
            [top["player_id"], top["drop_player_id"], top["type"], top["expected_gain_7d"],
             top["expected_gain_14d"]],
            f"Consider adding {top['player']} for {top['replaces']} "
            f"({top['expected_gain_7d']:+.1f} points in 7 days, {top['expected_gain_14d']:+.1f} in 14).",
        ]
    return current


def changed(before, after):
    if before[:3] != after[:3]:
        return True
    return any(abs(new - old) >= max(10, .25 * abs(old))
               for old, new in zip(before[3:], after[3:]))


def record_alerts(db, run_id, issued, current):
    previous = db.execute("SELECT signals_json FROM learning_runs WHERE id<? ORDER BY id DESC LIMIT 1",
                          (run_id,)).fetchone()
    previous = json.loads(previous[0]) if previous else {}
    stamp = issued.astimezone(timezone.utc).isoformat()
    recent_cutoff = (issued - timedelta(hours=48)).astimezone(timezone.utc).isoformat()
    alerts = []
    for kind, subjects in current.items():
        prior = previous.get(kind, {})
        if kind == "recommendation" and prior and not subjects:
            subjects = {"top": [[], "The previous add/drop is no longer the next roster move. Check the latest plan."]}
        for subject, (signal, message) in subjects.items():
            prior_signal = prior.get(subject, [None])[0]
            key = json.dumps(signal, separators=(",", ":"))
            if kind == "recommendation":
                latest = db.execute("""
                    SELECT signal FROM learning_alerts
                    WHERE kind=? AND subject=? ORDER BY id DESC LIMIT 1
                """, (kind, subject)).fetchone()
                if signal and latest and prior_signal and not changed(json.loads(latest[0]), signal):
                    continue
            elif signal == prior_signal:
                continue
            elif kind == "injury" and signal == "active" and prior_signal is None:
                # Silence may mean a missing feed entry. Only affirmative evidence can clear it.
                prior_alert = db.execute("""
                    SELECT signal FROM learning_alerts
                    WHERE kind='injury' AND subject=? ORDER BY id DESC LIMIT 1
                """, (subject,)).fetchone()
                if prior_alert is None or json.loads(prior_alert[0]) == "active":
                    continue
            duplicate = db.execute("""
                SELECT 1 FROM learning_alerts
                WHERE kind=? AND subject=? AND signal=? AND observed_at>=? LIMIT 1
            """, (kind, subject, key, recent_cutoff)).fetchone()
            if duplicate is None:
                alerts.append((run_id, stamp, kind, subject, key, message))
    db.executemany("""
        INSERT INTO learning_alerts(run_id, observed_at, kind, subject, signal, message)
        VALUES (?, ?, ?, ?, ?, ?)
    """, alerts)
