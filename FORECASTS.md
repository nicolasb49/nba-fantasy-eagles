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

Each horizon learns points per team opportunity and multiplies that rate by scheduled games for the live total. Current injury reports and fantasy injury designations flag players for review and suppress emerging-candidate alerts. The missed-next-game column estimates the total if one scheduled opportunity is lost at the predicted rate. The primary projection embeds recent participation. There is too little archived injury history to estimate a status-specific return probability. Use the scenario alongside the main estimate for a newly injured player. Team changes, late scratches and schedule changes can materially change the outcome.

## Historical evaluation

Weekly origins sample players known at that time. All features end before the origin. Labels cover the following 7 or 14 calendar days, and incomplete windows are excluded. We hold out whole dates across all players. At the 45%, 64% and 80% chronological boundaries we start model selection, interval calibration and final testing, respectively. Training and validation labels must finish by the next boundary. Overlapping player windows and shared games make rows statistically dependent.

For each horizon, compare last-five and last-fifteen means, standardized ridge regression and histogram gradient boosting. Choose the lowest validation MAE, then fit through the calibration boundary and freeze that model for calibration, testing and today's forecasts. Outcomes per opportunity use realized games as a training denominator only. Primary backtest totals use trailing 21-day team schedule pace, because archived pregame schedule editions are unavailable. Conditional MAE separately measures performance given the eventual game count. Live forecasts use the current published fixture list. Availability and injury snapshots only annotate live outputs. The historical evaluation uses the latest corrected game logs and does not recreate contemporaneous stat revisions.

The nominal 80% prediction band uses the calibration set's absolute conditional total errors. The same horizon-specific width applies across players; zero scheduled games produce a zero projection and band. Held-out coverage is empirical and can vary by workload, injury and season. The report also measures how often each historical trend group subsequently exceeded its preceding comparison-period mean per team game. That evaluation covers on-court signals; historical fantasy availability and injury gating could not be evaluated.

### December 4, 2026 run

The held-out sample contained six weekly origins per horizon, with 2,872 player-origins at 7 days and 2,894 at 14 days. Errors below are absolute fantasy points per player-window, averaged using the historical schedule-pace approximation.

| Model | 7-day MAE | 14-day MAE |
| --- | ---: | ---: |
| Last five mean | 17.50 | 31.97 |
| Last fifteen mean | 17.34 | 30.67 |
| Ridge | 16.81 | 29.36 |
| Gradient boosting | 16.76 | 29.16 |

Validation selected ridge for 7 days and boosting for 14 days. With known game counts their test MAEs were 15.32 and 26.99. The nominal 80% bands covered 82.9% of held-out totals at each horizon, with half-widths of 26.95 and 47.53 points. For supported rises, 76.6% of 299 seven-day observations and 77.1% of 314 fourteen-day observations sustained a gain over the earlier comparison period. Unconfirmed rises sustained gains 60.1% and 62.6% of the time. This measures persistence above the earlier level, which can include a partial reversal of the recent spike.
