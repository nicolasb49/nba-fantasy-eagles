# Continuous learning and alerts

Run the dashboard's **Daily summary** tab to see the current add/drop, a short watchlist, significant injury and rotation news, and the refresh status. The same summary is available in `data/daily-summary.md`. The app uses a local notification inbox. Refreshes update the same digest throughout the Europe/Berlin day. Forecast windows and evaluation origins follow the NBA's America/New_York calendar.

## Run locally

From the repository root, use the app's Python environment and existing ESPN credentials in `.env`.

```sh
.venv/bin/python -m learning                 # Refresh ESPN, forecast, value players, issue advice
.venv/bin/python -m learning --reports       # Also rebuild streaming and matchup reports
.venv/bin/python -m learning --skip-sync     # Forecast from the current local observations
.venv/bin/python -m learning --assess-retraining
```

By default the job uses `data/`. Set `FANTASY_DATA_DIR` or use `--data-dir /absolute/path` to share a different directory with the dashboard. The job updates the source database first, evaluates mature forecasts, builds new outputs in a staging directory and records predictions, advice and alerts in one SQLite transaction. If a source sync fails, the previous issued reports remain on disk. If season valuations fail, core forecasts and standard add/drop advice still publish and the refresh status records the error. The dashboard flags stale advice or stale source inputs. **Streaming** and **Matchup** can refresh independently or through the full dashboard refresh.

The scheduled job and the dashboard's main refresh buttons use the same per-directory lock. The standalone `forecast` and `recommendations` commands remain available for individual reports. Use `learning` to issue the pair together and record history.

### Install the hourly macOS job

```sh
mkdir -p data "$HOME/Library/LaunchAgents"
agent="$HOME/Library/LaunchAgents/local.nba-fantasy-eagles.learning.plist"
.venv/bin/python -m learning launch-agent > "$agent"
plutil -lint "$agent"
launchctl bootstrap "gui/$(id -u)" "$agent"
launchctl print "gui/$(id -u)/local.nba-fantasy-eagles.learning"
```

The agent runs at load and at minute 15 of each hour while the macOS user session is available. The generated job uses the selected Python executable and the repository as its working directory. Credentials, database, model, alerts and digest stay on the Mac. The last run is recorded in `data/learning-status.json`, with stdout and stderr in `data/learning.log`. To stop scheduling, run `launchctl bootout "gui/$(id -u)/local.nba-fantasy-eagles.learning"` and remove its plist from LaunchAgents. [Apple launchd job guide](https://developer.apple.com/library/archive/documentation/MacOSX/Conceptual/BPSystemStartup/Chapters/CreatingLaunchdJobs.html)

## What is measured

| Record | Grain and outcome |
| --- | --- |
| `learning_runs` | One issued forecast timestamp, league snapshot, model version, complete advisory report and alert state. |
| `learning_predictions` | Player and horizon at issuance, with point estimate, 80% interval and compressed full CSV row. Decode `payload_zlib` with `json.loads(zlib.decompress(payload))`. The reconciler adds the observed points and evaluation timestamp. |
| `learning_games` | Frozen NBA game IDs, original NBA dates, daily point estimates and appearance probabilities. |
| `learning_recommendation_outcomes` | Issued swaps, their two player totals and the difference for each horizon once both settle. |
| `learning_alerts` | Timestamped state transitions for owned players and current candidates, with 48-hour suppression of repeated identical events. |

A recommendation's observed gain is the suggested add's actual fantasy points minus the suggested drop's points over their original NBA opportunities, using the scoring rules at issuance. It measures the opportunity from the box scores. The ledger records advisory decisions. Actual ESPN lineup gains also depend on whether the swap was made, when it cleared, and where each player could start. Gain windows overlap, so the dashboard reports the mean and positive share per suggestion, plus error against projected gain. The displayed aggregate takes the first issue per NBA date to control for repeated intraday advice.

Results settle after the local forecast window closes. A validated DNP or absence scores zero. An announced game subsequently canceled or moved past the horizon scores zero and is excluded from appearance calibration. New game IDs added after issuance are outside the frozen schedule. Missing boxes and ambiguous missing player identities keep an affected result unresolved. Recent settled rows are checked for corrections for four days after the horizon ends. Monitoring starts with the first recorded run. Previous overwritten reports cannot reconstruct advice or pregame observations.

Live calibration uses the first issue per NBA date for the active model version and includes MAE, signed bias (forecast minus actual), observed 80% interval coverage and a Brier score for game appearance. The dashboard reports mature unresolved rows alongside those metrics. Drift compares the latest four daily origins with up to ten earlier origins of the same model, separated by the forecast horizon. A flag requires at least four dates and 200 settled forecasts per cohort. It fires when absolute error per scheduled game rises by both 20% and one point, or when interval coverage falls below 70% and more than ten percentage points below the reference. Forecast horizons within each cohort overlap, so these thresholds are operational signals.

## When the model changes

The job reuses the fitted ridge, boosting or rolling baseline selected for each horizon, including its calibrated interval widths. New injury, availability, role and schedule data can change forecasts on any run. The job initializes a new bundle when the local artifact is absent or incompatible with the scoring weights, cache format or installed scikit-learn version. Keep `model.joblib` local and generate it from this checkout.

Live drift or an explicit assessment request can trigger a challenger once 21 NBA days have elapsed since the previous assessment and at least three new weekly origins have mature outcomes for both horizons. The challenger fits the existing selection pipeline on earlier labeled data, leaves an embargo at the validation, calibration and test boundaries, and compares with the incumbent on the same chronological holdout. Promotion requires at least 200 holdout rows, at least 3 origins, at least 3% lower baseline MAE and at most five percentage points of interval-coverage loss **for both horizons**. Training labels never cross the test boundary. The assessment and metrics are recorded with the issued forecast. Extending the holdout data and observing live drift are separate prerequisites for the automatic assessment.

## When an alert appears

- Injury alerts follow changes between severity bands and affirmative active or observed-return signals. An absent report alone does not clear an injury.
- Emerging-player and rotation alerts follow forecast signal changes for rostered players or current advice candidates. Temporary vacancies and sustainable opportunities retain their model labels.
- A recommendation alert fires when the top swap appears, disappears, changes players or type, or when either horizon's gain moves by at least 10 points and 25% from the last alert.
- An unchanged state produces no new alert. Identical transitions are suppressed for 48 hours.

## Verify

```sh
.venv/bin/python -m unittest discover -s tests -v
sqlite3 data/fantasy.sqlite 'PRAGMA integrity_check; PRAGMA foreign_key_check;'
sqlite3 data/fantasy.sqlite 'SELECT count(*) FROM learning_runs; SELECT kind, count(*) FROM learning_alerts GROUP BY kind;'
```

The tests cover idempotent archives, injury and recommendation deduplication, delayed and corrected scores, original scoring rules, schedule changes, interval coverage, Brier scoring, observed gains, drift qualification and the challenger promotion gate.

On December 5, 2026, the live ESPN refresh published forecasts, season valuations, recommendations, a streaming plan and matchup probabilities. The boxed-game replay reported 7-day MAE of 15.11 points with 83.1% coverage and 14-day MAE of 26.87 points with 80.2% coverage. These are historical replay results. Live calibration and observed swap gains will populate as the newly recorded horizons settle.
