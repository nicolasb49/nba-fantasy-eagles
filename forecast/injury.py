"""Estimate status-conditioned availability from timestamped, resolved reports."""
from collections import defaultdict
from datetime import datetime, timedelta
import math
import re


UNCERTAIN = {"doubtful", "questionable", "day to day", "game time decision", "probable"}
ABSENT = {"out", "suspension", "suspended", "injured reserve", "inactive"}
ACTIVE = {"available", "active", "healthy", "normal"}


def normalize_status(status):
    key = re.sub(r"[^a-z]+", " ", str(status).lower()).strip()
    return {"dtd": "day to day", "gtd": "game time decision", "ir": "injured reserve",
            "suspended": "suspension"}.get(key, key)


def status_conflict(published, fantasy):
    observed, badge = normalize_status(published), normalize_status(fantasy)
    return ((observed in ABSENT and badge in ACTIVE | UNCERTAIN)
            or (badge in ABSENT and observed in ACTIVE | UNCERTAIN)
            or {observed, badge} == {"doubtful", "probable"})


def wilson_interval(successes, count):
    """Sampling uncertainty for an observed appearance rate."""
    center = successes / count
    z = 1.959963984540054
    shift = z * z / (2 * count)
    half = z * math.sqrt(center * (1 - center) / count + (z / (2 * count)) ** 2)
    scale = 1 + 2 * shift
    return max(0., (center + shift - half) / scale), min(1., (center + shift + half) / scale)


def _cohorts(cases):
    groups = defaultdict(list)
    for status, stamp, pid, played in cases:
        key = normalize_status(status)
        if key in UNCERTAIN:
            groups[key].append((stamp, pid, played))
    result = {}
    for key, rows in groups.items():
        days = len({stamp[:10] for stamp, _, _ in rows})
        players = len({pid for _, pid, _ in rows})
        if len(rows) >= 20 and days >= 5 and players >= 10:
            appearances = sum(played for _, _, played in rows)
            result[key] = {"rate": (appearances + .5) / (len(rows) + 1), "appearances": appearances,
                           "games": len(rows), "dates": days, "players": players}
    return result


class InjuryCalibration:
    def __init__(self, db):
        # A report has to have been observable before tipoff. A subsequent earlier appearance
        # can supersede an old injury entry that the feed still republishes.
        self.cases = db.execute("""
            WITH editions AS (
                SELECT g.*, (
                    SELECT s.id FROM injury_snapshots s WHERE s.season=g.season
                      AND julianday(s.observed_at)<julianday(g.tipoff)
                      AND julianday(s.source_at)<julianday(g.tipoff)
                      AND julianday(s.observed_at)>=julianday(g.tipoff)-1.5
                      AND julianday(s.source_at)>=julianday(g.tipoff)-1.5
                    ORDER BY julianday(s.observed_at) DESC, s.id DESC LIMIT 1
                ) AS edition
                FROM games g WHERE g.listed AND g.final AND g.box_fetched_at IS NOT NULL
                  AND g.tipoff > (SELECT min(observed_at) FROM injury_snapshots)
            ), reports AS (
                SELECT e.game_id,e.tipoff,e.box_fetched_at,i.player_id,i.team_id,i.status,i.reported_at,
                       row_number() OVER (PARTITION BY e.game_id,i.player_id
                           ORDER BY julianday(i.reported_at) DESC,i.report_id DESC) AS position
                FROM editions e JOIN injuries i ON i.snapshot_id=e.edition
                WHERE i.player_id IS NOT NULL AND i.team_id IN (e.home_id,e.away_id)
                  AND julianday(i.reported_at)<julianday(e.tipoff)
            )
            SELECT r.status,r.tipoff,r.player_id,coalesce(NOT p.dnp,0),r.box_fetched_at
            FROM reports r LEFT JOIN player_games p ON p.game_id=r.game_id AND p.player_id=r.player_id
            WHERE position=1 AND (p.team_id=r.team_id OR (p.player_id IS NULL AND NOT EXISTS (
                SELECT 1 FROM unresolved_box_entries u WHERE u.game_id=r.game_id AND u.team_id=r.team_id
            ) AND r.team_id = (
                SELECT old.team_id FROM player_games old JOIN games g USING(game_id)
                WHERE old.player_id=r.player_id AND julianday(g.tipoff)<julianday(r.tipoff)
                ORDER BY g.tipoff DESC LIMIT 1
            ))) AND NOT EXISTS (
                SELECT 1 FROM player_games old JOIN games g USING(game_id)
                WHERE old.player_id=r.player_id AND old.team_id=r.team_id AND NOT old.dnp
                  AND julianday(g.tipoff)>julianday(r.reported_at) AND julianday(g.tipoff)<julianday(r.tipoff)
            )
            ORDER BY r.tipoff
        """).fetchall()

    def before(self, cutoff):
        settled_before = cutoff - timedelta(days=1)
        return _cohorts(row[:4] for row in self.cases if datetime.fromisoformat(row[1]) < settled_before)

    def evaluate(self, incumbent):
        relevant = [row for row in self.cases if normalize_status(row[0]) in UNCERTAIN]
        days = sorted({row[1][:10] for row in relevant})
        if len(days) < 8:
            return {"eligible_cases": len(relevant), "holdout_cases": 0}
        cutoff = days[math.floor(len(days) * .70)]
        trained = _cohorts(row[:4] for row in relevant if row[1][:10] < cutoff)
        held = [(trained[key]["rate"], incumbent[key], played) for status, stamp, _, played, _ in relevant
                if stamp[:10] >= cutoff and (key := normalize_status(status)) in trained]
        if not held:
            return {"eligible_cases": len(relevant), "holdout_cases": 0}
        return {"eligible_cases": len(relevant), "holdout_cases": len(held), "holdout_start": cutoff,
                "estimated_brier": sum((model-y)**2 for model, _, y in held) / len(held),
                "incumbent_brier": sum((base-y)**2 for _, base, y in held) / len(held)}
