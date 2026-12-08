# NBA Fantasy Eagles

Set up the dashboard for your ESPN fantasy basketball team. Run commands from the repository root.

## Requirements

- Python 3.11 or newer
- macOS or Linux

## Configure your team

Create your local configuration from the example:

```sh
cp .env.example .env
```

Edit `.env` and set:

| Setting | Value |
| --- | --- |
| `FANTASY_LEAGUE_ID` | The numeric `leagueId` in your ESPN Fantasy league URL |
| `FANTASY_TEAM_ID` | The numeric `teamId` in the URL when viewing your team |
| `FANTASY_SEASON` | NBA season ending year, such as `2027` for 2026/27 |

The example starts with the repository owner's league and team so the existing setup continues to work; replace those IDs with yours. These settings are shared by the dashboard and all refresh and analysis commands. You do not need to edit Python files. Command-line options such as `--league-id`, `--team-id`, and `--season` can override the `.env` values for an individual run.

For a private ESPN league, also set `ESPN_S2` and `SWID` in `.env` to the cookie values from your signed-in ESPN browser session. Leave them blank for a public league. Keep `.env` private; it is excluded from Git.

## Install and start

Create a virtual environment, install the dashboard dependencies, and start the app:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-app.txt
python app.py
```

Open [http://127.0.0.1:8501](http://127.0.0.1:8501) and choose **Refresh all analysis** to collect your league and build the dashboard. The initial refresh can take a while. Later, use the same button to update your roster and reports.
