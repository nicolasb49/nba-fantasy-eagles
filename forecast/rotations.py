"""Pregame features and observed teammate splits from validated NBA lineups."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from functools import lru_cache
import json
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd


NBA = ZoneInfo("America/New_York")
EPOCH = 719163
FEATURES = ("pbp_games", "pbp_minutes", "pbp_closing_minutes", "pbp_garbage_minutes", "pbp_team_margin_per48")
WINDOW = 28


def available(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='rotation_stints'").fetchone() is not None


@lru_cache(maxsize=8192)
def _lineup(value):
    return tuple(json.loads(value))


STINT_FIELDS = """g.game_id,g.season,g.tipoff,g.home_id,g.away_id,s.end_seconds-s.start_seconds,
                  s.closing,s.garbage,s.home_lineup,s.away_lineup,s.home_points,s.away_points"""


def _stint_query(where, *, fields=STINT_FIELDS):
    return f"""
        SELECT {fields} FROM rotation_stints s JOIN rotation_games r USING(game_id) JOIN games g USING(game_id)
        WHERE r.status='validated' AND r.box_fetched_at=g.box_fetched_at AND g.final AND g.listed
        {where} ORDER BY g.tipoff,g.game_id,s.stint
    """


class RotationFeatures:
    def __init__(self, db):
        self.by_player = defaultdict(list)
        self.replacements = defaultdict(list)
        self.games = set()
        if not available(db):
            return
        from itertools import groupby

        for gid, rows in groupby(db.execute(_stint_query("")), key=lambda row: row[0]):
            self.games.add(gid)
            values = defaultdict(lambda: np.zeros(4))
            for _, season, stamp, home, away, seconds, closing, garbage, a, b, points_a, points_b in rows:
                for team, roster, margin in ((home, a, points_a-points_b), (away, b, points_b-points_a)):
                    for pid in _lineup(roster):
                        values[team, pid] += (seconds, seconds * closing, seconds * garbage, margin)
            day = datetime.fromisoformat(stamp).astimezone(NBA).date().toordinal() - EPOCH
            for (team, pid), metrics in values.items():
                self.by_player[season, team, pid].append((day, metrics))
        for season, team, entered, exited, gid, stamp, count in db.execute("""
            SELECT g.season,s.team_id,s.entered,s.exited,s.game_id,g.tipoff,count(*)
            FROM rotation_substitutions s JOIN rotation_games r USING(game_id) JOIN games g USING(game_id)
            WHERE r.status='validated' AND r.box_fetched_at=g.box_fetched_at AND g.final AND g.listed
            GROUP BY s.game_id,s.team_id,s.entered,s.exited
        """):
            day = datetime.fromisoformat(stamp).astimezone(NBA).date().toordinal() - EPOCH
            self.replacements[season, team, entered, exited].append((day, gid, count))

    def add(self, rows):
        def at(season, team, pid, day):
            recent = [result for date, result in self.by_player.get((season, team, pid), ())
                      if day - WINDOW <= date < day]
            if len(recent) < 3:
                return len(recent), 0., 0., 0., 0.
            total = np.sum(recent, axis=0)
            return len(recent), *(total[:3] / (60 * len(recent))), total[3] * 2880 / max(total[0], 1)

        keys = ["season", "team_id", "player_id", "day"]
        cache = {key: at(*key) for key in rows[keys].drop_duplicates().itertuples(index=False, name=None)}
        values = [cache[key] for key in rows[keys].itertuples(index=False, name=None)]
        return rows.join(pd.DataFrame(values, columns=FEATURES, index=rows.index))

    def corroborate(self, rows):
        counts = []
        for row in rows.itertuples():
            games = Counter()
            driver_ids = getattr(row, "confirmed_absence_driver_ids", row.opportunity_driver_ids)
            for donor in (int(id_) for id_ in driver_ids.split(",") if id_):
                for day, gid, count in self.replacements.get((row.season, row.team_id, row.player_id, donor), ()):
                    if row.day - WINDOW <= day < row.day:
                        games[gid] += count
            counts.append((len(games), sum(games.values())))
        out = rows.copy()
        out["pbp_replacement_games"] = [games for games, _ in counts]
        out["pbp_direct_replacements"] = [swaps for _, swaps in counts]
        supported = out.confirmed_absence_driver & out.pbp_replacement_games.ge(2) & out.pbp_direct_replacements.ge(3)
        out.loc[supported & out.opportunity.eq("temporary vacancy"), "opportunity_confidence"] = "supported"
        return out


def teammate_box_splits(db, team_id, gids, pid, teammate, scoring):
    """Compare game-level production against explicit appearances and DNPs."""
    if not gids or not teammate or not scoring:
        return {}
    from .__main__ import score

    fantasy = {}
    marks = ",".join("?" for _ in gids)
    frame = pd.read_sql(f"""
        SELECT * FROM player_games WHERE team_id=? AND game_id IN ({marks})
          AND player_id IN (?,?)
    """, db, params=(team_id, *gids, pid, teammate))
    actor = frame[(frame.player_id == pid) & frame.dnp.eq(0)].copy()
    companion = set(frame.loc[frame.player_id.eq(teammate) & frame.dnp.eq(0), "game_id"])
    known_absent = set(frame.loc[frame.player_id.eq(teammate) & frame.dnp.eq(1), "game_id"])
    # Box absence comparisons only use explicit DNPs, not missing IDs or a different team stint.
    actor["fp"] = score(actor, scoring)
    for label, base in (("with", companion), ("without", known_absent)):
        data = actor.loc[actor.game_id.isin(base), "fp"]
        fantasy[label] = {"games": len(data), "fp": float(data.mean()) if len(data) else None}
    return fantasy


def rotation_profile(db, pid, cutoff, teammate=None, scoring=None):
    """Report observed minutes, lineups, replacement pairs and matched teammate splits."""
    if not available(db):
        return None
    team = db.execute("""
        SELECT p.team_id,g.season,p.player FROM player_games p JOIN games g USING(game_id)
        WHERE p.player_id=? AND g.final AND julianday(g.tipoff)<julianday(?)
        ORDER BY g.tipoff DESC LIMIT 1
    """, (pid, cutoff.isoformat())).fetchone()
    if not team:
        return None
    team_id, season, name = team
    recent = db.execute("""
        SELECT g.game_id,g.tipoff,g.home_id FROM games g JOIN rotation_games r USING(game_id)
        WHERE g.season=? AND g.final AND g.listed AND (g.home_id=? OR g.away_id=?)
          AND julianday(g.tipoff)<julianday(?) AND julianday(g.tipoff)>=julianday(?)
          AND r.status='validated' AND r.box_fetched_at=g.box_fetched_at
        ORDER BY g.tipoff DESC LIMIT 12
    """, (season, team_id, team_id, cutoff.isoformat(), (cutoff - timedelta(days=42)).isoformat())).fetchall()
    if not recent:
        return None
    gids = [row[0] for row in recent]
    marks = ",".join("?" for _ in gids)
    names = dict(db.execute(f"""
        SELECT player_id,player FROM player_games WHERE team_id=? AND game_id IN ({marks}) ORDER BY game_id
    """, (team_id, *gids)))
    if teammate == pid or teammate not in names:
        teammate = None
    used, lineups, closing_lineups = {}, Counter(), Counter()
    split = {"with": np.zeros(3), "without": np.zeros(3)}
    for gid, _, stamp, home, _, duration, closing, garbage, hs, aws, hp, ap in db.execute(
        _stint_query(f"AND g.game_id IN ({marks})"), gids
    ):
        lineup = _lineup(hs if home == team_id else aws)
        if pid not in lineup:
            continue
        row = used.setdefault(gid, [stamp[:10], 0., 0., 0.])
        row[1] += duration
        row[2] += closing * duration
        row[3] += garbage * duration
        lineups[lineup] += duration
        if closing:
            closing_lineups[lineup] += duration
        if teammate:
            split["with" if teammate in lineup else "without"] += (
                duration, hp if home == team_id else ap, ap if home == team_id else hp)
    replacements = list(db.execute(f"""
        SELECT entered,exited,count(*) FROM rotation_substitutions WHERE team_id=? AND game_id IN ({marks})
        AND (entered=? OR exited=?) GROUP BY entered,exited ORDER BY count(*) DESC,entered,exited LIMIT 8
    """, (team_id, *gids, pid, pid)))
    fantasy = teammate_box_splits(db, team_id, gids, pid, teammate, scoring)
    def top(groups):
        return [{"Lineup": " · ".join(names.get(player, str(player)) for player in five),
                 "Minutes": round(seconds / 60, 1)}
                for five, seconds in groups.most_common(5) if seconds]

    return {
        "player": name, "team_games": len(gids), "appearances": len(used), "teammates": {
            player: label for player, label in sorted(names.items(), key=lambda item: item[1]) if player != pid},
        "lineups": top(lineups), "closing_lineups": top(closing_lineups),
        "minutes": [{"Date": row[0], "Total minutes": round(row[1] / 60, 1),
                     "Closing minutes": round(row[2] / 60, 1), "Garbage minutes": round(row[3] / 60, 1)}
                    for row in reversed(list(used.values()))],
        "replacements": [{"Entered": names.get(entered, str(entered)), "Exited": names.get(exited, str(exited)),
                          "Substitutions": count} for entered, exited, count in replacements],
        "teammate": names.get(teammate), "on_off": [{
            "Teammate": label.capitalize(), "Shared situation minutes": round(seconds / 60, 1),
            "Team points / 48": round(points * 2880 / seconds, 1) if seconds >= 600 else None,
            "Team margin / 48": round((points-allowed) * 2880 / seconds, 1) if seconds >= 600 else None,
            "Player fantasy points / appearance": fantasy.get(label, {}).get("fp"),
            "Fantasy box sample": fantasy.get(label, {}).get("games"),
        } for label, (seconds, points, allowed) in split.items()] if teammate else [],
        "source_url": f"https://www.espn.com/nba/game/_/gameId/{gids[0]}",
        "observed_at": recent[0][1],
    }
