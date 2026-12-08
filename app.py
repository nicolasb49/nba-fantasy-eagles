"""NBA Fantasy Eagles local web dashboard. Run with python app.py."""
import argparse
from datetime import datetime
from functools import cache
import gzip
import os
from pathlib import Path
import secrets
import sqlite3

from flask import Flask, Response, abort, flash, jsonify, redirect, render_template, request, session, url_for
from plotly import __version__ as plotly_version
from plotly.offline import get_plotlyjs

from analyst.chat import MAX_QUESTION
from analyst.provider import ProviderError
from dashboard import current_roster_decision
from recommendations.decision import decision_lines
from streaming.espn import NBA_TIME
from streaming.preferences import DEFAULT_MATCHUP_LIMIT, MATCHUP_LIMITS
from web import injuries, planning, players, rotations
from web.data import ROOT, load_data
from web.evaluation import backtest, overview, read_status
from web.services import Conversations, Refreshes, analyst_settings, ask
from web.trading import trades
from web.ui import BERLIN, local_time, note, source

NAVIGATION = (
    ("Workspace", (("daily", "Daily summary", "home"), ("roster", "Roster overview", "roster"),
                   ("analyst", "Fantasy Analyst", "chat"))),
    ("Planning", (("add-drop", "Add / Drop", "swap"), ("watch", "Players to Watch", "rise"), ("streaming", "Streaming", "calendar"),
                  ("matchup", "Matchup", "score"), ("trades", "Trades", "trade"),
                  ("season", "Season strategy", "trophy"))),
    ("Research", (("rotations", "Rotation analytics", "chart"), ("injuries", "Injury report", "injury"),
                 ("league", "League teams", "team"), ("player", "Player analysis", "player"),
                 ("emerging", "Emerging players", "rise"), ("backtest", "Backtest & trends", "chart"))),
)
TITLES = {key: title for _, pages in NAVIGATION for key, title, _ in pages}
VIEWS = {"roster": players.roster, "add-drop": planning.add_drop, "matchup": planning.matchup,
         "trades": trades, "season": planning.season, "league": players.league,
         "emerging": players.emerging, "backtest": backtest}
DECISION_PAGES = {"daily", "add-drop", "watch", "streaming", "matchup", "season", "analyst"}


def _matchup_card(data, decision):
    report = data["matchup"]
    if not report:
        return None
    current = report["current"]
    odds = current["plans"][current["strategy"]]["matchup"]
    budget = current["acquisitions"]
    return {"number": current["matchup"], "opponent": current["opponent"], "through": current["end_date"],
            "own": current["own_banked"], "rival": current["opponent_banked"], "win": odds["win"],
            "gain": odds["win_gain_pp"], "projected_own": odds["own_mean"],
            "projected_rival": odds["opponent_mean"], "remaining": budget["budget_for_new_moves"],
            "stale": decision is None}


@cache
def _plotly_assets():
    raw = get_plotlyjs().encode()
    return raw, gzip.compress(raw, compresslevel=5)


