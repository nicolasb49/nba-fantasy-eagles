"""Use the preferred live matchup plan for the next roster decision."""
from datetime import datetime
from zoneinfo import ZoneInfo

from streaming.espn import NBA_TIME


UNAVAILABLE = "Refresh all analysis to verify the next roster move against ESPN's acquisition budget and deadlines."


def matchup_decision(report):
    current = report["current"]
    strategy = current["strategy"]
    plan = current["plans"][strategy]
    move = next((day for day in plan["days"] if day["actions"]), None)
    return {
        "generated_at": report["generated_at"],
        "strategy": strategy,
        "move": {key: move[key] for key in ("date", "before", "moves_open", "actions")} if move else None,
        "lineup_gain": plan["incremental_points"],
        "win_gain_pp": plan["matchup"]["win_gain_pp"],
        "acquisitions": current["acquisitions"]["budget_for_new_moves"],
    }


def decision_expired(decision, now):
    generated = datetime.fromisoformat(decision["generated_at"])
    move = decision["move"]
    return (generated > now or generated.astimezone(NBA_TIME).date() != now.astimezone(NBA_TIME).date()
            or bool(move and (not move["moves_open"] or datetime.fromisoformat(move["before"]) <= now)))


def action_text(action):
    text = f"{action['action']} {action['player']}"
    if action["drop"]:
        text += f" / drop {action['drop']}"
    return text


def decision_lines(decision):
    if not decision:
        return (UNAVAILABLE,)
    move = decision["move"]
    if not move:
        if decision["acquisitions"] == 0:
            return ("Hold the roster. The planning budget leaves no acquisitions for new moves.",)
        return ("Hold the roster. The preferred matchup plan uses no acquisitions.",)
    today = datetime.fromisoformat(decision["generated_at"]).astimezone(NBA_TIME).date().isoformat()
    actions = [action_text(action) for action in move["actions"]]
    if move["date"] > today:
        actions.insert(0, f"Wait until the {move['date']} NBA scoring day.")
    deadline = datetime.fromisoformat(move["before"]).astimezone(ZoneInfo("Europe/Berlin"))
    return (*actions, f"Deadline {deadline:%d %b %Y, %H:%M %Z}. Full matchup plan vs hold "
                      f"{decision['lineup_gain']:+.1f} projected starter points and "
                      f"{decision['win_gain_pp']:+.1f} pp simulated win chance.")
