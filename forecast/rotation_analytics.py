"""Read-only, game-filtered analytics over the verified play-by-play archive."""
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime

from .rotations import NBA, _lineup, _stint_query, available, teammate_box_splits


SITUATIONS = {"all": "All situations", "closing": "Competitive closing",
              "garbage": "Garbage time", "other": "Other minutes"}


@dataclass(frozen=True)
class Game:
    id: int
    day: str
    home: int
    away: int
    matchup: str

    @property
    def label(self):
        return f"{self.day} · {self.matchup}"


@dataclass(frozen=True)
class Stint:
    period: int
    start: float
    end: float
    lineup: tuple
    situation: str
    margin: int
    scored: int
    allowed: int

    @property
    def seconds(self):
        return self.end - self.start


def game_length(period):
    return 720 if period <= 4 else 300


def period_start(period):
    return min(period - 1, 4) * 720 + max(0, period - 5) * 300


class Archive:
    def __init__(self, db, now):
        self.db = db
        self.teams = {}
        self.games = []
        if not available(db):
            return
        for gid, tipoff, home, home_name, away, away_name in db.execute("""
            SELECT g.game_id,g.tipoff,g.home_id,g.home,g.away_id,g.away FROM games g
            JOIN rotation_games r USING(game_id)
            WHERE r.status='validated' AND r.box_fetched_at=g.box_fetched_at
              AND g.final AND g.listed AND julianday(g.tipoff)<julianday(?)
            ORDER BY g.tipoff,g.game_id
        """, (now.isoformat(),)):
            day = datetime.fromisoformat(tipoff).astimezone(NBA).date().isoformat()
            self.games.append(Game(gid, day, home, away, f"{away_name} @ {home_name}"))
            self.teams.update({home: home_name, away: away_name})

    def team_games(self, team, start, end):
        return [game for game in self.games if team in (game.home, game.away) and start <= game.day <= end]

    def read(self, team, games):
        if not games:
            return {}, {}, {}
        first, last = games[0].day, games[-1].day
        gids = {game.id for game in games}
        stints, swaps = defaultdict(list), defaultdict(list)
        for gid, home, period, start, end, margin, closing, garbage, a, b, points_a, points_b in self.db.execute(
            _stint_query("""AND (g.home_id=? OR g.away_id=?) AND
                date(g.tipoff) BETWEEN date(?,'-1 day') AND date(?,'+1 day')""",
                         fields="g.game_id,g.home_id,s.period,s.start_seconds,s.end_seconds,s.home_margin,"
                                "s.closing,s.garbage,s.home_lineup,s.away_lineup,s.home_points,s.away_points"),
            (team, team, first, last),
        ):
            if gid in gids:
                own, scored, allowed, side_margin = ((a, points_a, points_b, margin) if home == team
                                                    else (b, points_b, points_a, -margin))
                situation = "closing" if closing else "garbage" if garbage else "other"
                stints[gid].append(Stint(period, start, end, _lineup(own), situation, side_margin, scored, allowed))
        for gid, period, clock, entered, exited in self.db.execute("""
            SELECT s.game_id,s.period,s.elapsed_seconds,s.entered,s.exited
            FROM rotation_substitutions s JOIN games g USING(game_id)
            WHERE s.team_id=? AND date(g.tipoff) BETWEEN date(?,'-1 day') AND date(?,'+1 day')
            ORDER BY g.tipoff,s.event
        """, (team, first, last)):
            if gid in gids:
                swaps[gid].append((period, clock, entered, exited))
        names = {pid: name for gid, pid, name in self.db.execute("""
            SELECT p.game_id,p.player_id,p.player FROM player_games p JOIN games g USING(game_id)
            WHERE p.team_id=? AND date(g.tipoff) BETWEEN date(?,'-1 day') AND date(?,'+1 day')
            ORDER BY g.tipoff,p.player_id
        """, (team, first, last)) if gid in gids}
        return stints, swaps, names


def includes(stint, situation):
    return situation == "all" or stint.situation == situation


def substitution_counts(stints, swaps, situation):
    if situation == "all":
        return Counter((exited, entered) for _, _, entered, exited in swaps)
    regions = defaultdict(list)
    for stint in stints:
        if stint.seconds:
            regions[stint.period].append(stint)
    starts = {period: [row.start for row in rows] for period, rows in regions.items()}
    result = Counter()
    for period, clock, entered, exited in swaps:
        # The next positive-length interval identifies the situation at the resumed clock.
        choices = regions[period]
        index = bisect_right(starts.get(period, ()), clock) - 1
        if index >= 0 and clock < choices[index].end and includes(choices[index], situation):
            result[exited, entered] += 1
    return result


def summarize(stints, situation):
    totals, minutes, closing, garbage, lineups = (Counter() for _ in range(5))
    for stint in stints:
        if not stint.seconds:
            continue
        for player in stint.lineup:
            totals[player] += stint.seconds
        if includes(stint, situation):
            lineups[stint.lineup] += stint.seconds
            for player in stint.lineup:
                minutes[player] += stint.seconds
                if stint.situation == "closing":
                    closing[player] += stint.seconds
                if stint.situation == "garbage":
                    garbage[player] += stint.seconds
    return totals, minutes, closing, garbage, lineups


def teammate_comparison(db, team, game_ids, stints, situation, player, teammate, scoring):
    splits = {"With teammate": [0., 0, 0], "Without teammate": [0., 0, 0]}
    for stint in stints:
        if player not in stint.lineup or not includes(stint, situation):
            continue
        sample = splits["With teammate" if teammate in stint.lineup else "Without teammate"]
        sample[0] += stint.seconds
        sample[1] += stint.scored
        sample[2] += stint.allowed
    fantasy = teammate_box_splits(db, team, game_ids, player, teammate, scoring)
    return [{
        "Situation": label, "On-court minutes": round(seconds / 60, 1),
        "Team points / 48": round(points * 2880 / seconds, 1) if seconds >= 600 else None,
        "Team margin / 48": round((points - allowed) * 2880 / seconds, 1) if seconds >= 600 else None,
        "Individual FPTS / game": fantasy.get(key, {}).get("fp"),
        "Box score games": fantasy.get(key, {}).get("games", 0),
    } for ((label, (seconds, points, allowed)), key) in zip(splits.items(), ("with", "without"))]
