# NBA Fantasy Eagles

**Version 2.0** · [System audit, benchmarks and limitations](AUDIT.md)

A local fantasy decision dashboard for ESPN basketball league **1099215579**, team **5**, season **2026/27**. One refresh builds player forecasts, roster advice, streaming and matchup plans, trade valuations, and playoff strategy. Python collects the underlying ESPN data into SQLite. The default backfill covers the regular-season schedule and box scores for 2025/26 and 2026/27. Fantasy availability, settings and injuries accumulate from the first successful observation.

## Run

Use Python 3.11+ on macOS or Linux with SQLite 3.25+ (3.38+ for the JSON queries below). The collector uses the standard library. Run these commands from the repository root.

```sh
python3 -m foundation all
python3 -m unittest discover -s tests -v
```

For a private league, copy the example to a local file, then enter the two cookie values from your signed-in ESPN session using a local editor. Exported environment variables of the same names take precedence. The collector reads the file as text.

```sh
install -m 600 .env.example .env
```

Run the copy command only during initial setup. Keep `ESPN_S2`, `SWID`, and the local database out of Git. The HTTP client sends cookies only to the fantasy endpoint, disables redirects, and never logs request headers. Database creation uses owner-only file permissions.

Each source can run independently. A failed source produces a nonzero exit code, and the other requested sources still run.

```sh
python3 -m foundation games                         # Previous and current seasons
python3 -m foundation injuries                      # Current reported injuries
python3 -m foundation league                        # All fantasy rosters and the available player pool
python3 -m foundation games --start-season 2025     # Add 2024/25 to the backfill
python3 -m foundation games --refresh-history       # Reconcile older corrections
python3 -m foundation --help
```

Season arguments use the ending year. For example, `--season 2027` requests 2026/27. Use `--db PATH` to change the default database at `data/fantasy.sqlite`. A periodic job can run the same `all` command with the repository as its working directory. A per-database lock prevents overlapping syncs.

## Sources and storage

| SQLite relation | Source and grain | Update behavior |
| --- | --- | --- |
| `games`, `schedule_sync` | One ESPN event across the 30 team schedules, with UTC tipoff, opponent IDs, home/away and status | Refresh the active season each run. Reconcile disappeared events only after fetching the whole schedule. Archive a season after a successful post-June refresh. |
| `player_games` | One identified ESPN athlete per final game, with shooting makes/attempts, rebounds, assists, steals, blocks, turnovers, fouls, minutes and participation | Commit each validated box atomically with its checkpoint. Retry missing boxes and refresh the last three days for corrections once per UTC day. |
| `unresolved_box_entries` | Source player entry and column labels when ESPN omits the athlete ID | Preserve the entry alongside its game for later reconciliation. |
| `injury_snapshots`, `injuries` | One ESPN injury-feed edition and its reports, including status, narrative, report time and stable player ID when available | Retain successive editions with their local observation time. Players can disappear from a subsequent edition. |
| `league_snapshots`, `fantasy_teams`, `fantasy_roster_entries`, `fantasy_players` | League settings, scoring period, every fantasy team and its roster, plus the paginated FREEAGENT/WAIVERS pool | Commit one complete observation after all pages succeed. Repeated IDs, a missing team, or failed authentication leave earlier observations available. Older snapshots can lack the full league directory. |
| `player_trends` | One identified appearance with game context, observed box-score outcomes, and previous-five-appearance averages | Window calculations partition by player and season and end one appearance before the row being predicted. |