def create_app(folder=None, *, secret_key=None):
    folder = Path(folder or os.environ.get("FANTASY_DATA_DIR", ROOT / "data")).expanduser().resolve()
    app = Flask(__name__, template_folder=str(ROOT / "web/templates"), static_folder=str(ROOT / "web/static"))
    app.config.update(SECRET_KEY=secret_key or secrets.token_hex(32), SESSION_COOKIE_SAMESITE="Strict",
                      SESSION_COOKIE_HTTPONLY=True, MAX_CONTENT_LENGTH=64_000,
                      TRUSTED_HOSTS=["localhost", "127.0.0.1", "[::1]"])
    refreshes = Refreshes(folder)
    chats = Conversations()
    app.jinja_env.globals.update(local_time=local_time, plotly_version=plotly_version, source=source)

    def csrf_token():
        return session.setdefault("token", secrets.token_urlsafe(32))

    def verify_form():
        if not secrets.compare_digest(csrf_token().encode(), request.form.get("csrf", "").encode()):
            abort(403)

    def chat_view():
        try:
            provider, identity, host = analyst_settings()
        except ProviderError as exc:
            return {"error": str(exc)}
        conversation = chats.get(csrf_token(), identity)
        return {"mode": "External provider" if provider.external else "Local Ollama", "host": host,
                "model": provider.model, "external": provider.external, "identity": identity,
                "consent": session.get("analyst_consent") == identity, "turns": tuple(conversation.turns),
                "max_question": MAX_QUESTION}

    @app.after_request
    def headers(response):
        if request.endpoint not in ("static", "plotly"):
            response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
            "worker-src 'self' blob:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.get("/assets/plotly.js")
    def plotly():
        raw, compressed = _plotly_assets()
        zipped = request.accept_encodings["gzip"] > 0
        response = Response(compressed if zipped else raw, mimetype="text/javascript")
        if zipped:
            response.headers["Content-Encoding"] = "gzip"
        response.headers["Vary"] = "Accept-Encoding"
        response.cache_control.public = True
        response.cache_control.max_age = 86400
        response.set_etag(f"plotly-{plotly_version}-{'gzip' if zipped else 'raw'}")
        return response.make_conditional(request)

    @app.get("/status")
    def status():
        run = read_status(folder)
        job = refreshes.snapshot()
        return jsonify(run=run.get("finished_at") or run.get("started_at") or "",
                       state=run.get("state", ""), job=job.get("id"), job_state=job.get("state"))

    @app.get("/", defaults={"slug": "daily"})
    @app.get("/<slug>")
    def page(slug):
        if slug not in TITLES:
            abort(404)
        decision = dashboard = matchup = chat = None
        blocks = []
        now = datetime.now(NBA_TIME)
        status = read_status(folder)
        try:
            data = load_data(folder)
            if not data or data.get("snapshot") is None:
                blocks.append(note("Sync the league to begin. Add your ESPN cookies to .env, then run Refresh all analysis.", "info"))
                data = None
        except (OSError, ValueError, sqlite3.Error, KeyError) as exc:
            data = None
            blocks.append(note(f"Could not load dashboard data: {exc}", "error"))
        if data:
            if slug in DECISION_PAGES:
                decision = current_roster_decision(data, now)
            if slug == "daily":
                dashboard, blocks = overview(folder, status)
                matchup = _matchup_card(data, decision)
            elif slug == "streaming":
                blocks = planning.streaming(data, request.args, decision)
            elif slug == "player":
                blocks = players.player(data, request.args, folder / "fantasy.sqlite")
            elif slug == "rotations":
                blocks = rotations.rotations(data, request.args, folder / "fantasy.sqlite", now)
            elif slug == "injuries":
                blocks = injuries.injuries(data, request.args, now)
            elif slug == "watch":
                blocks = injuries.prospects(data, request.args, now, decision)
            elif slug == "analyst":
                chat = chat_view()
            else:
                blocks = VIEWS[slug](data, request.args)

        job = refreshes.snapshot()
        watching = bool(job and job["id"] == request.args.get("refresh"))
        match = data["matchup"].get("current") if data and slug in ("streaming", "matchup") else None
        budget = match["acquisitions"] if match else None
        selected = budget["matchup_limit"] if budget else None
        if selected not in MATCHUP_LIMITS:
            selected = DEFAULT_MATCHUP_LIMIT
        return render_template("dashboard.html", nav=NAVIGATION, slug=slug, title=TITLES[slug],
                               date=now.astimezone(BERLIN).strftime("%A, %d %B %Y"),
                               csrf=csrf_token(), data=data, blocks=blocks, summary=dashboard, matchup=matchup,
                               show_decision=bool(data and slug in DECISION_PAGES),
                               decision=decision, decision_lines=decision_lines(decision), chat=chat,
                               job=job if watching else {}, status=status, budget=budget, budget_match=match,
                               selected_limit=selected, limits=MATCHUP_LIMITS, budget_busy=job.get("state") == "running")

    @app.post("/refresh")
    def refresh():
        verify_form()
        mode = request.form.get("mode")
        if mode not in ("full", "local"):
            abort(400)
        slug = request.form.get("page")
        job = refreshes.start(mode == "local")
        return redirect(url_for("page", slug=slug if slug in TITLES else "daily", refresh=job), code=303)

    @app.post("/planning-budget")
    def planning_budget():
        verify_form()
        limit = request.form.get("limit", type=int)
        expected = request.form.get("matchup", type=int)
        slug = request.form.get("page")
        if limit not in MATCHUP_LIMITS or not expected or expected < 1 or slug not in ("streaming", "matchup"):
            abort(400)
        data = load_data(folder)
        current = (data or {}).get("matchup", {}).get("current", {})
        if current.get("matchup") != expected:
            flash("Refresh all analysis to verify the current ESPN matchup before setting its limit.", "warning")
            return redirect(url_for("page", slug=slug, _anchor="matchup-budget"), code=303)
        job = refreshes.start(False, budget=(expected, limit))
        if job is None:
            flash("An analysis is already running. Apply the limit after it finishes.", "warning")
            return redirect(url_for("page", slug=slug, _anchor="matchup-budget"), code=303)
        return redirect(url_for("page", slug=slug, refresh=job), code=303)

    @app.post("/analyst")
    def analyst():
        verify_form()
        try:
            provider, identity, host = analyst_settings()
        except ProviderError as exc:
            flash(str(exc), "warning")
            return redirect(url_for("page", slug="analyst"), code=303)
        conversation = chats.get(csrf_token(), identity)
        if request.form.get("provider") != identity:
            abort(400)
        with conversation.lock:
            if request.form.get("action") == "clear":
                conversation.turns.clear()
                session.pop("analyst_consent", None)
                return redirect(url_for("page", slug="analyst"), code=303)
            if provider.external and request.form.get("consent") != "yes":
                session.pop("analyst_consent", None)
                flash(f"Confirm consent before sharing the question and selected evidence with {host}.", "warning")
                return redirect(url_for("page", slug="analyst"), code=303)
            question = request.form.get("question", "").strip()
            if not question or len(question) > MAX_QUESTION:
                abort(400)
            if provider.external:
                session["analyst_consent"] = identity
            data = load_data(folder)
            if not data or not data.get("snapshot"):
                flash("Sync the league before asking the Fantasy Analyst.", "warning")
            else:
                ask(question, conversation, provider, data, folder)
        return redirect(url_for("page", slug="analyst", _anchor="conversation"), code=303)

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8501, help="Local port (default 8501)")
    parser.add_argument("--data-dir", type=Path, help="Override FANTASY_DATA_DIR")
    options = parser.parse_args()
    create_app(options.data_dir).run(host="127.0.0.1", port=options.port, debug=False, load_dotenv=False)
