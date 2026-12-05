# Forecasts and emerging players

From the repository root, install the ML dependencies in a Python 3.13 environment. Refresh the database, then run the forecast. On a day when games have already started, each live projection covers the remaining scheduled games.

```sh
python3 -m pip install -r requirements-ml.txt
python3 -m foundation all
python3 -m forecast
python3 -m unittest discover -s tests
```

The command uses the locally fitted model or initializes one from SQLite, then writes `data/forecasts/players.csv`, `daily_games.csv`, `injury_watch.csv` and `evaluation.json`. Each forecast covers today through day 6 or day 13, using the America/New_York basketball calendar. Filter the forecast on `availability=ROSTER` for team 5 or on `emerging_candidate=True` for free agents and waiver players with a role or production signal and a clear availability screen. Rank candidates within one horizon. A player needs a current-season box-score record in the preceding 28 days to receive a points estimate. The injury watch includes identified reports for players without projections. The daily-game export covers projected NBA players across the league, including opponent rosters, and contains the expected points and play estimate for each unstarted game from the 14-day model. The streaming and matchup planners verify the forecast timestamp and league snapshot ID across both forecast files.

See [Continuous learning and alerts](LEARNING.md) for forecast history, live calibration, model reuse and challenger promotion.

## Target and evidence

The target is the player's cumulative ETown fantasy points on the team they represented at the forecast origin. The model assumes they stay with that team. It applies the league's current ten stat weights to both seasons, defining a common historical target. A DNP or absence from a team game contributes zero. Per-game scoring, minutes, starts and involvement therefore reflect both participation and production. Unidentified box-score entries from the foundation cannot be linked and may depress an individual's historical total.

Features use the latest five and fifteen team opportunities. Efficiency is total points divided by twice the sum of field goal attempts and 0.44 times free throw attempts. Involvement is attempts plus 0.44 times free throw attempts, assists and turnovers, per team game. It measures box-score activity. Compare the latest five games with the preceding ten using the four delta columns. A supported rise requires at least five comparison games, higher average fantasy points, minutes and involvement, and four of the latest five fantasy totals above the earlier median. Efficiency is reported independently because increased minutes can sustain improvement without better shooting.

Every forecast also reports an exponentially weighted five-opportunity fantasy average, 15-opportunity fantasy volatility, and pre-origin role/production change labels. A role increase or decrease requires standardized changes of at least 1.5 in both minutes and involvement; a production increase or decrease uses the same threshold for fantasy points. Standardization uses the preceding ten-opportunity standard deviation plus one unit of the corresponding feature. Fewer than five comparison opportunities yields "insufficient history." These are descriptive signals, not hard-coded projection boosts.

Each horizon learns fantasy points per team opportunity and multiplies that rate by scheduled team games. The injury and rotation model updates that baseline at the player-game level.

## Injury and rotation model

The model joins ESPN injury reports, public box scores and fantasy designations by ESPN athlete ID. The latest eligible public edition takes priority. Publication, local observation and individual report timestamps must precede the forecast cutoff. The edition's publication and observation must both be within 36 hours. A fresh fantasy designation can fill a gap. An explicit active fantasy tag after a recent risk tag can indicate clearance. Completed boxes can supersede an older restrictive report when the player subsequently appeared. Unmatched IDs and older editions provide no estimate. A box-score absence can reflect a coach's decision, illness, injury, rest or an unobserved roster move. Its cause stays unspecified. [ESPN injury feed](https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries?limit=100)

- **Availability and return risk.** The baseline is the share of the latest five team games with an appearance. The model uses provisional next-game play probabilities of 0% for out or inactive statuses, 20% for doubtful, 55% for questionable, 65% for day-to-day, 90% for probable and 100% for available. These apply at lead zero or to the first game within one calendar day, then decay toward the participation baseline. After two consecutive misses an established rotation player gets at most 20% until stronger evidence appears. Returns use the first two appearances after at least three misses, or an explicit clearance after a comparable absence. The return adjustment uses the player's observed minutes when available and reduces expected early workload when it is below their prior role. Availability stabilizes toward at least 85% for an established player returning to the rotation. These inputs are scenario assumptions and do not estimate a medical return date.
- **Teammate minutes and offensive involvement.** Compare up to 36 completed games in the current team stint. With/without comparisons give more weight to candidates who gained minutes or involvement when a rotation teammate missed time. Small samples shrink toward recent role and similarity in offensive involvement per minute. Lost minutes and involvement move to eligible rotation players within per-player workload caps. A return can reverse that transfer. Transfers use the change in expected workload relative to the most recent five team games, so a vacancy already reflected in that baseline adds no duplicate boost. Fantasy scoring uses the player's own fantasy points per minute and a discounted estimate for extra involvement.
- **Opportunity tags.** A temporary vacancy requires a meaningful projected gain in both minutes and involvement from teammate absences, or a repeated role gain with historical support during an ongoing vacancy. A sustainable breakout candidate needs at least three of the latest five games above the earlier role by at least three minutes and two involvement units. At least two of those games must come with the rest of the known core rotation available. A rotation watch has a repeated gain and limited evidence under an intact rotation. Return pressure flags a meaningful projected loss of minutes as teammates come back. Opportunity tags can trigger before fantasy points rise.

