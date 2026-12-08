"""Persist a planning limit for one league, team and matchup."""
from contextlib import closing
import sqlite3


MATCHUP_LIMITS = (2, 3, 4)
DEFAULT_MATCHUP_LIMIT = 3


def matchup_limit(path, league, season, team, matchup):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='matchup_planning_limits'").fetchone():
            return DEFAULT_MATCHUP_LIMIT
        row = db.execute("""
            SELECT total FROM matchup_planning_limits WHERE league_id=? AND season=? AND team_id=? AND matchup=?
        """, (league, season, team, matchup)).fetchone()
    return row[0] if row else DEFAULT_MATCHUP_LIMIT


def save_matchup_limit(db, league, season, team, matchup, total):
    with db:
        db.execute("""
            INSERT INTO matchup_planning_limits(league_id,season,team_id,matchup,total) VALUES (?,?,?,?,?)
            ON CONFLICT(league_id,season,team_id,matchup) DO UPDATE SET total=excluded.total
        """, (league, season, team, matchup, total))
