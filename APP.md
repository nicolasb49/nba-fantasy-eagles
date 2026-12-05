# Local decision dashboard

The dashboard combines the SQLite collector, the 7-/14-day forecasting pipeline, and roster recommendations in a local Streamlit app. It is designed to run on macOS, including Apple Silicon, without a hosted service.

## One-time setup

Use Python 3.13, then install the dashboard and model dependencies in a virtual environment:

```sh
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements-app.txt
install -m 600 .env.example .env
```

Edit `.env` locally with both ESPN cookie values (`ESPN_S2` and `SWID`). Never share or commit that file. The collector sends credentials only to ESPN's fantasy endpoint.

## Start the app

```sh
python -m learning --reports
streamlit run app.py --server.address 127.0.0.1
```

Open the local URL printed by Streamlit (normally `http://127.0.0.1:8501`). The checked-in Streamlit config binds to `127.0.0.1` and disables usage telemetry. The hourly local refresh is described in [Continuous learning and alerts](LEARNING.md). The sidebar also supports manual refreshes:

- **Sync data + update everything** collects ESPN/NBA data and rebuilds forecasts, recommendations, streaming plans, matchup simulations and trade valuations.
- **Update forecasts only** uses the already-collected local database.
- **Refresh league rosters** in the **League teams** tab updates the ESPN team directory, rosters and free-agent/waiver pool without retraining forecasts.
- **Refresh and recalculate streaming** in the **Streaming** tab also refreshes the current ESPN signing budget before optimizing.
- **Refresh matchup analysis** in the **Matchup** tab also loads the live score and opponent lineups before comparing win chances.
- **Refresh trade analysis** in the **Trades** tab updates the ESPN rosters, injury and game forecasts and recalculates both the valuations and suggested packages.

The app displays refresh failures and warns when recommendations do not match today's NBA date or latest roster snapshot. The app does not refresh on page load and does not submit ESPN transactions. SQLite, forecast files, recommendation reports, and cookies remain local and are ignored by Git.

For a non-default data directory, set `FANTASY_DATA_DIR=/absolute/path` before starting Streamlit. The directory uses `fantasy.sqlite`, `forecasts/players.csv`, `forecasts/daily_games.csv`, `forecasts/injury_watch.csv`, `forecasts/evaluation.json`, `recommendations.json`, `streaming.json`, `matchup.json` and `trades.json`.

## Dashboard sections

- **Fantasy Analyst** offers conversational questions and what-if scenarios using dashboard evidence. See [local Ollama and hosted model setup](ANALYST.md).
- **Daily summary** shows the top swap, players to watch, injury and rotation alerts, and observed outcomes for issued forecasts and advice.
- **Roster overview:** current roster, 7-/14-day projected points and game counts, uncertainty bounds, injury designations, and lower-projection roster slots.
- **League teams** shows the last sync time, all fantasy teams and roster counts. Choose a team or view all player assignments, lineup slots, position eligibility and ESPN injury designations.
- **Add / Drop:** ranked alternatives, paired drop, positional fit, schedule-aware expected gain, forecast risks, league acquisition and lock settings, Holds, and Watchlist.
- **Streaming** shows live acquisitions remaining, daily Add/Drop pairs, projected starters and the gain from acting today, waiting or keeping the roster.
- **Matchup** shows the current score, simulated odds by streaming strategy, opponent schedule gaps and a preview of the next opponent.
- **Trades** shows league-wide player valuations, buy-low and sell-high signals and an interactive two-sided analyzer with roster cuts and replacement scenarios.
- **Season strategy** shows individual rest-of-season forecasts, the verified ESPN playoff calendar, schedule grades, projected positional depth and hold, acquisition and trade targets.
- **Emerging players** ranks available players by forecast horizon and opportunity type. The injury watch shows source reports, observed absences and returns.
- **Player analysis** shows estimated availability and minutes, teammate drivers, projection intervals, recent role changes and the league-scored game log.
- **Backtest & trends** reports historical forecast error, interval coverage, role-signal persistence, the box-score rotation replay and pregame injury report coverage.

The roster's summed forecast is a player-total reference, not a lineup-optimized matchup projection. Individual prediction intervals are not calibrated intervals for the difference between an add/drop pair. The historical evaluation cannot replay transactions because earlier fantasy pool, roster, and acquisition snapshots were not collected. See [FORECASTS.md](FORECASTS.md) and [RECOMMENDATIONS.md](RECOMMENDATIONS.md) for modeling and decision limitations.

**Refresh season strategy** rebuilds the season model and its linked trade, recommendation and streaming reports. The Streaming tab compares the seasonal value of the roster left after each move sequence.

## Tests

```sh
python -m unittest discover -s tests -v
```
