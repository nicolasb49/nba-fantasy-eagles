"""Joint daily roster and lineup optimization for a bounded fantasy player pool."""
from dataclasses import dataclass
from datetime import date, datetime

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_array


@dataclass(frozen=True)
class Player:
    id: int
    name: str
    status: str
    slots: frozenset
    position: int | None
    lineup_slot: int | None
    protected: bool
    can_move_today: bool
    available_at: datetime | None
    points: dict
    play: dict
    opportunity: str = ""
    retention_value: float = 0.
    opportunity_drivers: str = ""
    opportunity_confidence: str = ""
    direct_replacements: int = 0

    @property
    def initial(self):
        return self.status == "ROSTER"

    @property
    def injured_reserve(self):
        return self.initial and self.lineup_slot == 13


@dataclass(frozen=True)
class Day:
    date: date
    deadline: datetime
    can_move: bool
    frozen: dict
    fixed_lineup: bool = False


@dataclass(frozen=True)
class Problem:
    players: tuple
    days: tuple
    slots: dict
    roster_limit: int
    position_limits: dict


@dataclass(frozen=True)
class WinTarget:
    required: np.ndarray
    outcomes: dict


def optimize(problem, budget=None, *, first_day="optional", allow_waivers=False, seconds=8,
             win_target=None, required_add=None):
    """Solve roster transitions and eligible starter assignment in one MILP."""
    players, days = problem.players, problem.days
    bounds, costs, rows = [], [], []

    def variable(upper=1, lower=0, cost=0.):
        index = len(bounds)
        bounds.append((lower, upper))
        costs.append(cost)
        return index

    def constraint(terms, lower=-np.inf, upper=np.inf):
        rows.append((terms, lower, upper))

    membership, adds, drops, starters = {}, {}, {}, {}
    for d, day in enumerate(days):
        for p in players:
            key = (d, p.id)
            membership[key] = variable(lower=int(p.protected))
            move = day.can_move and (d > 0 or p.can_move_today)
            eligible = (not p.initial and p.available_at is not None
                        and p.available_at < day.deadline
                        and (allow_waivers or p.status == "FREEAGENT"))
            add_today = move and eligible and (d > 0 or first_day != "wait")
            adds[key] = variable(upper=int(add_today), cost=.001 + (len(days) - d) * .0001)
            drops[key] = variable(upper=int(move and not p.protected),
                                  cost=.00001 + .00001 * p.retention_value)
            change = [(membership[key], 1), (adds[key], -1), (drops[key], 1)]
            if d:
                change.append((membership[d - 1, p.id], -1))
            prior = int(p.initial) if d == 0 else 0
            constraint(change, prior, prior)
            constraint([(adds[key], 1), (drops[key], 1)], upper=1)

            points = p.points.get(day.date, 0)
            if (p.injured_reserve or p.id in day.frozen
                    or points <= 0 and (win_target is None or day.date not in p.points)):
                continue
            eligible_slots = p.slots.intersection(problem.slots)
            if day.fixed_lineup:
                eligible_slots &= {p.lineup_slot}
            own_starts = []
            for slot in eligible_slots:
                idx = variable(cost=-points if win_target is None else -.00001 * points)
                starters[d, p.id, slot] = idx
                own_starts.append((idx, 1))
            constraint([*own_starts, (membership[key], -1)], upper=0)

        constraint([(membership[d, p.id], 1) for p in players if not p.injured_reserve],
                   upper=problem.roster_limit)
        for position, maximum in problem.position_limits.items():
            constraint([(membership[d, p.id], 1) for p in players
                        if p.position == position and not p.injured_reserve],
                       upper=maximum)
        for slot, capacity in problem.slots.items():
            frozen = sum(locked_slot == slot for locked_slot in day.frozen.values())
            constraint([(idx, 1) for (i, _, s), idx in starters.items() if i == d and s == slot],
                       upper=capacity - frozen)
        constraint([(drops[d, p.id], 1) for p in players]
                   + [(adds[d, p.id], -1) for p in players], upper=0)

    for p in players:
        constraint([(adds[d, p.id], 1) for d in range(len(days))], upper=1)
    if budget is not None:
        constraint([(idx, 1) for idx in adds.values()], upper=budget)
    if first_day == "now":
        constraint([(adds[0, p.id], 1) for p in players], lower=1)
    if required_add is not None:
        target = [(index, 1) for (_, pid), index in adds.items() if pid == required_add]
        if not target:
            return None
        constraint(target, lower=1)
    if win_target is not None:
        unknown = set()
        for scenario, threshold in enumerate(win_target.required):
            terms = []
            lower_bound = 0.
            for (day, pid, _), index in starters.items():
                key = (days[day].date, pid)
                scores = win_target.outcomes.get(key)
                if scores is None:
                    unknown.add(key)
                    continue
                score = float(scores[scenario])
                terms.append((index, score))
                lower_bound += min(0., score)
            slack = max(float(threshold) - lower_bound, 0.)
            win = variable(cost=-1.)
            constraint([*terms, (win, -slack)], lower=threshold - slack)
        if unknown:
            raise ValueError(f"{len(unknown)} projected starts are missing scenario scores")

    row_ix, col_ix, values = [], [], []
    for row_index, (terms, _, _) in enumerate(rows):
        for col, value in terms:
            row_ix.append(row_index)
            col_ix.append(col)
            values.append(value)
    matrix = coo_array((values, (row_ix, col_ix)), shape=(len(rows), len(bounds))).tocsc()
    lower = np.array([row[1] for row in rows])
    upper = np.array([row[2] for row in rows])
    lo, hi = np.array(bounds).T
    solution = milp(costs, integrality=np.ones(len(bounds)), bounds=Bounds(lo, hi),
                    constraints=LinearConstraint(matrix, lower, upper),
                    options={"time_limit": seconds, "mip_rel_gap": .0001})
    if solution.x is None:
        return None
    chosen = np.rint(solution.x)
    totals = matrix @ chosen
    if (np.max(np.abs(chosen - solution.x)) > 1e-5 or np.any(chosen < lo)
            or np.any(chosen > hi) or np.any(totals < lower - 1e-6) or np.any(totals > upper + 1e-6)):
        return None
    plan = []
    for d, day in enumerate(days):
        lineup = [(p, slot) for p in players for slot in problem.slots
                  if (d, p.id, slot) in starters and chosen[starters[d, p.id, slot]]]
        lineup.extend((p, day.frozen[p.id]) for p in players
                      if day.frozen.get(p.id) in problem.slots and day.date in p.points)
        plan.append({
            "day": day,
            "adds": [p for p in players if chosen[adds[d, p.id]]],
            "drops": [p for p in players if chosen[drops[d, p.id]]],
            "lineup": lineup,
            "points": sum(p.points[day.date] for p, _ in lineup),
        })
    return {"days": plan, "points": sum(row["points"] for row in plan),
            "adds": sum(len(row["adds"]) for row in plan), "optimal": solution.status == 0}