The fantasy adapter follows the basketball league views and player-pool filters used by the ESPN API project. Public NBA data comes from ESPN's team schedules, game summaries and injury feed, so the join key across feeds is the ESPN athlete ID. NBA Stats' bulk endpoint timed out during implementation. Using a single ID namespace avoids name-based crosswalks. [ESPN fantasy client](https://github.com/cwendt94/espn-api) · [NBA Stats client](https://github.com/swar/nba_api) · [ESPN schedule feed](https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/1/schedule?season=2027&seasontype=2) · [ESPN injury feed](https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries?limit=100)

Event coverage follows ESPN's season type 2, which can include the NBA Cup final. Postponements keep their source status. Future tipoffs and opponents can change. DNP rows have null statistics. An athlete missing from an injury snapshot has no report in that edition. Historical game outcomes reflect the latest retrieved correction. Schedule revisions and earlier unknown injury or fantasy states cannot be reconstructed from a later backfill.

## Query the data

Run SQL in `sqlite3 data/fantasy.sqlite` or Python's `sqlite3`. Retrieve upcoming tipoffs using the schedule's status and time together.

```sql
SELECT tipoff, away, home FROM games
WHERE season = 2027 AND listed AND status = 'STATUS_SCHEDULED'
  AND julianday(tipoff) >= julianday('now')
ORDER BY tipoff, game_id LIMIT 10;
```

Inspect the most recent authenticated roster, player pool and scoring items. The JSON preserves ESPN's stat IDs, weights and other league-specific settings.

```sql
WITH latest AS (
  SELECT id FROM league_snapshots
  WHERE season = 2027 AND league_id = 1099215579 AND team_id = 5
  ORDER BY observed_at DESC LIMIT 1
)
SELECT status, player_id, player, slot, positions_json, injury_status
FROM fantasy_players JOIN latest ON snapshot_id = latest.id ORDER BY status, player;

SELECT json_extract(scoring_json, '$.scoringType') AS scoring_type,
       json_extract(scoring_json, '$.scoringItems') AS scoring_items
FROM league_snapshots
WHERE season = 2027 AND league_id = 1099215579 AND team_id = 5
ORDER BY observed_at DESC LIMIT 1;
```

Select **League teams** in the dashboard to see every ESPN fantasy team and its current lineup slots, including bench and IR. **Refresh all analysis** updates the roster and player pool before rebuilding the linked reports.

For training, select pregame features explicitly and split chronologically. Same-game box-score columns are outcomes. The first appearance has zero prior games and null rolling averages. For example, this query pairs previous-game features with a points target and the latest reported injury known before tipoff.

```sql
SELECT t.tipoff, t.player_id, t.opponent_id, t.at_home, t.prior_games,
       t.prior5_pts, t.prior5_minutes, t.pts AS target_pts,
       (SELECT i.status FROM injuries i
        WHERE i.player_id = t.player_id AND i.snapshot_id = (
          SELECT s.id FROM injury_snapshots s
          WHERE s.season = t.season AND julianday(s.observed_at) < julianday(t.tipoff)
          ORDER BY s.observed_at DESC, s.id DESC LIMIT 1
        ) ORDER BY i.reported_at DESC, i.report_id DESC LIMIT 1) AS pregame_report
FROM player_trends t ORDER BY t.tipoff, t.game_id, t.player_id;
```

For historical fantasy joins, apply the same observation-time cutoff and select the snapshot for the specific league, team and season. Injury and league snapshots contain only observations made while collection was running.

## Verify a sync

The following query should return zero after a successful backfill. The second reports coverage of unresolved identities. The offline tests use isolated fixtures and an in-memory database.

```sql
SELECT count(*) AS missing_boxes FROM games
WHERE listed AND final AND box_fetched_at IS NULL;

SELECT count(*) AS unresolved_entries FROM unresolved_box_entries;

PRAGMA integrity_check;
PRAGMA foreign_key_check;
```

## Forecasts

Generate 7- and 14-day player projections, prediction intervals and an injury watch. The [forecast workflow and backtest](FORECASTS.md) explains how availability and teammate workload affect projections and how temporary vacancies are distinguished from breakout candidates.

Collect and validate play-by-play with `python -m foundation rotations --season 2027 --rotation-limit 100`. The [rotation evaluation](FORECASTS.md#play-by-play-rotation-and-injury-intelligence) describes the historical comparison, the injury evidence gate, and how the findings reach the dashboard and analyst.

Turn current forecasts into roster-specific, advisory Add/Drop/Hold/Watchlist suggestions with the [recommendation workflow and backtest notes](RECOMMENDATIONS.md). Recommendations are local only; no ESPN transactions are submitted.

Plan multiple scoring days against ESPN's current signing budget with `python3 -m streaming` or the dashboard's **Streaming** view. [Multi-day streaming planner](RECOMMENDATIONS.md#multi-day-streaming-planner)

Compare strategies by simulated win chance and preview the next opponent with `python3 -m matchup` or the **Matchup** view. [Matchup intelligence](RECOMMENDATIONS.md#matchup-intelligence)

Estimate league-specific player value and try trades in the **Trades** view or generate a read-only report with `python3 -m trades`. [Valuation methods and trade analysis](RECOMMENDATIONS.md#trade-intelligence-and-player-valuation)

Use **Season strategy** for rest-of-season forecasts, actual ESPN playoff dates, NBA schedule grades and hold, acquisition and trade targets. The same valuations power season-aware streaming comparisons. [Rest-of-season and playoff strategy](RECOMMENDATIONS.md#rest-of-season-and-playoff-strategy)

Run the local dashboard for roster forecasts, ranked recommendations, emerging players, historical player trends, and model evaluation. Install its dependencies with `python3 -m pip install -r requirements-app.txt`, then launch with `python app.py`. [Dashboard setup guide](APP.md)

Schedule ESPN refreshes and forecasts, review timestamped advice against later game outcomes, and see the latest alerts and daily digest in the dashboard. [Continuous learning and alerts](LEARNING.md)

Ask natural-language questions and run trade or streaming hypotheticals in the dashboard’s **Fantasy Analyst** view. [Local Ollama and hosted model setup](ANALYST.md)
