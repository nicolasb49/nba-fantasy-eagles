# Version 2.0 audit

The December 5, 2026 audit used the configured ESPN points league and its local NBA archive. Verification included a live full refresh, controlled optimization tests, a local-only refresh, all 12 dashboard views, and an Ollama chat from the new navigation.

## Verified behavior

| Area | Verification |
| --- | --- |
| Refresh and report identity | Forecasts, Add / Drop, Streaming, Matchup, and Trades with Season strategy published with the same issuance timestamp and league snapshot. The scheduled job now refreshes the same views as the manual full refresh. Streaming and Matchup share one league observation, candidate pool, lineup problem, hold baseline, and expected-points plan. |
| Data integrity | SQLite integrity check passed and foreign-key check returned zero violations. All 1,558 listed final games had a fetched box. The archive contained 40,802 identified player-game rows, including 6,921 DNPs. All identified appearances had the ten scoring inputs. ESPN omitted identities for 33 box entries, which the collector retains separately. |
| Forecast timing | Forecast features use games before the origin. Selection and calibration labels end by the next boundary. Live predictions cover unstarted games. Challenger comparisons use the same unused, mature weekly origin dates for both horizons. The learning archive freezes the original games, scoring rules and recommendation timestamp. |
| Acquisition rules | Snapshot advice protects IR, locked and undroppable players and checks the incoming player's primary-position cap. Streaming also checks the live acquisition budget, pending moves, first-tip deadlines, positional fit and the latest roster. A healthy player in IR blocks new acquisitions in both paths. Tests cover cap boundaries, waiver times, protected players, exact small-slate optima, and the win objective. |
| Trades and playoffs | The refresh produced 481 player valuations and 11 suggestions from 285 evaluated packages. The two-sided analyzer was exercised from the dashboard. The report verified the league's configured March 8–21 and March 22–April 4, 2027 playoff windows. It uses those dates for schedule grades and eligible-start projections. Analyst cards use the report's 14- and 56-day trade windows. |
| Recoverability | Unreadable reports are isolated in the dashboard. Older reports are marked with their original data provenance. The staged refresh publishes matching outputs when an optional report fails and records a partial status. The automated test injects a mismatched report. The initial empty-data path remains usable. |
| Credentials and local execution | The checked-in server configuration binds to loopback and disables telemetry. The local ESPN credential file, database and fitted-model file had owner-only permissions. The ESPN transport scopes cookies to its fantasy read endpoint and rejects redirects. Ollama ran in local-only mode. The hosted chat adapter requires destination-specific consent and its network protocol was tested with a test transport. |
| Dashboard load | An initial Streamlit AppTest run delivered 1 dataframe and 0 charts for the Daily summary, compared with 35 dataframes and 6 charts when the earlier dashboard eagerly rendered every tab. Sample cold/warm runs on this Mac took about 1.21/0.12 seconds, compared with 1.77/0.20 seconds before the change. These timings are local smoke measurements. |

