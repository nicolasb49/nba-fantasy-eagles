"""Two-sided trade fit using legal roster capacity and daily lineup matching."""
from collections import Counter
from bisect import bisect_left
from itertools import combinations

import numpy as np
from scipy.optimize import linear_sum_assignment

from forecast.opportunity import SEVERITY, status_key
from streaming.planner import SLOT_NAMES


class TradeError(ValueError):
    pass


class Analyzer:
    def __init__(self, report):
        self.players = {int(pid): value for pid, value in report["players"].items()}
        self.teams = {int(tid): team for tid, team in report["teams"].items()}
        self.rules = report["rules"]
        self.slots = tuple(int(slot) for slot, cap in self.rules["starters"].items()
                           for _ in range(cap))
        self.caps = {int(pos): count for pos, count in self.rules["position_caps"].items()}
        self.dates = report["window"]["dates"]
        self.date_index = {day: index for index, day in enumerate(self.dates)}
        self.short_days = report["window"]["short_days"]
        self.long_days = report["window"].get("long_days", len(self.dates))
        self.season_enabled = "fantasy_end" in report["window"]
        self.round_windows = {
            entry["name"]: [i for i, day in enumerate(self.dates) if entry["start"] <= day <= entry["end"]]
            for entry in report["window"].get("rounds", ())
        }
        self.playoff_days = {i for indexes in self.round_windows.values() for i in indexes}
        self.slate_days = set(report["window"].get("slate_days", self.dates))
        self.pids = tuple(self.players)
        self.index = {pid: i for i, pid in enumerate(self.pids)}
        self.scores = np.array([[
            (self.players[pid]["long"] if i < self.long_days
             else self.players[pid].get("season", {})).get(day, 0.)
            for i, day in enumerate(self.dates)] for pid in self.pids], dtype=float)
        self.suffix = self.scores[:, ::-1].cumsum(axis=1)[:, ::-1]
        self.now_scores = np.array([[self.players[pid].get("season", self.players[pid]["long"])
                                     .get(day, 0.) for day in self.dates]
                                    for pid in self.pids], dtype=float)
        self.now_suffix = self.now_scores[:, ::-1].cumsum(axis=1)[:, ::-1]
        self.eligible = np.array([[slot in self.players[pid]["slots"] for pid in self.pids]
                                  for slot in self.slots], dtype=bool)
        self.free = self._candidate_pickups()
        self.cache = {}

    def _candidate_pickups(self):
        pool = sorted((p for p in self.players.values() if p["status"] == "FREEAGENT"
                       and p["forecast_quality"] == "Established" and p["long_points"] is not None
                       and SEVERITY.get(status_key(p["injury_status"]), 1.) == 1.
                       and p["default_position"] is not None),
                      key=lambda p: (-p["long_points"], p["player_id"]))
        positions = {}
        for p in pool:
            positions.setdefault(p["default_position"], []).append(p["player_id"])
        return tuple(sorted({pid for group in positions.values() for pid in group[:6]}
                            | {p["player_id"] for p in pool[:10]}))

    def active(self, team_id):
        return tuple(pid for pid in self.teams[team_id]["roster"]
                     if self.players[pid]["lineup_slot"] != 13)

    def reserve(self, team_id):
        return tuple(pid for pid in self.teams[team_id]["roster"]
                     if self.players[pid]["lineup_slot"] == 13)

    def _activate(self, active, pid, day, suffix):
        over = self._overpositions([*active, pid])
        remaining = suffix[self.index[pid], day]
        if remaining <= 0.:
            return None
        cut = None
        if over or len(active) >= self.rules["active_capacity"]:
            cuts = [p for p in active if self.players[p]["droppable"] and not self.players[p]["locked"]
                    and (not over or self.players[p]["default_position"] in over)]
            if not cuts:
                return None
            cut = min(cuts, key=lambda p: (suffix[self.index[p], day], p))
            if remaining <= suffix[self.index[cut], day]:
                return None
            active.remove(cut)
        active.append(pid)
        return {"player_id": pid, "date": self.dates[day], "cut": cut}

    def lineup(self, active, ir=(), factors=None, *, use_current=False, from_date=None):
        ordered = tuple(sorted(active))
        adjustments = tuple(sorted(factors.items())) if factors else ()
        start = bisect_left(self.dates, from_date) if from_date else 0
        key = (ordered, tuple(sorted(ir)), adjustments, use_current, start)
        if key in self.cache:
            return self.cache[key]
        returns = {}
        for pid in ir:
            date = self.players[pid].get("activation_date")
            if date in self.date_index:
                returns.setdefault(max(start, self.date_index[date]), []).append(pid)
        active = list(ordered)
        activations = []
        scores = self.now_scores if use_current else self.scores
        suffix = self.now_suffix if use_current else self.suffix

        def player_arrays():
            active_ids = [self.index[pid] for pid in active]
            points = scores[active_ids].copy()
            if factors:
                multipliers = np.array([factors.get(pid, (1., 1.)) for pid in active]).reshape(-1, 2)
                points[:, :self.short_days] *= multipliers[:, 0, None]
                points[:, self.short_days:] *= multipliers[:, 1, None]
            return points, self.eligible[:, active_ids]

        points, can_start = player_arrays()
        empty = np.zeros((len(self.slots), len(self.slots)))
        # Empty slots are valid. A small tie-break assigns scarce defined positions first.
        priority = np.array([(len(self.slots) - i) * 1e-8 for i in range(len(self.slots))])[:, None]
        score_by_day = [0.] * start
        starts = [0] * start
        open_slots = Counter()
        playoff_open_slots = Counter()
        for day in range(start, len(self.dates)):
            if day in returns:
                for pid in sorted(returns[day], key=lambda p: (-suffix[self.index[p], day], p)):
                    move = self._activate(active, pid, day, suffix)
                    if move:
                        activations.append(move)
                points, can_start = player_arrays()
            values = points[:, day]
            valid = can_start & (values > 0)
            weights = np.where(valid, values[None, :] + priority, -1e6)
            rows, cols = linear_sum_assignment(np.hstack((weights, empty)), maximize=True)
            selected = cols < len(active)
            score_by_day.append(float(values[cols[selected]].sum()))
            starts.append(int(selected.sum()))
            if day < self.long_days:
                open_slots.update(self.slots[i] for i in rows[~selected])
            if day in self.playoff_days and self.dates[day] in self.slate_days:
                playoff_open_slots.update(self.slots[i] for i in rows[~selected])
        result = {
            "short": round(sum(score_by_day[:self.short_days]), 2),
            "long": round(sum(score_by_day[:self.long_days]), 2),
            "short_starts": sum(starts[:self.short_days]), "long_starts": sum(starts[:self.long_days]),
            "open_slots": {SLOT_NAMES[slot]: count for slot, count in sorted(open_slots.items())},
            "modeled_ir_activations": activations,
        }
        if self.season_enabled:
            result.update(
                season=round(sum(score_by_day), 2), season_starts=sum(starts),
                playoffs=round(sum(score_by_day[i] for i in self.playoff_days), 2),
                playoff_starts=sum(starts[i] for i in self.playoff_days),
                playoff_open_slots={SLOT_NAMES[slot]: count for slot, count in sorted(playoff_open_slots.items())},
                rounds={name: {"points": round(sum(score_by_day[i] for i in days), 2),
                               "starts": sum(starts[i] for i in days)}
                        for name, days in self.round_windows.items()},
            )
        self.cache[key] = result
        return result

    def _overpositions(self, roster):
        counts = Counter(self.players[pid]["default_position"] for pid in roster)
        return {position for position, cap in self.caps.items() if counts[position] > cap}

    def _fit(self, team, sends, receives):
        initial = self.active(team)
        ir = tuple(pid for pid in self.reserve(team) if pid not in sends)
        active = [pid for pid in initial if pid not in sends] + list(receives)
        cuts = []
        if self.caps and any(self.players[pid]["default_position"] is None for pid in active):
            raise TradeError(f"Primary-position eligibility is incomplete for {self.teams[team]['name']}.")
        while len(active) > self.rules["active_capacity"] or self._overpositions(active):
            over = self._overpositions(active)
            available = [pid for pid in active if pid not in receives and self.players[pid]["droppable"]
                         and not self.players[pid]["locked"]
                         and (not over or self.players[pid]["default_position"] in over)]
            if not available:
                raise TradeError(f"{self.teams[team]['name']} has no eligible cut to fit this package.")
            cut = max(available, key=lambda pid: (
                self._trade_fit_score(self.lineup([p for p in active if p != pid], ir)),
                -(self.players[pid]["long_points"] or 0.), -pid))
            cuts.append(cut)
            active.remove(cut)
        return initial, tuple(active), ir, cuts

    def _fill(self, initial, active, ir, reserved):
        """Price the slot opened by a trade using eligible, currently free players."""
        pickups = []
        filled = list(active)
        for _ in range(max(0, len(initial) - len(active))):
            available = [pid for pid in self.free if pid not in reserved and pid not in filled
                         and len(filled) < self.rules["active_capacity"]
                         and not self._overpositions([*filled, pid])]
            if not available:
                break
            before = self._trade_fit_score(self.lineup(filled, ir))
            best = max(available, key=lambda pid: self._trade_fit_score(self.lineup([*filled, pid], ir)))
            if self._trade_fit_score(self.lineup([*filled, best], ir)) <= before:
                break
            pickups.append(best)
            filled.append(best)
        return pickups

    def _delta(self, after, before):
        periods = ("short", "long", "season", "playoffs") if self.season_enabled else ("short", "long")
        return {period: round(after[period] - before[period], 2) for period in periods}

    def _trade_fit_score(self, totals):
        return (totals["long"] + .35 * 56 / max(len(self.dates), 56) * totals.get("season", 0.)
                + .5 * totals.get("playoffs", 0.))

    def _asset_value(self, ids):
        values = [self.players[pid]["trade_value"] for pid in ids]
        return None if any(v is None for v in values) else round(sum(values), 2)

    def _stress_band(self, pid):
        player = self.players[pid]
        injured = SEVERITY.get(status_key(player["injury_status"]), 1.) < 1.
        around = player["risk"]
        return (max(.20 if injured else .10, around * .65),
                max(.15 if injured else .06, around * .40))

    def _validate(self, own, other, sends, receives):
        if own == other or not sends or not receives or len(set(sends)) != len(sends) or len(set(receives)) != len(receives):
            raise TradeError("Choose distinct players from two teams.")
        if self.rules["deadline_passed"]:
            raise TradeError("The ESPN trade deadline has passed.")
        for team, package in ((own, sends), (other, receives)):
            view = self.teams[team]
            if view["locked"] or view["at_trade_limit"]:
                raise TradeError(f"{view['name']} is locked for transactions or has reached the trade limit.")
            if not set(package).issubset(view["roster"]):
                raise TradeError(f"The selected players no longer belong to {view['name']}.")
            if any(self.players[pid]["locked"] for pid in package):
                raise TradeError("A selected player is locked for a trade or has a pending transaction.")

    def evaluate(self, own, other, sends, receives, *, details=True):
        sends, receives = tuple(sends), tuple(receives)
        self._validate(own, other, sends, receives)
        outcomes = []
        reserved = set()
        for team, outgoing, incoming in ((own, sends, receives), (other, receives, sends)):
            initial, active, ir, cuts = self._fit(team, outgoing, incoming)
            current_ir = self.reserve(team)
            before, after = self.lineup(initial, current_ir), self.lineup(active, ir)
            pickups = []
            if details and self.teams[team]["season_adds_possible"]:
                pickups = self._fill(initial, active, ir, reserved)
                reserved.update(pickups)
            replacement = self.lineup([*active, *pickups], ir)
            result = {
                "team_id": team, "team_name": self.teams[team]["name"],
                "sends": list(outgoing), "receives": list(incoming),
                "cuts": cuts, "pickups": pickups, "open_roster_spots": self.rules["active_capacity"] - len(active),
                "before": before, "after": after, "after_pickups": replacement,
                "gain": self._delta(after, before),
                "gain_with_pickups": self._delta(replacement, before),
                "asset_value_sent": self._asset_value(outgoing),
                "asset_value_received": self._asset_value(incoming),
            }
            if details:
                risk = {pid: self._stress_band(pid) for pid in {*outgoing, *incoming, *cuts}}
                stress = {**{pid: tuple(1 - value for value in risk[pid]) for pid in incoming},
                          **{pid: tuple(1 + value for value in risk[pid]) for pid in (*outgoing, *cuts)}}
                upside = {pid: tuple(2 - value for value in factor) for pid, factor in stress.items()}
                for pid in incoming:
                    p = self.players[pid]
                    if p["lineup_slot"] == 13 and SEVERITY.get(status_key(p["injury_status"]), 1.) < .5:
                        stress[pid] = (0., 0.)
                result["stress_gain"] = self._delta(
                    self.lineup(active, ir, stress), self.lineup(initial, current_ir, stress))
                result["upside_gain"] = self._delta(
                    self.lineup(active, ir, upside), self.lineup(initial, current_ir, upside))
                risks = []
                for pid in (*incoming, *outgoing, *cuts):
                    p = self.players[pid]
                    if p["forecast_quality"] != "Established":
                        risks.append(f"{p['name']} has {p['forecast_quality'].lower()}.")
                    if SEVERITY.get(status_key(p["injury_status"]), 1.) < 1:
                        risks.append(f"{p['name']} carries an ESPN {p['injury_status']} designation.")
                if cuts:
                    risks.append("Roster cuts are required to keep this team within ESPN limits.")
                if pickups:
                    risks.append("The replacement scenario depends on a free agent remaining available "
                                 "and an acquisition being permitted at processing.")
                if before["modeled_ir_activations"] or after["modeled_ir_activations"]:
                    risks.append("Later lineup totals assume projected IR activations can be made when eligible.")
                result["risks"] = list(dict.fromkeys(risks))
            outcomes.append(result)
        return {"own": outcomes[0], "other": outcomes[1]}

    def _eligible(self, team):
        return [pid for pid in self.teams[team]["roster"] if not self.players[pid]["locked"]
                and self.players[pid]["forecast_quality"] == "Established"
                and self.players[pid]["trade_value"] is not None]

    def _shortlist(self, owner, receiver):
        active = self.active(owner)
        target = self.active(receiver)
        owner_ir, target_ir = self.reserve(owner), self.reserve(receiver)
        owner_base = self._trade_fit_score(self.lineup(active, owner_ir))
        target_base = self._trade_fit_score(self.lineup(target, target_ir))
        candidates = self._eligible(owner)
        losses = {pid: owner_base - self._trade_fit_score(self.lineup(
            [p for p in active if p != pid], [p for p in owner_ir if p != pid]))
                  for pid in candidates}
        gains = {pid: self._trade_fit_score(self.lineup([*target, pid], target_ir)) - target_base
                 for pid in candidates}
        ranked = sorted(candidates, key=lambda pid: (-(gains[pid] - losses[pid]), pid))[:7]
        flagged = [pid for pid in candidates if self.players[pid]["signal"] in (
            "Buy-low candidate", "Sell-high candidate")]
        ranked.extend(sorted(flagged, key=lambda pid: -(gains[pid] - losses[pid]))[:3])
        return tuple(dict.fromkeys(ranked)), losses, gains

    def suggest(self, own, limit=12):
        if self.rules["deadline_passed"]:
            return [], 0
        scored, evaluated = [], 0
        for other in self.teams:
            if other == own or any(self.teams[team]["locked"] or self.teams[team]["at_trade_limit"]
                                   for team in (own, other)):
                continue
            send_opts, own_loss, their_gain = self._shortlist(own, other)
            receive_opts, their_loss, own_gain = self._shortlist(other, own)
            for a, b in ((1, 1), (2, 1), (1, 2), (2, 2)):
                preliminary = []
                for sends in combinations(send_opts, a):
                    for receives in combinations(receive_opts, b):
                        give, get = self._asset_value(sends), self._asset_value(receives)
                        if (min(give, get) + 20) / (max(give, get) + 20) < .73:
                            continue
                        our_delta = sum(own_gain[p] for p in receives) - sum(own_loss[p] for p in sends)
                        their_delta = sum(their_gain[p] for p in sends) - sum(their_loss[p] for p in receives)
                        quality = min(our_delta, their_delta) + .25 * (our_delta + their_delta)
                        preliminary.append((quality, sends, receives))
                for _, sends, receives in sorted(preliminary, reverse=True)[:8]:
                    try:
                        result = self.evaluate(own, other, sends, receives, details=False)
                    except TradeError:
                        continue
                    evaluated += 1
                    ours, theirs = result["own"], result["other"]
                    us, them = ours["gain"]["long"], theirs["gain"]["long"]
                    if us < 8 or them < -15:
                        continue
                    early_cost = .4 * min(0., ours["gain"]["short"]) + .3 * min(0., theirs["gain"]["short"])
                    future_score = self._trade_fit_score(ours["gain"]) + .5 * self._trade_fit_score(theirs["gain"])
                    scored.append((future_score + early_cost, other, sends, receives))
        results = []
        seen = Counter()
        for _, other, sends, receives in sorted(scored, reverse=True):
            if seen[other] >= 3:
                continue
            result = self.evaluate(own, other, sends, receives)
            their = result["other"]
            if their["gain_with_pickups"]["long"] < -5:
                continue
            if their["gain"]["long"] > 0:
                result["fit"] = "Both gain projected lineup points"
            elif their["gain_with_pickups"]["long"] > 0:
                result["fit"] = "Opponent benefit depends on a replacement pickup"
            else:
                result["fit"] = "Opponent gains little projected value"
            results.append(result)
            seen[other] += 1
            if len(results) >= limit:
                break
        return results, evaluated
