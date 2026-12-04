# Forecasts and emerging players

From the repository root, install the ML dependencies in a Python 3.13 environment. Refresh the database, then run the daily forecast before the first NBA game of the day.

```sh
python3 -m pip install -r requirements-ml.txt
python3 -m foundation all
python3 -m forecast
python3 -m unittest discover -s tests
```

The command trains from SQLite and writes `data/forecasts/players.csv` and `evaluation.json`. Both files are local. Each forecast covers today through day 6 or day 13, using the America/New_York basketball calendar. Filter the CSV on `availability=ROSTER` for team 5, or on `emerging_candidate=True` for available players with a sustained role increase. Rank candidates within one horizon. A player needs a box-score record for the current season in the preceding 28 days. Players without that history receive no estimate.

## Target and evidence

The target is the player's cumulative ETown fantasy points on the team they represented at the forecast origin. The model assumes they stay with that team. It applies the league's current ten stat weights to both seasons, defining a common historical target. A DNP or absence from a team game contributes zero. Per-game scoring, minutes, starts and involvement therefore reflect both participation and production. Unidentified box-score entries from the foundation cannot be linked and may depress an individual's historical total.

Features use the latest five and fifteen team opportunities. Efficiency is total points divided by twice the sum of field goal attempts and 0.44 times free throw attempts. Involvement is attempts plus 0.44 times free throw attempts, assists and turnovers, per team game. It measures box-score activity. Compare the latest five games with the preceding ten using the four delta columns. A supported rise requires at least five comparison games, higher average fantasy points, minutes and involvement, and four of the latest five fantasy totals above the earlier median. Efficiency is reported independently because increased minutes can sustain improvement without better shooting.

Every forecast also reports an exponentially weighted five-opportunity fantasy average, 15-opportunity fantasy volatility, and pre-origin role/production change labels. A role increase or decrease requires standardized changes of at least 1.5 in both minutes and involvement; a production increase or decrease uses the same threshold for fantasy points. Standardization uses the preceding ten-opportunity standard deviation plus one unit of the corresponding feature. Fewer than five comparison opportunities yields "insufficient history." These are descriptive signals, not hard-coded projection boosts.

Each horizon learns points per team opportunity and multiplies that rate by scheduled games for the live total. Current injury reports and fantasy injury designations flag players for review and suppress emerging-candidate alerts. The missed-next-game column estimates the total if one scheduled opportunity is lost at the predicted rate. The primary projection embeds recent participation. There is too little archived injury history to estimate a status-specific return probability. Use the scenario alongside the main estimate for a newly injured player. Team changes, late scratches and schedule changes can materially change the outcome.

## Historical evaluation

Weekly origins sample players known at that time. All features end before the origin. Labels cover the following 7 or 14 calendar days, and incomplete windows are excluded. We hold out whole dates across all players. At the 45%, 64% and 80% chronological boundaries we start model selection, interval calibration and final testing, respectively. Training and validation labels must finish by the next boundary. Overlapping player windows and shared games make rows statistically dependent.

For each horizon, compare last-five and last-fifteen means, standardized ridge regression and histogram gradient boosting. Choose the lowest validation MAE, then fit through the calibration boundary and freeze that model for calibration, testing and today's forecasts. Separately evaluate challenger models with exponentially weighted training observations (180- and 365-day half-lives) and an expanded feature set (weighted average, volatility and standardized shifts). Challengers are shadow-only: they do not replace the selected point model unless they improve validation. Outcomes per opportunity use realized games as a training denominator only. Primary backtest totals use trailing 21-day team schedule pace, because archived pregame schedule editions are unavailable. Conditional MAE separately measures performance given the eventual game count. Live forecasts use the current published fixture list. Availability and injury snapshots only annotate live outputs. The historical evaluation uses the latest corrected game logs and does not recreate contemporaneous stat revisions.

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
