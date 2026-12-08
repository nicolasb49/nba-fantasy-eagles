from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import json
from pathlib import Path
import sqlite3

from . import league, public
from .http import SourceError


def connect(path):
    conn = sqlite3.connect(path, timeout=30)
    conn.executescript(Path(__file__).with_name("schema.sql").read_text())
    return conn


def save_schedule(db, season, rows):
    stamp = public.now()
    rows = list(rows)
    with db:
        db.execute("UPDATE games SET listed=0 WHERE season=?", (season,))
        db.executemany("""
            INSERT INTO games(game_id, season, tipoff, home_id, home, away_id, away,
                              status, final, listed, observed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            ON CONFLICT(game_id) DO UPDATE SET tipoff=excluded.tipoff, home_id=excluded.home_id,
                home=excluded.home, away_id=excluded.away_id, away=excluded.away,
                status=excluded.status, final=excluded.final, listed=1, observed_at=excluded.observed_at,
                box_fetched_at=CASE WHEN games.home_id=excluded.home_id AND games.away_id=excluded.away_id
                    AND games.final=excluded.final THEN games.box_fetched_at END
            """, ((*r, stamp) for r in rows))
        db.execute("INSERT OR REPLACE INTO schedule_sync VALUES (?, ?, ?)", (season, stamp, len(rows)))


def save_box(db, gid, box):
    rows, unresolved = box
    with db:
        db.execute("DELETE FROM player_games WHERE game_id=?", (gid,))
        db.executemany("INSERT INTO player_games VALUES (" + ",".join(["?"] * 23) + ")", rows)
        db.execute("DELETE FROM unresolved_box_entries WHERE game_id=?", (gid,))
        db.executemany("INSERT INTO unresolved_box_entries VALUES (?,?,?,?)", unresolved)
        db.execute("UPDATE games SET box_fetched_at=? WHERE game_id=?", (public.now(), gid))


def sync_games(db, season, today, force=False):
    previous = db.execute("SELECT fetched_at FROM schedule_sync WHERE season=?", (season,)).fetchone()
    archive = date(season, 7, 1)
    if force or not previous or date.fromisoformat(previous[0][:10]) < archive:
        save_schedule(db, season, public.schedule(season))
    since = (today - timedelta(days=3)).isoformat()
    pending = db.execute("""
        SELECT game_id, season, home_id, away_id FROM games
        WHERE season=? AND listed AND final AND (box_fetched_at IS NULL OR ?
            OR (tipoff >= ? AND substr(box_fetched_at,1,10) < ?)) ORDER BY tipoff, game_id
        """, (season, force, since, today.isoformat())).fetchall()
    failures = []
    saved = 0
    # Bound queued requests; commit one complete game at a time for crash recovery.
    with ThreadPoolExecutor(max_workers=3) as pool:
        for i in range(0, len(pending), 12):
            batch = [(g[0], pool.submit(public.boxscore, g)) for g in pending[i:i + 12]]
            for gid, result in batch:
                try:
                    save_box(db, gid, result.result())
                    saved += 1
                except (ValueError, KeyError, TypeError, IndexError, sqlite3.IntegrityError) as exc:
                    if len(failures) < 3:
                        failures.append(f"{gid} ({exc})")
            if saved and i % 120 == 0:
                print(f"{season}: saved {saved}/{len(pending)} pending box scores", flush=True)
    if failures:
        raise SourceError(f"{season}: {len(pending)-saved} missing updates, examples: {', '.join(failures)}")
    return f"{season}: saved {saved} box scores"


def sync_injuries(db, season):
    source_at, rows, *metadata = public.injury_report(season, metadata=True)
    latest = db.execute("SELECT source_at, id FROM injury_snapshots WHERE season=? ORDER BY id DESC LIMIT 1",
                        (season,)).fetchone()
    if latest and source_at < latest[0]:
        raise SourceError("Injury feed is older than the last snapshot")
    if latest and source_at == latest[0]:
        if metadata:
            with db:
                db.executemany("""
                    INSERT OR IGNORE INTO injury_report_metadata
                    SELECT ?,?,?,?,?,?,? WHERE EXISTS (
                        SELECT 1 FROM injuries WHERE snapshot_id=? AND report_id=?
                    )
                """, ((latest[1], *row, latest[1], row[0]) for row in metadata[0]))
        return f"{season}: injury feed already stored"
    with db:
        sid = db.execute("INSERT INTO injury_snapshots(observed_at,source_at,season) VALUES (?,?,?)",
                         (public.now(), source_at, season)).lastrowid
        db.executemany("INSERT INTO injuries VALUES (?,?,?,?,?,?,?,?)", ((sid, *row) for row in rows))
        if metadata:
            db.executemany("INSERT INTO injury_report_metadata VALUES (?,?,?,?,?,?,?)",
                           ((sid, *row) for row in metadata[0]))
    return f"{season}: saved {len(rows)} injury reports"


def sync_league(db, season, league_id, team_id):
    snapshot = league.league_snapshot(season, league_id, team_id)
    with db:
        sid = db.execute("""
            INSERT INTO league_snapshots(observed_at, league_id, season, team_id, period,
                settings_json, scoring_json) VALUES (?,?,?,?,?,?,?)
            """, (public.now(), league_id, season, team_id, snapshot.period,
                  json.dumps(snapshot.settings), json.dumps(snapshot.scoring))).lastrowid
        db.executemany("INSERT INTO fantasy_players VALUES (?,?,?,?,?,?,?)",
                       ((sid, *row) for row in snapshot.players))
        db.executemany("INSERT INTO fantasy_teams VALUES (?,?,?,?)",
                       ((sid, *row) for row in snapshot.teams))
        db.executemany("INSERT INTO fantasy_roster_entries VALUES (?,?,?,?,?,?,?)",
                       ((sid, *row) for row in snapshot.roster_entries))
        db.executemany("INSERT INTO fantasy_stream_players VALUES (?,?,?,?,?,?,?,?)",
                       ((sid, *row) for row in snapshot.stream_players))
    return (f"{season}: saved {len(snapshot.teams)} teams, "
            f"{len(snapshot.roster_entries)} roster assignments, "
            f"and {len(snapshot.players)} players in the roster and free-agent/waiver view")