Primary-position limits use the ESPN basketball primary position. The planners count active players separately from IR slots, consistent with the observed league roster with five center-primary players including two on IR. ESPN's live eligibility remains authoritative if a player's status or a pending move changes. [ESPN basketball position eligibility](https://support.espn.com/hc/en-us/articles/360054126352-Position-Eligibility) · [ESPN IR and waivers](https://support.espn.com/hc/en-us/articles/360035123032-How-does-the-Injured-Reserve-Injury-List-impact-Waivers)

## Value against simpler alternatives

| Check | Implemented method | Simpler comparison | Interpretation |
| --- | ---: | ---: | --- |
| 7-day forecast MAE with estimated schedule pace | Ridge 16.81 pts | Last 15 17.34 pts, last 5 17.50 pts | About 3% lower MAE than the better rolling baseline, across 2,872 player-windows from six held-out origins. |
| 14-day forecast MAE with estimated schedule pace | Boosting 29.16 pts | Last 15 30.67 pts, last 5 31.97 pts | About 5% lower MAE than the better rolling baseline, across 2,894 player-windows from six held-out origins. |
| Rotation adjustment with realized fixtures | 15.11 / 26.87 pts MAE at 7 / 14 days | 15.32 / 26.99 before adjustment | Small point-error improvements. The nominal 80% intervals covered 83.1% and 80.2% of adjusted outcomes. |
| Reported injury appearances | Brier 0.106 | Recent participation Brier 0.060 | Eight eligible player-games, all absences. This sample provides limited evidence for the proposed availability probabilities. |
| 56-day and rest-of-season scoring | 104.47 / 163.24 pts MAE | Last 5 122.52 / 193.57 pts | Lower conditional error over 3,614 player-windows from eight historical origins. The replay uses eventual NBA game counts. |
| One live streaming window | 195.03 projected eligible points | 178.72 for hold | +16.32 points using one remaining acquisition, based on unrounded totals. Both acting immediately and waiting had the same projected total in this window. |
| One live matchup scenario | 25.0% simulated win chance for expected-points and win-search plans | 14.1% for hold | One example of projected decision value. The win objective can choose a different plan in a controlled test; it gave the same odds here. |
| Separate four-day scoreboard replay | Residual rule Brier 0.114 | Leader Brier 0.067, 50/50 Brier 0.250 | The leader performed best on these 15 completed matchups. This check is separate from the lineup-based simulator. |

The extended-feature and recency-weighted shadow models added recurring training work and produced inconsistent gains across validation and holdout. Version 2.0 keeps the four point-model candidates, the descriptive player signals and the live drift gate. [Forecast details and earlier experiments](FORECASTS.md)

## Limits on conclusions

- Historical feature sets use the corrected box scores available today. The primary point-model test approximates historical schedules from prior game pace. The rotation and season replays condition on realized fixture counts. Earlier schedule editions, availability and transaction states are incomplete.
- Six forecast test origins overlap, as do player windows within the same dates. The measured errors and interval coverage describe this archive and require prospective monitoring.
- At the audit checkpoint the ledger had 4,044 recorded player forecasts across six issues and zero mature outcomes. Live calibration, drift and observed add/drop gain need additional completed horizons. Observed gains compare the recommended players' box-score points, while actual lineup gains depend on execution, locks and eligible starts.
- Matchup outcomes depend on assumed opponent lineups, game variance, correlation and late injury availability. A controlled solver test establishes the win objective's behavior. Evidence for sustained improvement in real matchup decisions is still pending.
- Trade valuations and playoff fit are projections. Package acceptance, actual waiver processing, future NBA role changes and fantasy playoff qualification are uncertain. The static position and eligibility model cannot adjudicate all ESPN trade and lineup transitions.
- Ollama end-to-end testing covered a finite set of questions. Source-backed evidence protects displayed numbers. The selected model can still misunderstand a question or retrieve an irrelevant result. Hosted provider quality depends on the configured model.

## Reproduce the checks

```sh
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m learning
sqlite3 data/fantasy.sqlite 'PRAGMA integrity_check; PRAGMA foreign_key_check;'
sqlite3 data/fantasy.sqlite   'SELECT season, count(*) AS missing FROM games WHERE listed AND final AND box_fetched_at IS NULL GROUP BY season;'
```

Compare `forecast_at` and `league_snapshot_id` across the forecasts and reports. The SQLite missing-box query returns no rows when all final boxes were fetched.

| Evidence | Local source |
| --- | --- |
| Baselines, coverage and rotation replay | `data/forecasts/evaluation.json` |
| Live legal lineup comparison | `data/streaming.json` and `data/matchup.json`, with scoreboard checks in `evaluation.scoreboard_benchmark` |
| Trade and season replay | `data/trades.json`, under `evaluation` |
| Operational status and later observed results | `data/learning-status.json`, `data/learning.log` and the SQLite `learning_*` relations |

[Dashboard setup](APP.md) · [Continuous learning](LEARNING.md) · [Fantasy Analyst](ANALYST.md)
