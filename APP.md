# Local decision dashboard

The dashboard combines the SQLite collector, the 7-/14-day forecasting pipeline, and roster recommendations in a local Flask app with a responsive interface. It runs on macOS, including Apple Silicon.

## One-time setup

Use Python 3.13, then install the dashboard and model dependencies in a virtual environment:

```sh
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements-app.txt
test -f .env || install -m 600 .env.example .env
```

Edit `.env` locally with both ESPN cookie values (`ESPN_S2` and `SWID`). Never share or commit that file. The collector sends credentials only to ESPN's fantasy endpoint.

## Start the app

```sh
python -m learning
python app.py
```

Open [the dashboard](http://127.0.0.1:8501). The app binds to `127.0.0.1` and serves its charts and assets locally. If port 8501 is in use, run `python app.py --port 8502`. The sidebar links to each analysis. On mobile, open it using the menu next to **My league**. The first page shows the current matchup, next roster move, injury alerts, and learning status. See [Continuous learning and alerts](LEARNING.md) for the hourly refresh.

- **Refresh all analysis** collects ESPN/NBA data, issues forecasts and advice, then updates both planning views, trade valuations and season projections. The same workflow runs hourly.
- **Forecast from local data**, in the menu beside the refresh button, uses the existing database. Previously issued live reports carry their original versions until a full refresh. Same-day season holds for the same roster remain protected during local-only refreshes.

The app displays refresh failures and marks older reports with their data provenance. Dashboard advice is read-only. SQLite, forecast files, recommendation reports, and cookies stay local and are ignored by Git.

For a non-default data directory, set `FANTASY_DATA_DIR=/absolute/path` or use `python app.py --data-dir /absolute/path`. The directory uses `fantasy.sqlite`, `forecasts/players.csv`, `forecasts/daily_games.csv`, `forecasts/injury_watch.csv`, `forecasts/evaluation.json`, `recommendations.json`, `streaming.json`, `matchup.json` and `trades.json`.

## Dashboard sections

- **Fantasy Analyst** offers conversational questions and what-if scenarios using dashboard evidence. See [local Ollama and hosted model setup](ANALYST.md).
- **Daily summary** shows the next roster move, players to watch, injury and rotation alerts, and the refresh and retraining status.
- **Roster overview:** current roster, 7-/14-day projected points and game counts, uncertainty bounds, injury designations, and lower-projection roster slots.
- **League teams** shows the last sync time, all fantasy teams and roster counts. Choose a team or view all player assignments, lineup slots, position eligibility and ESPN injury designations.
- **Add / Drop** shows the next roster move, 7- and 14-day player comparisons, forecast risks, league rules, Holds, and Watchlist.
- **Streaming** shows live acquisitions remaining, daily Add/Drop pairs, projected starters and the gain from acting today, waiting or keeping the roster.
- **Matchup** shows the current score, simulated odds by streaming strategy, opponent schedule gaps and a preview of the next opponent.
- **Trades** shows league-wide player valuations, buy-low and sell-high signals and an interactive two-sided analyzer with roster cuts and replacement scenarios.
- **Season strategy** shows individual rest-of-season forecasts, the verified ESPN playoff calendar, schedule grades, projected positional depth and hold, acquisition and trade targets.
- **Emerging players** ranks available players by forecast horizon and opportunity type. The injury watch shows source reports, observed absences and returns.
- **Player analysis** shows availability evidence, published injury details and estimated return dates, teammate drivers, projection intervals, recent role changes and the league-scored game log. Validated play-by-play adds closing lineups, garbage-time minutes, substitutions and a teammate comparison selector.
- **Backtest & trends** reports historical forecast error, interval coverage, role-signal persistence, the box-score rotation replay and pregame injury report coverage.

Daily summary, Add / Drop, Streaming, Matchup, Season strategy and Fantasy Analyst use the preferred live matchup plan for the next roster move. It accounts for remaining ESPN acquisitions, lineup slots and roster deadlines. The first step can be an add, a scheduled wait or a hold. After a deadline passes or a new forecast supersedes the plan, run **Refresh all analysis** to confirm the next step. The other scenarios show how different players, timelines and goals affect the projections.

The roster's summed forecast is a player-total reference, not a lineup-optimized matchup projection. Individual prediction intervals are not calibrated intervals for the difference between an add/drop pair. The historical evaluation cannot replay transactions because earlier fantasy pool, roster, and acquisition snapshots were not collected. See [FORECASTS.md](FORECASTS.md) and [RECOMMENDATIONS.md](RECOMMENDATIONS.md) for modeling and decision limitations.

The Streaming view compares the seasonal value of the roster left after each move sequence. See the [version 2.0 audit](AUDIT.md) for verified functionality and remaining assumptions.

## Tests

```sh
python -m unittest discover -s tests -v
```
