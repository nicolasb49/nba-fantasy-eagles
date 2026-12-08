"""Reconstruct NBA rotations from ESPN play-by-play in the box-score ID space."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from itertools import combinations
import json
import re

from . import public
from .http import SITE, SourceError, fetch


def elapsed_clock(clock, length):
    match = re.fullmatch(r"(?:(\d+):)?(\d{1,2})(?:\.(\d{1,3}))?", clock)
    if not match:
        raise ValueError(f"Unrecognized game clock {clock!r}")
    minutes, seconds, fraction = match.groups()
    remaining = 60 * int(minutes or 0) + int(seconds) + float(f"0.{fraction or 0}")
    if not 0 <= remaining <= length:
        raise ValueError("Clock is outside the period")
    return round(length - remaining, 3)


def _events(plays, teams):
    periods = defaultdict(list)
    ids = set()
    for play in plays:
        seq = int(play["sequenceNumber"])
        if seq in ids:
            raise ValueError("Duplicate event sequence")
        ids.add(seq)
        period = int(play["period"]["number"])
        clock = elapsed_clock(play["clock"]["displayValue"], 720 if period <= 4 else 300)
        team = int(play.get("team", {}).get("id", 0))
        athletes = tuple(int(p.get("athlete", {}).get("id", 0)) for p in (play.get("participants") or ()))
        kind = play.get("type", {}).get("text", "").lower()
        sub = kind == "substitution"
        if sub and (team not in teams or len(athletes) != 2 or not all(athletes) or athletes[0] == athletes[1]):
            raise ValueError("Incomplete substitution")
        # On-ball actions anchor a period starter only if they precede the player's first swap.
        actor = athletes[0] if athletes and (play.get("shootingPlay") or "rebound" in kind or "turnover" in kind) else 0
        points = int(play.get("scoreValue", 0)) if play.get("scoringPlay") else 0
        if points and team not in teams:
            raise ValueError("Scoring play has no matching team")
        periods[period].append((clock, team, athletes if sub else (), actor, points, seq))
    for events in periods.values():
        events.sort(key=lambda event: (event[0], event[-1]))
    if len(periods) < 4 or sorted(periods) != list(range(1, len(periods) + 1)):
        raise ValueError("Incomplete regulation or overtime periods")
    if any(events[-1][0] != (720 if period <= 4 else 300) for period, events in periods.items()):
        raise ValueError("Missing period-end clock")
    return periods


def _period_options(events, team, available, length, starters=None):
    known = {}
    for _, owner, swap, actor, _, _ in events:
        if owner != team:
            continue
        if swap:
            entered, exited = swap
            if entered not in available or exited not in available:
                return
            known.setdefault(entered, False)
            known.setdefault(exited, True)
        elif actor in available:
            known.setdefault(actor, True)
    required = {pid for pid, on in known.items() if on}
    if len(required) > 5:
        return
    if starters is not None:
        if len(starters) != 5 or not required <= starters or any(known.get(pid) is False for pid in starters):
            return
        choices = [starters]
    else:
        unknown = available - known.keys()
        choices = (required | set(extra) for extra in combinations(sorted(unknown), 5 - len(required)))
    for index, initial in enumerate(choices):
        if index > 250:
            raise ValueError("Insufficient evidence for a period starting lineup")
        on = set(initial)
        begin = {pid: 0. for pid in initial}
        times = Counter()
        for clock, owner, swap, actor, _, _ in events:
            if owner != team:
                continue
            if swap:
                entered, exited = swap
                if exited not in on or entered in on:
                    break
                times[exited] += clock - begin.pop(exited)
                on.remove(exited)
                on.add(entered)
                begin[entered] = clock
            elif actor in available and actor not in on:
                break
        else:
            for pid in on:
                times[pid] += length - begin[pid]
            yield initial, times


def _team_lineups(periods, team, box):
    target = {pid: minutes * 60 for pid, (_, minutes) in box.items()}
    tolerance = {pid: 65 if seconds % 60 == 0 else 12 for pid, seconds in target.items()}
    starts = {pid for pid, (starter, _) in box.items() if starter}
    options = [list(_period_options(periods[p], team, set(target), 720 if p <= 4 else 300,
                                    starts if p == 1 else None)) for p in sorted(periods)]
    best_error = float("inf")
    solution = None
    tied = False
    visits = 0

    def choose(i, minutes, lineups):
        nonlocal best_error, solution, tied, visits
        visits += 1
        if visits > 50_000:
            raise ValueError("Too many unresolved lineup combinations")
        if any(minutes[pid] > target[pid] + tolerance[pid] for pid in target):
            return
        if i == len(options):
            differences = [abs(minutes[pid] - target[pid]) for pid in target]
            if any(diff > tolerance[pid] for pid, diff in zip(target, differences)):
                return
            error = sum(differences)
            if error < best_error - .01:
                solution, best_error, tied = lineups, error, False
            elif abs(error - best_error) <= .01 and lineups != solution:
                tied = True
            return
        for lineup, seconds in options[i]:
            choose(i + 1, minutes + seconds, (*lineups, lineup))

    choose(0, Counter(), ())
    if solution is None or tied:
        raise ValueError(f"Lineup or player minutes could not be reconciled for team {team}")
    return solution


def reconstruct(plays, home, away, box, final_score):
    """Return substitutions and auditable lineup intervals for one final game."""
    periods = _events(plays, {home, away})
    starts = {team: _team_lineups(periods, team, box[team]) for team in (home, away)}
    stints, swaps = [], []
    score = Counter()
    for period, events in sorted(periods.items()):
        on = {team: set(starts[team][period - 1]) for team in (home, away)}
        last = 0.
        for clock, team, swap, _, points, seq in events:
            if clock > last or points:
                # Split the last-six and last-five minute boundaries even if no play occurs there.
                boundaries = [t for t in (360, 420) if period == 4 and last < t < clock]
                left = last
                for end in (*boundaries, clock):
                    margin = score[home] - score[away]
                    garbage = period == 4 and left >= 360 and abs(margin) >= 20
                    closing = (period == 4 and left >= 420 or period > 4) and abs(margin) <= 10
                    scored = points if end == clock else 0
                    stints.append((period, left, end, margin, int(garbage), int(closing),
                                   json.dumps(sorted(on[home])), json.dumps(sorted(on[away])),
                                   scored if team == home else 0, scored if team == away else 0))
                    left = end
            if points:
                score[team] += points
            if swap:
                entered, exited = swap
                on[team].remove(exited)
                on[team].add(entered)
                swaps.append((seq, team, period, clock, entered, exited))
            last = clock
    if (score[home], score[away]) != final_score:
        raise ValueError("Play scoring does not match the final box score")
    if not swaps:
        raise ValueError("No substitutions available")
    return stints, swaps


def _collect(game, box, get):
    gid, season, home, away, _ = game
    url = f"{SITE}/summary?event={gid}"
    doc = get(url)
    header = doc["header"]
    competition = header["competitions"][0]
    if (int(header["id"]) != gid or header["season"]["year"] != season
            or not competition["status"]["type"]["completed"]):
        raise SourceError(f"Final play-by-play unavailable for {gid}")
    sides = {side["homeAway"]: (int(side["id"]), int(side["score"])) for side in competition["competitors"]}
    if (sides["home"][0], sides["away"][0]) != (home, away):
        raise SourceError(f"ESPN teams do not match the local box score for {gid}")
    return url, reconstruct(doc.get("plays") or [], home, away, box, (sides["home"][1], sides["away"][1]))


def sync_rotations(db, season, limit, *, since=None, until=None, retry=False, get=None):
    """Backfill bounded batches and cache validation failures for the same box revision."""
    if get is None:
        def get(url):
            return fetch(url, timeout=12, attempts=2)

    games = db.execute("""
        SELECT g.game_id, g.season, g.home_id, g.away_id, g.box_fetched_at
        FROM games g LEFT JOIN rotation_games r ON r.game_id=g.game_id
        WHERE g.season=? AND g.listed AND g.final AND g.box_fetched_at IS NOT NULL
          AND date(g.tipoff)>=coalesce(?,date(g.tipoff)) AND date(g.tipoff)<=coalesce(?,date(g.tipoff))
          AND (r.game_id IS NULL OR r.box_fetched_at<>g.box_fetched_at OR (? AND r.status<>'validated')
               OR (r.status='unavailable' AND julianday(r.fetched_at)<julianday('now')-0.125))
        ORDER BY g.tipoff DESC, g.game_id LIMIT ?
    """, (season, since, until, retry, limit)).fetchall()

    counts = Counter()
    with ThreadPoolExecutor(max_workers=3) as pool:
        for index in range(0, len(games), 12):
            pending = []
            for match in games[index:index + 12]:
                gid = match[0]
                box = defaultdict(dict)
                for pid, team, starter, minutes in db.execute("""
                    SELECT player_id, team_id, starter, minutes FROM player_games
                    WHERE game_id=? AND NOT dnp AND minutes IS NOT NULL
                """, (gid,)):
                    box[team][pid] = bool(starter), minutes
                pending.append((match, pool.submit(_collect, match, box, get)))
            for game, result in pending:
                gid, _, _, _, revision = game
                status, error, stints, swaps = "validated", None, [], []
                url = f"{SITE}/summary?event={gid}"
                try:
                    url, (stints, swaps) = result.result()
                except SourceError as exc:
                    status, error = "unavailable", str(exc)
                except (ValueError, KeyError, TypeError, IndexError) as exc:
                    status, error = "rejected", str(exc)
                with db:
                    db.execute("DELETE FROM rotation_games WHERE game_id=?", (gid,))
                    db.execute("INSERT INTO rotation_games VALUES (?,?,?,?,?,?)",
                               (gid, revision, public.now(), status, url, error))
                    db.executemany("INSERT INTO rotation_stints VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                                   ((gid, i, *row) for i, row in enumerate(stints)))
                    db.executemany("INSERT INTO rotation_substitutions VALUES (?,?,?,?,?,?,?)",
                                   ((gid, *row) for row in swaps))
                counts[status] += 1
            if (index + 12) % 120 == 0:
                print(f"{season}: {sum(counts.values())} rotation games checked", flush=True)
    return {key: counts[key] for key in ("validated", "rejected", "unavailable")}
