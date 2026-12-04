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

## Multi-day streaming planner

Open **Streaming** and click **Refresh and recalculate streaming** to fetch new ESPN roster, schedule, injury and waiver inputs and rebuild the rest-of-matchup plan. The tab shows the live acquisition budget, daily Add/Drop pairs, estimated usable points, alternatives and the expected lineup for each scoring day. The planner uses authenticated ESPN reads and writes a local advisory report.

```sh
python -m foundation all
python -m forecast
python -m streaming
```

`streaming.json` includes the ESPN scoring and matchup periods, acquisition limit and usage, pending claims, the first roster-lock deadline per day, expected points against the hold baseline, projected starters, protected roster players and scenario-specific risks. It is generated locally in `data/`; `--db`, `--forecasts` and `--out` override paths. All ESPN moves and lineup submissions are manual.

### Inputs and constraints

- **Live signing capacity.** The planner reads `transactionCounter.matchupAcquisitionTotals` and the league's signing settings. It identifies the first and last scoring day with ESPN's scoring-period roster view. For the per-scoring-period setting it multiplies the configured rate by the actual matchup length and rounds up, with an integer tolerance. It applies the season cap when enabled and reserves capacity for pending additions. Missing or inconsistent ESPN context stops plan generation. [ESPN signing rules](https://support.espn.com/hc/en-us/articles/360000974111-Change-Acquisition-and-Waiver-Settings-LM-Only)
- **Expected usable points.** The daily game export decomposes the injury-adjusted 14-day forecast into scheduled game contributions. The planner counts only unstarted games with an eligible starting slot, uses ESPN's lineup slot counts, and keeps today's locked players in their current slots. It enforces regular roster capacity and default-position caps. It plans all roster changes before the first league game of the day and honors ESPN's transaction scoring period. Players on IR stay there in every scenario. [ESPN lineup and roster locks](https://support.espn.com/hc/en-us/articles/360055424451-Lineup-and-Roster-Lock-Times)
- **Long-term roster value.** The planner keeps known undroppable players, injured and returning players flagged for review, pending transaction players and players with uncertain forecast value. At most two healthy roster players can be released. They must have a 14-day baseline per-opportunity rate within two points of the strongest eligible free agent, or a lower rate. A small tie-break favors releasing the weaker player when the projected matchup scores are equal.
- **Free agency and waivers.** The primary strategy uses available free agents. An optional waiver strategy requires an actual ESPN processing timestamp before the scoring-day cutoff and a successful claim. Pending moves and their linked players are reserved, and dropped players cannot be reacquired during the modeled sequence. Future free-agent availability can change before a planned move. [ESPN waiver claims](https://support.espn.com/hc/en-us/articles/360000071352-Claim-a-Player-Off-Waivers)

The solver uses a mixed-integer program to choose the roster after each day's moves and assign starters jointly across all remaining days. A per-day and overall shortlist bounds the search. A small tie-break favors using fewer adds and delaying equally productive moves. The hold baseline applies the same best-lineup rules to the current roster. Alternatives compare using an add today, waiting, keeping one unused, excluding the primary target, and a conditional waiver strategy when a claim can improve the plan. Each scenario is independent. A time-limited feasible solution is labeled as such. The planner supports this league's standard head-to-head points and traditional waiver settings. Salary-budget acquisitions, matchup game caps and unsupported lineup locks stop plan generation.

### Evaluation

The model was tested against exhaustive search on small multi-day slates, with separate cases for game locks, position caps, lineup crowding, protected players, pending adds, waiver cutoffs and matching a player's current NBA team to the forecast. Live evaluation compares projected lineup totals between strategies. The archived inputs lack contemporaneous pool, waiver and acquisition state for a historical transaction replay.

On December 4, 2026, ESPN reported two of three acquisitions used in matchup 7, with three scoring days left. The planner screened 208 eligible players and optimized over a shortlist of 28. Each reported strategy solved within the configured tolerance.

| Strategy | Acquisitions | Expected usable points | Gain versus hold |
| --- | ---: | ---: | ---: |
| Hold all three days | 0 | 182.41 | 0.00 |
| Add Daniss Jenkins today or on December 5 | 1 | 198.54 | +16.13 |
| Add De’Andre Hunter on December 6 if Jenkins is unavailable | 1 | 198.42 | +16.02 |

Both add plans paired the acquisition with Klay Thompson. The primary projection gained 16.13 points on December 5 and zero on the other days. Waiting preserved flexibility at the same projected score. Acquiring earlier reduced the chance of losing the target to a competing add.