`players.csv` includes the adjusted forecast, `baseline_forecast`, `opportunity_adjustment`, expected appearances, projected minutes and involvement, next-game availability and conditional minutes, availability evidence, and named teammate drivers. `if_next_game_missed` sums the remaining game estimates with the first scheduled game removed. The forecast bands retain the original calibrated widths around the adjusted total. `injury_watch.csv` shows fresh source listings, observed absence streaks and returns across NBA teams. Historical reports accumulate through `python3 -m foundation injuries` or `python3 -m foundation all`.

## Historical evaluation

Weekly origins sample players known at that time. All features end before the origin. Labels cover the following 7 or 14 calendar days, and incomplete windows are excluded. We hold out whole dates across all players. At the 45%, 64% and 80% chronological boundaries we start model selection, interval calibration and final testing, respectively. Training and validation labels must finish by the next boundary. Overlapping player windows and shared games make rows statistically dependent.

For each horizon, compare last-five and last-fifteen means, standardized ridge regression and histogram gradient boosting. Choose the lowest validation MAE, then fit through the calibration boundary and freeze that model for calibration, testing and today's forecasts. Separately evaluate challenger models with exponentially weighted training observations (180- and 365-day half-lives) and an expanded feature set (weighted average, volatility and standardized shifts). Challengers are shadow-only: they do not replace the selected point model unless they improve validation. Outcomes per opportunity use realized games as a training denominator. The primary backtest estimates total games with trailing 21-day team schedule pace because archived schedule editions are unavailable. Conditional MAE separately measures performance given the eventual game count. Live forecasts use the published fixture list. Historical outcomes come from the latest corrected boxes.

`opportunity_replay` uses each frozen test origin and the eventual game dates for both the baseline and adjusted model. It compares fantasy-point MAE, minute and involvement MAE per team game, interval coverage, and the same metrics on rows with an adjustment. It also checks whether opportunity groups subsequently gained role or production. The early-signal slice requires the recent fantasy average to be less than two points above the earlier average. For role persistence, the replay checks the 7-day window or the second week of the 14-day window against the minutes and involvement from the earlier comparison period. Replayed boxes reveal participation alone. Historical fantasy availability, timestamped roster transactions and injury causes are outside this comparison.

`opportunity.injury_report_replay` separately matches completed games against genuine ESPN editions observed before tipoff. It compares the status-based estimate with recent participation using Brier scores and counts by status. With zero eligible player-games it reports a zero sample and null scores. This check can accumulate evidence as new snapshots and completed games arrive.

Prediction bands use 80% conformal-style quantiles of calibration-period absolute conditional total errors. The 7-day forecast keeps a pooled width. The 14-day forecast uses low/mid/high player-volatility groups, with cutpoints learned from calibration rows and a separate width per group; groups with fewer than 100 calibration rows fall back to the pooled width. Zero scheduled games produce a zero projection and band. Group calibration improves interval sharpness in this backtest but is not an independent-coverage guarantee: player windows overlap, the holdout contains only six weekly origins, and future seasons may differ. The method is a provisional choice after historical comparison; treat the reported coverage as exploratory and monitor future refreshes. The report records both pooled and volatility-conditioned coverage. It also measures how often each historical trend, role-shift and production-shift group subsequently changed in the indicated direction. These are diagnostic associations, not causal claims; historical fantasy availability and injury gating could not be evaluated.

### December 4, 2026 run

The held-out sample contained six weekly origins per horizon, with 2,872 player-origins at 7 days and 2,894 at 14 days. Errors below are absolute fantasy points per player-window, averaged using the historical schedule-pace approximation.

| Model | 7-day MAE | 14-day MAE |
| --- | ---: | ---: |
| Last five mean | 17.50 | 31.97 |
| Last fifteen mean | 17.34 | 30.67 |
| Ridge | 16.81 | 29.36 |
| Gradient boosting | 16.76 | 29.16 |

