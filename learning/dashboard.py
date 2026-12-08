"""Read learning history and verify the host refresh schedule."""
from datetime import datetime
import os
import subprocess
import sys

from . import LABEL
from .digest import DEFAULT_ZONE, daily_summary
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


def scheduled_refresh(folder, root):
    if sys.platform != "darwin":
        return "Hourly macOS refresh status is available on the host Mac."
    try:
        job = subprocess.run(["/bin/launchctl", "print", f"gui/{os.getuid()}/{LABEL}"],
                             capture_output=True, text=True, timeout=2, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return "Hourly refresh schedule could not be verified."
    settings = {line.strip() for line in job.stdout.splitlines()}
    if (job.returncode == 0 and str(folder.resolve()) in settings
            and f"working directory = {root}" in settings and '"Minute" => 15' in settings):
        return "Hourly refresh scheduled at minute 15 while the macOS session is available."
    return "Hourly macOS refresh job for this data directory was not detected."
