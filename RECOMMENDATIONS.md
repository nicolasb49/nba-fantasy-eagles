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

The **Players to Watch** board ranks available players whose modeled minutes or offensive involvement benefit from a published teammate absence. Each entry names the absent player and isolates that absence's share of projected next-game lift, games with modeled lift during the next 14 days, and supporting substitutions. **Add** requires the preferred live matchup plan to select the player. **Hold** indicates a source, injury, IR, waiver, freshness or acquisition-budget issue. **Watch** keeps the player on the shortlist while the preferred plan favors another move or waits. A player relying entirely on disputed absences is excluded from actionable replacement pairs and streaming plans until the source disagreement is resolved.

The engine compares the model's 7- and 14-day league-points totals for the current roster and only the latest FREEAGENT/WAIVERS pool. Candidate and drop must share at least one ESPN starting-position eligibility (slot IDs 0–6); the shared position is reported. It returns a primary replacement plus up to four ranked alternative player/drop pairs; alternatives are mutually exclusive options, not simultaneous moves. A gain over 14 days with at least two more projected points per game and a 10-game model sample is labeled `long_term`; this is a stronger short-horizon roster signal, not a season-long forecast. A 7-day gain of at least eight points that does not qualify as a long-term improvement is a `short_term_stream`. Other positive 14-day upgrades are labeled `mixed_horizon`. Expected benefit is candidate forecast minus drop forecast, with actual scheduled games already reflected in each horizon.

Here, "undervalued" means a positive model-projected replacement gain versus the roster player, not a market-price or ownership estimate; those values are not stored. Supported emerging trends are surfaced separately.

Rankings use the injury- and rotation-adjusted forecasts. A candidate tagged as a temporary vacancy qualifies for a stream only when the projected 7-day gain is at least eight points. The report names the teammates driving a vacancy or return pressure. Sustainable breakout candidates get watchlist priority when they have no qualifying replacement pair.

The report lists the five lowest 14-day roster projections and protects players with a missing projection or a forecast flagged for injury review. Available players flagged for injury review are watchlist-only. Holds can include next-game play probabilities and observed absence or return evidence. Risk context includes player-level 80% forecast intervals, sample size, trend, eligibility and injury status. Those intervals quantify uncertainty for each individual projection.

Replacement screening checks primary-position limits, snapshot locks and IR eligibility. Current acquisition settings and lineup-lock settings are copied from the league snapshot. The current snapshot reports traditional waivers, a Sunday 08:00 waiver process, 24-hour waiver period, per-game lineup locks and the raw matchup acquisition-limit value. ESPN's position-limit values are preserved as raw slot IDs rather than guessed. Current used/remaining acquisitions are not stored, so the report cannot confirm transaction capacity or waiver priority.

## Backtest and limitations

The report includes the existing chronological held-out forecast MAE and historical trend persistence for both horizons. In the December 4, 2026 evaluation, held-out MAE was 16.81 points at 7 days (ridge) and 29.16 at 14 days (boosting); supported rises sustained gains in 76.6% and 77.1% of historical 7- and 14-day samples. The main forecast documentation describes the split, schedule approximation and uncertainty in detail.

