"""Refresh and evaluate the Fantasy Eagles decision pipeline on a local schedule."""
import argparse
from contextlib import closing
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import plistlib
import sqlite3
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory

from foundation import store
from recommendations.decision import decision_expired, matchup_decision
from streaming.preferences import MATCHUP_LIMITS, save_matchup_limit
from . import LABEL
from .digest import DEFAULT_ZONE, daily_summary, markdown
from .history import NBA, archive, connect, reconcile
from .metrics import evaluate


ROOT = Path(__file__).resolve().parents[1]


def atomic_text(path, contents):
    with NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(contents)
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def run_step(module, *args):
    print(f"Running {module}", flush=True)
    result = subprocess.run([sys.executable, "-m", module, *map(str, args)], cwd=ROOT,
                            capture_output=True, text=True, timeout=3600, check=False)
    if result.returncode:
        raise ValueError(f"{module} failed (exit {result.returncode}): "
                         f"{(result.stderr or result.stdout)[-3500:].strip()}")
    if module != "forecast" and result.stdout:
        print(result.stdout.strip(), flush=True)


def refresh(args):
    folder = args.data_dir
    requested_limit = getattr(args, "planning_limit", None)
    budget_args = (["--planning-limit", requested_limit, "--expected-matchup", args.expected_matchup]
                   if requested_limit is not None else [])
    db_path = folder / "fantasy.sqlite"
    db_arg = ["--db", db_path]
    if not args.skip_sync:
        run_step("foundation", "all", *db_arg)
    if not db_path.is_file():
        raise ValueError("Sync the ESPN database before refreshing forecasts")
    with closing(store.connect(db_path)) as db:
        db.row_factory = sqlite3.Row
        connect(db)
        now = datetime.now(NBA)
        reconcile(db, now)
        metrics = evaluate(db, now.date())
        with TemporaryDirectory(prefix=".learning-", dir=folder) as temp:
            stage = Path(temp)
            forecasts = stage / "forecasts"
            published = folder / "forecasts"
            assess = ["--assess-retraining"] if (args.assess_retraining or metrics["assess_retraining"]) else []
            run_step("forecast", *db_arg, "--out", forecasts,
                     "--model-cache", published / "model.joblib", *assess)
            report_args = [*db_arg, "--forecasts", forecasts]
            valuations = folder / "trades.json"
            errors = []
            if not args.skip_sync:
                try:
                    run_step("trades", *report_args, "--out", stage / "trades.json")
                    valuations = stage / "trades.json"
                except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
                    errors.append(str(exc))
            recommendations = stage / "recommendations.json"
            run_step("recommendations", *report_args, "--out", recommendations,
                     "--valuations", valuations)
            report = json.loads(recommendations.read_text())
            if not args.skip_sync or args.reports:
                try:
                    run_step("matchup", *report_args, "--valuations", valuations,
                             "--streaming-out", stage / "streaming.json", "--out", stage / "matchup.json",
                             *budget_args)
                except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
                    if requested_limit is not None:
                        raise
                    errors.append(str(exc))

            latest = db.execute("""
                SELECT id FROM league_snapshots
                WHERE league_id=? AND team_id=? AND season=?
                ORDER BY observed_at DESC, id DESC LIMIT 1
            """, tuple(report["league"][key] for key in ("league_id", "team_id", "season"))).fetchone()
            if latest is None or latest["id"] != report["league_snapshot_id"]:
                raise ValueError("The roster snapshot changed during the refresh. Run the refresh again.")
            version = (report["forecast_at"], report["league_snapshot_id"])
            artifacts = [recommendations]
            verified_plans = set()
            report["roster_decision"] = None
            for name in ("trades.json", "streaming.json", "matchup.json"):
                artifact = stage / name
                if not artifact.is_file():
                    continue
                try:
                    contents = json.loads(artifact.read_text())
                    if (contents["forecast_at"], contents["league_snapshot_id"]) != version:
                        raise ValueError("report belongs to a different forecast or league snapshot")
                    if requested_limit is not None and name in ("streaming.json", "matchup.json"):
                        plan = contents.get("current", contents)
                        if (plan["matchup"] != args.expected_matchup
                                or plan["acquisitions"]["matchup_limit"] != requested_limit):
                            raise ValueError("report does not match the selected matchup budget")
                    if name == "matchup.json":
                        decision = matchup_decision(contents)
                        if not decision_expired(decision, datetime.now(NBA)):
                            report["roster_decision"] = decision
                except (ValueError, KeyError, TypeError) as exc:
                    errors.append(f"{name} was held back: {exc}")
                    continue
                artifacts.append(artifact)
                if requested_limit is not None and name in ("streaming.json", "matchup.json"):
                    verified_plans.add(name)
            if requested_limit is not None:
                if verified_plans != {"streaming.json", "matchup.json"}:
                    raise ValueError("Could not verify both plans with the selected matchup budget")
                league = report["league"]
                save_matchup_limit(db, league["league_id"], league["season"], league["team_id"],
                                   args.expected_matchup, requested_limit)
            atomic_text(recommendations, json.dumps(report, indent=2) + "\n")
            archive(db, forecasts, report)
            published.mkdir(exist_ok=True)
            for path in forecasts.iterdir():
                path.replace(published / path.name)
            for artifact in artifacts:
                artifact.replace(folder / artifact.name)
            summary = daily_summary(db, datetime.now(DEFAULT_ZONE), DEFAULT_ZONE)
            atomic_text(folder / "daily-summary.md", markdown(summary))
            print(markdown(summary), flush=True)
            return errors


