"""Injury reports and available players who may gain minutes."""
from flask import url_for

from forecast.injury_board import filter_injuries, injury_index
from recommendations.absence import watch_actions

from .ui import card, filters, metrics, note, panel, select

SCOPES = {"mine": "My roster", "league": "ESPN league rosters", "available": "Free agency and waivers",
          "all": "All known players"}
FLAGS = {"all": "All reports", "confirmed": "Listed absent", "uncertain": "Uncertain",
         "conflict": "Conflicting sources", "outdated": "Outdated or superseded"}


def injuries(data, query, now):
    index = injury_index(data, now)
    scope = select(query, "scope", "Player pool", SCOPES)
    flag = select(query, "status", "Report filter", FLAGS)
    rows = filter_injuries(index, scope["value"], flag["value"])
    scope_rows = filter_injuries(index, scope["value"])
    blocks = [
        metrics(card("Injury reports", len(scope_rows), SCOPES[scope["value"]]),
                card("Listed absent", sum(row["confirmed"] for row in scope_rows), "Current published report"),
                card("Uncertain", sum(row["uncertain"] and not row["outdated"] for row in scope_rows)),
                card("Source conflicts", sum(row["conflict"] for row in scope_rows))),
        panel("Report filters", filters(query, scope, flag)),
    ]
    if not rows:
        return [*blocks, note("No injury reports match these filters.", "info")]
    row_by_id = {str(row["player_id"]): row for row in rows}
    selected = row_by_id.get(query.get("id"), rows[0])["player_id"]
    for row in rows:
        row["url"] = url_for("page", slug="injuries", scope=scope["value"], status=flag["value"],
                             id=row["player_id"], _anchor="injury-detail")
    blocks.append({"kind": "injury_board", "rows": rows, "report": index[selected]})
    return blocks


def prospects(data, query, now, decision):
    report = data["recommendations"]
    if "absence_watch" not in report.get("summary", {}):
        return [note("Refresh all analysis to generate the confirmed-absence ranking.", "info")]
    rows = watch_actions(report, decision, injury_index(data, now), stale=data["recommendations_stale"])
    if not rows:
        return [note("No available player has a qualifying opportunity tied to a published teammate absence.", "info")]
    choice = select(query, "action", "Roster action", ("All", "Add", "Hold", "Watch"))
    for row in rows:
        labels = []
        for idx, pid in enumerate(row["driver_ids"]):
            observed = row["sources"][idx]
            name = observed.get("player") or (row["driver_names"][idx] if idx < len(row["driver_names"]) else str(pid))
            labels.append({"name": name, "status": observed.get("status"), "conflict": observed.get("conflict", False),
                           "outdated": observed.get("outdated", False),
                           "url": url_for("page", slug="injuries", scope="all", id=pid, _anchor="injury-detail")})
        row["drivers"] = labels
        row["url"] = url_for("page", slug="player", id=row["player_id"])
    filtered = [row for row in rows if choice["value"] in ("All", row["action"])]
    return [
        metrics(card("Available replacements", len(rows), "Published teammate absences"),
                *(card(action, sum(row["action"] == action for row in rows)) for action in ("Add", "Watch", "Hold"))),
        panel("Injury opportunity ranking", filters(query, choice),
              {"kind": "absence_watch", "rows": filtered},
              note=("Ranked by evidence and projected next-game lift. Add follows the preferred live matchup plan. "
                    "Hold means wait before using an acquisition.")),
    ]
