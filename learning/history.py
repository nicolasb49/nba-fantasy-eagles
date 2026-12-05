"""Archive issued advice and reconcile it against the original NBA opportunities."""
from collections import defaultdict
import csv
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
from zoneinfo import ZoneInfo
import zlib

from forecast.__main__ import scoring_weights
from .alerts import signals, record_alerts


NBA = ZoneInfo("America/New_York")


def read_csv(path):
    with path.open(newline="") as stream:
        return list(csv.DictReader(stream))


def connect(db):
    db.executescript(Path(__file__).with_name("schema.sql").read_text())


def archive(db, forecasts, report):
    players = read_csv(forecasts / "players.csv")
    games = read_csv(forecasts / "daily_games.csv")
    injuries = read_csv(forecasts / "injury_watch.csv")
    evaluation = json.loads((forecasts / "evaluation.json").read_text())
    model = evaluation["model"]
    stamp, snapshot = report["forecast_at"], report["league_snapshot_id"]
    issued = datetime.fromisoformat(stamp)
    nba_day = issued.astimezone(NBA).date()
    if not players or any((row["forecast_at"], int(row["league_snapshot_id"])) != (stamp, snapshot)
                          for row in players + games):
        raise ValueError("Archive inputs disagree on forecast timestamp or league snapshot")
    for row in [evaluation, *injuries]:
        if "forecast_at" in row and (row["forecast_at"], int(row["league_snapshot_id"])) != (stamp, snapshot):
            raise ValueError("The evaluation or injury report came from a different forecast")

    pool = {row["player_id"]: row for row in players if int(row["horizon"]) == 14}
    scheduled = []
    counts = defaultdict(int)
    for game in games:
        player_id = game["player_id"]
        if player_id not in pool:
            continue
        tipoff = datetime.fromisoformat(game["tipoff"])
        game_day = tipoff.astimezone(NBA).date()
        if (tipoff <= issued or (game_day - nba_day).days not in range(14)
                or game["nba_team_id"] != pool[player_id]["team_id"]):
            raise ValueError("Invalid frozen NBA game for archived forecast")
        scheduled.append((player_id, game["game_id"], game_day.isoformat(),
                          game["points"], game["play_probability"]))
        for horizon in (7, 14):
            counts[player_id, horizon] += (game_day - nba_day).days < horizon
    for player in players:
        if counts[player["player_id"], int(player["horizon"])] != int(player["games"]):
            raise ValueError("Horizon forecast does not match the frozen game count")

    roster = db.execute("""
        SELECT player_id, player, injury_status FROM fantasy_players WHERE snapshot_id=? AND status='ROSTER'
    """, (snapshot,)).fetchall()
    current_signals = signals(pool, injuries, roster, report)
    with db:
        cursor = db.execute("""
            INSERT INTO learning_runs(forecast_at, local_day, league_snapshot_id, model_version,
                                      assessment_json, recommendations_json, signals_json)
            VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(forecast_at) DO NOTHING
        """, (stamp, nba_day.isoformat(), snapshot, model["version"], json.dumps(model["assessment"]),
              json.dumps(report), json.dumps(current_signals)))
        if not cursor.rowcount:
            return cursor.rowcount
        run_id = cursor.lastrowid
        db.executemany("""
            INSERT INTO learning_predictions(run_id, player_id, horizon, team_id, games,
                                             points, lower80, upper80, payload_zlib)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, ((run_id, row["player_id"], row["horizon"], row["team_id"], row["games"],
              row["forecast"], row["lower80"], row["upper80"],
              zlib.compress(json.dumps(row).encode(), level=1)) for row in players))
        db.executemany("INSERT INTO learning_games VALUES (?, ?, ?, ?, ?, ?)",
                       ((run_id, *game) for game in scheduled))
        record_alerts(db, run_id, issued, current_signals)
    return run_id


CANCELLED = "STATUS_CANCELED", "STATUS_CANCELLED"


def result(game, rules, issued, end):
    """Return fantasy points and an appearance flag, or None while evidence is incomplete."""
    if game["tipoff"] is None:
        return None
    tipoff = datetime.fromisoformat(game["tipoff"])
    if game["status"] in CANCELLED or tipoff.astimezone(NBA).date() >= end:
        return 0., None
    if not (game["final"] and game["box_fetched_at"]) or tipoff <= issued:
        return None
    if game["team_id"] not in (game["home_id"], game["away_id"]):
        return None
    if game["box_team"] is None and game["unidentified"]:
        return None
    if game["box_team"] != game["team_id"] or game["dnp"]:
        return 0., False
    if any(game[column] is None for column, _ in rules):
        return None
    return sum(game[column] * weight for column, weight in rules), True


def reconcile(db, now):
    today = now.astimezone(NBA).date()
    stamp = now.astimezone(timezone.utc).isoformat()
    # The collector reconciles recent source corrections. Keep unresolved windows open.
    due = db.execute("""
        SELECT p.run_id, p.player_id, p.horizon, p.games, p.actual, p.brier_sum, p.brier_games,
               r.forecast_at, r.local_day, s.scoring_json
        FROM learning_predictions p JOIN learning_runs r ON r.id=p.run_id
        JOIN league_snapshots s ON s.id=r.league_snapshot_id
        WHERE date(r.local_day, '+' || p.horizon || ' days') <= ?
          AND (p.actual IS NULL OR date(r.local_day, '+' || p.horizon || ' days') >= ?)
    """, (today.isoformat(), (today - timedelta(days=4)).isoformat())).fetchall()
    if not due:
        return
    games_by_prediction = defaultdict(list)
    for game in db.execute("""
        SELECT f.run_id, f.player_id, f.scheduled_day, f.probability, g.tipoff, g.final,
               g.status, g.box_fetched_at, g.home_id, g.away_id, p.team_id,
               b.team_id AS box_team, b.dnp, b.pts, b.blk, b.stl, b.ast, b.reb, b.turnovers,
               b.fga, b.ftm, b.fta, b.three_pm,
               EXISTS(SELECT 1 FROM unresolved_box_entries u
                      WHERE u.game_id=g.game_id AND u.team_id=p.team_id) AS unidentified
        FROM learning_games f JOIN learning_runs r ON r.id=f.run_id
        JOIN learning_predictions p ON p.run_id=f.run_id AND p.player_id=f.player_id AND p.horizon=14
        LEFT JOIN games g USING (game_id)
        LEFT JOIN player_games b ON b.game_id=g.game_id AND b.player_id=f.player_id
        WHERE r.local_day <= ?
          AND (p.actual IS NULL OR date(r.local_day, '+14 days') >= ?
               OR EXISTS(SELECT 1 FROM learning_predictions seven
                         WHERE seven.run_id=p.run_id AND seven.player_id=p.player_id
                           AND seven.horizon=7 AND seven.actual IS NULL))
    """, ((today - timedelta(days=7)).isoformat(), (today - timedelta(days=4)).isoformat())):
        games_by_prediction[game["run_id"], game["player_id"]].append(game)
    all_rules = {rules: tuple(scoring_weights(json.loads(rules)))
                 for rules in {row["scoring_json"] for row in due}}
    updates = []
    for row in due:
        run_id, player_id, horizon = row["run_id"], row["player_id"], row["horizon"]
        end = date.fromisoformat(row["local_day"]) + timedelta(days=horizon)
        issued = datetime.fromisoformat(row["forecast_at"])
        fixtures = [game for game in games_by_prediction[run_id, player_id]
                    if game["scheduled_day"] < end.isoformat()]
        pairs = [(game, result(game, all_rules[row["scoring_json"]], issued, end)) for game in fixtures]
        actual, brier_sum, scored_games = None, None, None
        if len(fixtures) == row["games"] and all(outcome is not None for _, outcome in pairs):
            actual = sum(outcome[0] for _, outcome in pairs)
            errors = [(game["probability"] - outcome[1]) ** 2 for game, outcome in pairs
                      if outcome[1] is not None]
            brier_sum, scored_games = sum(errors), len(errors)
        if (actual, brier_sum, scored_games) != (row["actual"], row["brier_sum"], row["brier_games"]):
            updates.append((actual, stamp, brier_sum, scored_games, run_id, player_id, horizon))
    with db:
        db.executemany("""
            UPDATE learning_predictions SET actual=?, evaluated_at=?, brier_sum=?, brier_games=?
            WHERE run_id=? AND player_id=? AND horizon=?
        """, updates)