Validation selected ridge for 7 days and boosting for 14 days. With known game counts their test MAEs were 15.32 and 26.99. Pooled 80% bands covered 82.9% of held-out totals at both horizons, with half-widths of 26.95 and 47.53 points. The deployed 14-day volatility-conditioned bands covered 80.8% with a 43.31-point average half-width. Their low-, mid- and high-volatility coverage was 78.9%, 84.7% and 79.7%; corresponding half-widths were 27.00, 49.31 and 61.41 points. At 7 days the candidate volatility bands covered only 79.4% overall, including 73.0% for low-volatility players, so the pooled band remains deployed.

The point-model challengers did not provide a consistent improvement. Deltas below are versus the existing validation-selected model; negative MAE deltas are better.

| Horizon | Challenger | Validation MAE delta | Held-out MAE delta |
| --- | --- | ---: | ---: |
| 7 days | Extended ridge features | +0.040 | +0.052 |
| 7 days | 365-day decay ridge | +0.002 | +0.008 |
| 14 days | Extended ridge features | -0.108 | +0.155 |
| 14 days | 365-day decay boosting | +0.028 | -0.034 |

The extended ridge model narrowly won 14-day validation but lost on the later holdout; 365-day-decay boosting slightly improved that holdout but did not improve validation. Other decay variants showed the same lack of a consistent win. The live point models therefore remain ridge for 7 days and boosting for 14 days.

The role-change diagnostic showed directional persistence for 66.3% of 89 seven-day role increases and 79.3% of 92 fourteen-day role increases. Role decreases persisted in the negative direction for 68.5% of 54 seven-day rows, but only 50.8% of 63 fourteen-day rows. Production increases persisted for 60.4% of 144 seven-day and 71.7% of 145 fourteen-day rows. These groups are small relative to the full holdout and should guide review, not drive an automatic add/drop.

For supported rises, 76.6% of 299 seven-day observations and 77.1% of 314 fourteen-day observations sustained a gain over the earlier comparison period. Unconfirmed rises sustained gains 60.1% and 62.6% of the time. This measures persistence above the earlier level, which can include a partial reversal of the recent spike.

### December 4, 2026 rotation replay

| Metric | 7-day baseline | 7-day adjusted | 14-day baseline | 14-day adjusted |
| --- | ---: | ---: | ---: | ---: |
| Fantasy points MAE per window | 15.32 | 15.11 | 26.99 | 26.87 |
| Fantasy points MAE on adjusted rows | 16.38 | 15.68 | 30.13 | 29.77 |
| Minutes MAE per team game | 4.92 | 4.82 | 4.90 | 4.85 |
| Involvement MAE per team game | 3.11 | 3.06 | 3.03 | 3.00 |
| Coverage with the existing 80% interval widths | 82.9% | 83.1% | 80.8% | 80.2% |

The adjustment moved 877 of 2,872 seven-day forecasts and 960 of 2,894 fourteen-day forecasts by more than 0.01 points. At 14 days, temporary vacancies and return pressure had higher fantasy-point error after adjustment, even though aggregate MAE improved.

In the early-signal slice, 30 of 44 temporary vacancies (68%) and 15 of 25 sustainable breakout candidates (60%) improved on their recent fantasy scoring rate within seven days. In the full 14-day sample, the elevated role persisted into week two in 39 of 79 sustainable candidates (49%) and 68 of 146 temporary vacancies with sufficient history (47%). The small separation and the six shared weekly origins support using the breakout tag as a watchlist signal. The archive had no completed games with eligible pregame injury reports, so status-based probabilities and injury-specific performance penalties remain unvalidated.

## Rest-of-season forecast

The season model uses the daily injury-adjusted forecast for the next 14 NBA scoring days and the league's steady scoring and participation estimate for subsequent games. It sums published games through the end of the NBA regular season and separately through the verified fantasy scoring deadline. Missing games are excluded until ESPN publishes them. Each player keeps their current NBA team in the projection. Long-term production, injury recovery, role changes, trades and late-season rest remain uncertain, so the dashboard shows a base projection and stress and upside cases.

Generate the season projections with `python -m trades` after refreshing league data and `python -m forecast`. This writes them to the player valuation report and updates the season strategy tab, trade comparisons and season-aware roster analysis. [Season and playoff strategy](RECOMMENDATIONS.md#rest-of-season-and-playoff-strategy)
