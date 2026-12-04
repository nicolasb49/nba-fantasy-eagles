# Roster recommendations

Generate a daily, local advisory report after refreshing the league data and player forecasts:

```sh
python3 -m foundation all
python3 -m forecast
python3 -m recommendations
python3 -m unittest discover -s tests -v
```

The default report is `data/recommendations.json` (ignored by Git). Override inputs or output with `--db`, `--forecasts`, and `--out`. The command requires forecasts for today's America/New_York date and the latest league snapshot. It reads SQLite in read-only mode and never submits ESPN transactions.

## How recommendations are ranked

The engine compares the model's 7- and 14-day league-points totals for the current roster and only the latest FREEAGENT/WAIVERS pool. Candidate and drop must share at least one ESPN starting-position eligibility (slot IDs 0–6); the shared position is reported. It returns a primary replacement plus up to four ranked alternative player/drop pairs; alternatives are mutually exclusive options, not simultaneous moves. A gain over 14 days with at least two more projected points per game and a 10-game model sample is labeled `long_term`; this is a stronger short-horizon roster signal, not a season-long forecast. A 7-day gain of at least eight points that does not qualify as a long-term improvement is a `short_term_stream`. Other positive 14-day upgrades are labeled `mixed_horizon`. Expected benefit is candidate forecast minus drop forecast, with actual scheduled games already reflected in each horizon.

Here, "undervalued" means a positive model-projected replacement gain versus the roster player, not a market-price or ownership estimate; those values are not stored. Supported emerging trends are surfaced separately.

Rankings use the injury- and rotation-adjusted forecasts. A candidate tagged as a temporary vacancy qualifies for a stream only when the projected 7-day gain is at least eight points. The report names the teammates driving a vacancy or return pressure. Sustainable breakout candidates get watchlist priority when they have no qualifying replacement pair.

The report lists the five lowest 14-day roster projections and protects players with a missing projection or a forecast flagged for injury review. Available players flagged for injury review are watchlist-only. Holds can include next-game play probabilities and observed absence or return evidence. Risk context includes player-level 80% forecast intervals, sample size, trend, eligibility and injury status. Those intervals quantify uncertainty for each individual projection.

Current acquisition settings and lineup-lock settings are copied from the league snapshot. The current snapshot reports traditional waivers, a Sunday 08:00 waiver process, 24-hour waiver period, per-game lineup locks and the raw matchup acquisition-limit value. ESPN's position-limit values are preserved as raw slot IDs rather than guessed. Current used/remaining acquisitions are not stored, so the report cannot confirm transaction capacity or waiver priority.

## Backtest and limitations

The report includes the existing chronological held-out forecast MAE and historical trend persistence for both horizons. In the December 4, 2026 evaluation, held-out MAE was 16.81 points at 7 days (ridge) and 29.16 at 14 days (boosting); supported rises sustained gains in 76.6% and 77.1% of historical 7- and 14-day samples. The main forecast documentation describes the split, schedule approximation and uncertainty in detail.

Local fantasy snapshots are too recent to reconstruct historical add/drop decisions, eligibility or acquisition capacity. The [rotation replay](FORECASTS.md#historical-evaluation) measures forecast and role-signal performance independently of roster transactions. Projected gains can change with game counts, injuries, trades, role changes and schedule revisions.