The [continuous learning ledger](LEARNING.md#what-is-measured) compares each newly issued swap with the players’ subsequent box-score totals. Earlier decisions cannot be reconstructed from available snapshots. The [rotation replay](FORECASTS.md#historical-evaluation) measures forecast and role-signal performance independently of roster transactions. Projected gains can change with game counts, injuries, trades, role changes and schedule revisions.

## Multi-day streaming planner

Use **Refresh all analysis** in the dashboard to fetch ESPN roster, schedule, injury and waiver inputs and rebuild the rest-of-matchup plan. The **Streaming** view shows the live acquisition budget, daily Add/Drop pairs, estimated usable points, alternatives and the expected lineup for each scoring day. The planner uses authenticated ESPN reads and writes a local advisory report.

```sh
python -m foundation all
python -m forecast
python -m streaming
```

`streaming.json` includes the ESPN scoring and matchup periods, acquisition limit and usage, pending claims, the first roster-lock deadline per day, expected points against the hold baseline, projected starters, protected roster players and scenario-specific risks. It is generated locally in `data/`; `--db`, `--forecasts` and `--out` override paths. All ESPN moves and lineup submissions are manual.

### Inputs and constraints

- **Planning budget.** Choose 2, 3 or 4 total additions for the current matchup in **Streaming** or **Matchup**. Each matchup starts at 3 and retains a saved choice across refreshes. The planner deducts `transactionCounter.matchupAcquisitionTotals` and pending additions and applies any season cap. ESPN's scoring-period roster view supplies the matchup's first and last days. The report shows a separate estimate from league settings, rounding up a per-scoring-period rate times the matchup length. Confirm eligibility in ESPN before making a move. [ESPN signing rules](https://support.espn.com/hc/en-us/articles/360000041232-Change-Acquisition-and-Waiver-Settings-LM-Only)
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

## Matchup intelligence

The **Matchup** view reads the current ESPN score, opponent roster, scoring-period boundaries and next published opponent. The current view compares each legal streaming plan's final score distribution and chances of a win, tie or loss. The upcoming view shows a fixed-roster preview with the opponent's projected starters, injury designations, recent results and open slots by day. Opponent odds are estimated from their best eligible lineup using rostered players. Late adds, lineup changes and injury news can change the result.

```sh
python -m foundation all
python -m forecast
python -m matchup
```

The command writes `data/matchup.json`. **Refresh all analysis** rebuilds this report from the same observation as Streaming. The CLI uses authenticated ESPN reads. [ESPN head-to-head scoring rules](https://support.espn.com/hc/en-us/articles/4669578914324-Scoring-Format)

### Simulation and optimization

- Begin with ESPN's recorded live totals. For games that have started, add only a prorated estimate of unearned points for locked starters, using the remaining NBA game clock. Future games use the existing injury-adjusted daily point and play projections. The next matchup starts from zero and gets a win forecast when its entire scoring window falls inside the daily forecast horizon.
- Simulate an absence or appearance for each player, then sample the appearance score around the forecast. Per-player noise uses up to 12 past appearances with shrinkage toward a common spread. Shared NBA-game and player-form shocks create correlation across starts, and repeated appearances also share an availability component. Simulated points are rounded to the league's scoring increment and ties follow the league rule. The current league uses no home bonus and records tied point totals separately.
- A mixed-integer solver maximizes wins over 96 search scenarios with the streaming planner's roster protection, budget and eligibility rules. Evaluate the resulting strategy alongside the points-optimal, hold, wait, immediate, reserve and eligible backup plans. Select on 4,096 separate draws using simulated win chance. Plans within 0.5 percentage points are treated as equivalent for selection, favoring fewer adds and higher expected points. Publish odds and score ranges from another 16,384 common draws. Conditional waivers are shown as alternatives.
- Opportunity indicators compare expected daily starter points and unused opponent slots. The scenario panel also shows the chance of winning when the opponent scores in their top or bottom quartile or receives a hypothetical 15-point scoring boost. Available starters are chosen before the random outcomes, so simulations cannot use hindsight to move an unexpectedly absent player to the bench.

### Evaluation on December 4, 2026

| Matchup 7 strategy | Expected final score | Win chance |
| --- | ---: | ---: |
| Hold the current roster | 720–733 | 39.7% |
| Add Daniss Jenkins and drop Klay Thompson | 736–733 | 52.5% |
| Use De’Andre Hunter as the backup | 735–733 | 51.9% |

With the initial score at 537–531, the selected move improved the projected win chance by 12.8 percentage points. The Friday and Saturday acquisition options had the same projection. On Saturday, the opponent had seven unused scoring slots in the projected lineup. In the next matchup the Eagles projected to a 65.9% win chance with both rosters held fixed.

The held-out NBA appearance check covered 4,347 games. An 80% interval using the earlier fitted variance scale covered 80.6% of their league-scored outcomes, compared with 85.3% before scaling. This check uses a trailing player mean on observed appearances. A separate score-only benchmark on 15 completed ESPN matchups achieved a Brier score of 0.114 after the first four days. The local archive lacks full historical roster, waiver and availability snapshots for an end-to-end calibration of the matchup simulator. Tests also cover a case where the lower-mean player increases the probability of winning.

## Trade intelligence and player valuation

The **Trades** view values all ESPN fantasy rosters and the local free-agent and waiver pool. Filter the valuation table by team and signal, or load a suggested package into the analyzer. The analyzer accepts any selection from the two ESPN rosters and shows projected usable points, risk scenarios, position fit, required cuts and conditional free-agent pickups for each team. **Refresh all analysis** updates the player values and packages. Offers and roster moves are performed manually in ESPN.

```sh
python -m foundation all
python -m forecast
python -m trades
```

The output is `data/trades.json`. The package generator verifies current roster ownership, trade locks, pending player transactions, trade counts and the deadline using ESPN. It assumes acceptance at analysis time and removes games before the league review period ends. The observed league uses a 24-hour review period, two veto votes and a four-center cap for the active roster. Incoming players are checked as active roster entries. The actual review and processing can delay an acquisition. [ESPN trade review](https://support.espn.com/hc/en-us/articles/360000036731-Trade-Review)

### Valuation and package fit

- **14-day points** use injury-adjusted game forecasts for scheduled NBA games. A player with current-team box-score history can receive a participation-adjusted fallback where the game forecast is missing. **56-day points** combine the near-term forecast with a weighted average of the player's latest 20 and eight scoring appearances and a participation estimate based on their last 30 NBA team games. Longer-run availability is reduced for current injuries, and players with limited or missing evidence are identified in the valuations.
- **Points above replacement** compare a player's totals to the median rate of the top five healthy, established free agents at their primary position, scaled to the player's scheduled games. **Trade value index** uses a schedule-neutral version of the healthier role baseline and a small ESPN-wide ownership adjustment. This index screens for large package disparities and gives injured starters some asset value even when their near-term production is low. It estimates player value from public signals. Actual trade prices and manager preferences are unavailable.
- **Buy-low and sell-high** identify recent scoring at least 3.5 points and 15% away from the durable per-team-game estimate. A buy-low candidate also needs sufficient appearances and broadly intact minutes. A sell-high tag requires limited evidence of a sustained minutes increase. Active injury designations receive a separate injury-dependent signal.
- **Usable lineup points** match players to eligible daily starter slots before and after each trade. Existing injured-reserve assets can contribute following a projected availability checkpoint. Activating a player uses active capacity and may require a modeled future cut. The same scoring gate applies when an IR player is traded. This checkpoint estimates lineup value under a possible recovery and does not establish a medical return date. The trade itself checks current active slots and position caps, excludes locked and undroppable players from planned cuts, and lists any cuts required to process the offer.
- **Uneven trades** can create roster vacancies. The baseline and post-trade totals are evaluated before optional pickups. A separate scenario prices those vacancies with current free agents after checking available slots, primary-position limits and season signing capacity. This gain depends on actual player availability and a legal acquisition at the time. The stress and upside cases reprice the traded players and cuts using separate short- and longer-run variation. For currently out IR acquisitions, the stress scenario includes zero contribution during the window.

Suggestions shortlist balanced 1-for-1, 2-for-1, 1-for-2 and 2-for-2 deals by each player's projected fit on the receiving roster and a durable value check. Surviving packages are scored for both teams' usable lineup gains. The ranking weights longer-run benefits and discounts near-term losses. The analyzer can evaluate larger user-selected packages.

### Evaluation

The box-score replay used 3,614 player-windows from eight weekly origins in the completed 2025/26 season. The 56-day model had a mean absolute error of **104.47 points** per player-window given the realized schedule, compared with **122.52** using the last five team games. In the same replay, **65.8% of 114 buy-low signals** beat the recent scoring rate, and **92.8% of 153 sell-high signals** failed to beat it. These overlapping windows evaluate form and scoring projections. The local archive has insufficient historical offers, rosters and injury observations to replay trades or calibrate acceptance.

On December 4, 2026, the live run had projections for 481 players, including 149 of 153 rostered players. It evaluated 279 legal packages and surfaced 10 offers across one-for-one, two-for-one and two-for-two trades. One sample swap improved usable points on both sides without a roster cut. The team receiving Onyeka Okongwu projected gains of 6.7 and 14.8 points over 14 and 56 days. The team receiving Cam Spencer projected gains of 16.1 and 56.6 points over those windows.

## Rest-of-season and playoff strategy

Open **Season strategy** for the ESPN playoff calendar, projected team and player points, positional depth, priority holds, free-agent targets and trade options. **Refresh all analysis** updates the schedule, projections and linked reports. Run `python -m learning` for the same workflow from the command line.

### Calendar and schedule fit

The planner reads the private league's matchup settings and last scoring day and checks the end of the regular season against ESPN's scoring-period roster view. When the playoff bracket is unseeded, it uses the configured round groupings only after reconciling them with the verified boundary and final scoring date. Playoff projections assume your team qualifies. [ESPN playoff scheduling](https://support.espn.com/hc/en-us/articles/4669389751956-Editing-Your-League-s-Playoff-Schedule)

The December 4 run verified **March 8–21, 2027** for the semifinal and **March 22–April 4** for the championship. The NBA schedule extends through **April 11**, so games after April 4 count toward NBA projections alone. The schedule table tracks published games, light slates of six NBA games or fewer, and back-to-backs. Grades compare playoff games plus half a point per light-slate game. Scores strictly above the 75th percentile are favorable and scores below the 25th percentile are unfavorable. Playoff dates and game counts update with ESPN schedule changes.

### Roster and trade decisions

- **Holds** use the loss in usable lineup points if a player were removed. A matching season report protects these players from short-horizon Add/Drop suggestions. The model respects ESPN lineup slots, active roster and positional limits, and possible later IR activations. Positional depth shows eligible active players and unfilled scoring slots on actual playoff slate days.
- **Free-agent targets** compare one legal swap or addition at a time against the current roster. The search protects the priority holds and uses the next 14 days, remaining season and each playoff round to expose timing tradeoffs. The live acquisition budget and roster lock still apply when making a move.
- **Trades** retain the 14-day and 56-day columns and add the fantasy season and playoff deltas for both sides. Ranking considers 56-day fit, season production scaled to the length of the remaining calendar, and half the playoff gain. The analyzer continues to price required cuts and conditional free-agent replacements.
- **Streaming** displays each plan's terminal-roster value after the current matchup. The season-balanced option compares matchup points, 60% of a typical remaining week’s regular-season gain and 75% of the average remaining playoff round gain. Conditional waiver alternatives appear separately. This weights playoff performance as a planning priority. A playoff berth is uncertain, and the original matchup-points ranking remains available.

### Evaluation on December 4, 2026

Over 3,614 player-windows from eight chronological origins in the completed 2025/26 NBA season, rest-of-season MAE was **163.24 points** versus **193.57** for a last-five-games baseline. On the last 28 NBA calendar days it was **79.47** versus **89.17**. These replays use realized game counts and historical box scores. The windows overlap, and the final NBA window evaluates scoring through season end rather than the previous fantasy league's playoff results.

The live report used 901 published upcoming NBA games. Phoenix and Dallas each had 16 games in the fantasy playoffs. The current roster projected 3,733.7 usable playoff points if it qualifies, with more empty flex and utility slots than primary-position slots. The strategy compared 192 feasible acquisition and release combinations.