def launch_agent(folder):
    """Emit a launchd job using the currently selected Python interpreter."""
    return plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": [sys.executable, "-m", "learning", "--data-dir", str(folder)],
        "WorkingDirectory": str(ROOT),
        "RunAtLoad": True,
        "StartCalendarInterval": {"Minute": 15},
        "StandardOutPath": str(folder / "learning.log"),
        "StandardErrorPath": str(folder / "learning.log"),
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("refresh", "launch-agent"), nargs="?", default="refresh")
    parser.add_argument("--data-dir", type=Path,
                        default=Path(os.environ.get("FANTASY_DATA_DIR", ROOT / "data")))
    parser.add_argument("--skip-sync", action="store_true", help="Forecast from existing observations")
    parser.add_argument("--assess-retraining", action="store_true",
                        help="Request a challenger assessment when fresh outcomes support it")
    parser.add_argument("--reports", action="store_true",
                        help="Generate the live planning reports even with --skip-sync")
    parser.add_argument("--planning-limit", type=int, choices=MATCHUP_LIMITS, help="Set the total adds for this matchup")
    parser.add_argument("--expected-matchup", type=int, help="Current ESPN matchup for the planning limit")
    args = parser.parse_args()
    if ((args.planning_limit is None) != (args.expected_matchup is None)
            or args.expected_matchup is not None and (args.expected_matchup < 1 or args.skip_sync or args.action != "refresh")):
        parser.error("A planning limit and a positive matchup number require a full refresh")
    args.data_dir = args.data_dir.expanduser().resolve()
    if args.action == "launch-agent":
        sys.stdout.buffer.write(launch_agent(args.data_dir))
        return 0
    os.umask(0o077)
    args.data_dir.mkdir(parents=True, exist_ok=True)
    with (args.data_dir / "learning.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (fcntl.LOCK_NB if args.planning_limit is None else 0))
        except BlockingIOError:
            print("A learning refresh is already running.", file=sys.stderr)
            return 1
        status_file = args.data_dir / "learning-status.json"
        status = {"started_at": datetime.now(DEFAULT_ZONE).isoformat()}
        atomic_text(status_file, json.dumps({**status, "state": "running"}) + "\n")
        exit_code = 0
        try:
            errors = refresh(args)
            if errors:
                message = "Forecasts and advice were published. Some reports were unavailable:\n" + "\n".join(errors)
                status.update(state="partial", error=message)
                print(message, file=sys.stderr)
                exit_code = 2
            else:
                status["state"] = "completed"
        except (ValueError, KeyError, TypeError, OSError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
            status.update(state="failed", error=str(exc))
            print(str(exc), file=sys.stderr)
            exit_code = 1
        status["finished_at"] = datetime.now(DEFAULT_ZONE).isoformat()
        atomic_text(status_file, json.dumps(status, indent=2) + "\n")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
