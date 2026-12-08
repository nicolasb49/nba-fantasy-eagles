PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;
CREATE TABLE IF NOT EXISTS matchup_planning_limits (
    league_id INTEGER NOT NULL, season INTEGER NOT NULL, team_id INTEGER NOT NULL,
    matchup INTEGER NOT NULL CHECK(matchup > 0), total INTEGER NOT NULL CHECK(total IN (2, 3, 4)),
    PRIMARY KEY (league_id, season, team_id, matchup)
);
CREATE TABLE IF NOT EXISTS schedule_sync (
    season INTEGER PRIMARY KEY, fetched_at TEXT NOT NULL, games INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS games (
    game_id INTEGER PRIMARY KEY, season INTEGER NOT NULL, tipoff TEXT NOT NULL,
    home_id INTEGER NOT NULL, home TEXT NOT NULL, away_id INTEGER NOT NULL, away TEXT NOT NULL,
    status TEXT NOT NULL, final INTEGER NOT NULL, listed INTEGER NOT NULL,
    observed_at TEXT NOT NULL, box_fetched_at TEXT, CHECK (home_id <> away_id)
);
CREATE INDEX IF NOT EXISTS games_by_date ON games(season, tipoff);
CREATE TABLE IF NOT EXISTS player_games (
    game_id INTEGER NOT NULL REFERENCES games, player_id INTEGER NOT NULL,
    player TEXT NOT NULL, team_id INTEGER NOT NULL, starter INTEGER, dnp INTEGER NOT NULL,
    minutes REAL, pts INTEGER, reb INTEGER, ast INTEGER, stl INTEGER, blk INTEGER,
    turnovers INTEGER, fgm INTEGER, fga INTEGER, three_pm INTEGER, three_pa INTEGER,
    ftm INTEGER, fta INTEGER, oreb INTEGER, dreb INTEGER, fouls INTEGER, plus_minus INTEGER,
    PRIMARY KEY (game_id, player_id)
);
-- Unidentified source entries remain auditable outside the training relation.
CREATE TABLE IF NOT EXISTS unresolved_box_entries (
    game_id INTEGER NOT NULL REFERENCES games, team_id INTEGER NOT NULL,
    entry_index INTEGER NOT NULL, entry_json TEXT NOT NULL,
    PRIMARY KEY (game_id, team_id, entry_index)
);
CREATE INDEX IF NOT EXISTS games_by_player ON player_games(player_id, game_id);
CREATE TABLE IF NOT EXISTS injury_snapshots (
    id INTEGER PRIMARY KEY, observed_at TEXT NOT NULL, source_at TEXT NOT NULL,
    season INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS injuries (
    snapshot_id INTEGER NOT NULL REFERENCES injury_snapshots, report_id TEXT NOT NULL,
    player_id INTEGER, player TEXT NOT NULL, team_id INTEGER NOT NULL, status TEXT NOT NULL,
    reported_at TEXT NOT NULL, detail TEXT, PRIMARY KEY (snapshot_id, report_id)
);
CREATE TABLE IF NOT EXISTS league_snapshots (
    id INTEGER PRIMARY KEY, observed_at TEXT NOT NULL, league_id INTEGER NOT NULL,
    season INTEGER NOT NULL, team_id INTEGER NOT NULL, period INTEGER NOT NULL,
    settings_json TEXT NOT NULL, scoring_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS fantasy_players (
    snapshot_id INTEGER NOT NULL REFERENCES league_snapshots, player_id INTEGER NOT NULL,
    player TEXT NOT NULL, status TEXT NOT NULL, slot INTEGER, positions_json TEXT,
    injury_status TEXT, PRIMARY KEY (snapshot_id, player_id)
);
CREATE TABLE IF NOT EXISTS fantasy_teams (
    snapshot_id INTEGER NOT NULL REFERENCES league_snapshots, team_id INTEGER NOT NULL,
    team_name TEXT NOT NULL, abbreviation TEXT, PRIMARY KEY (snapshot_id, team_id)
);
CREATE TABLE IF NOT EXISTS fantasy_roster_entries (
    snapshot_id INTEGER NOT NULL, team_id INTEGER NOT NULL, player_id INTEGER NOT NULL,
    player TEXT NOT NULL, slot INTEGER NOT NULL, positions_json TEXT, injury_status TEXT,
    PRIMARY KEY (snapshot_id, player_id),
    FOREIGN KEY (snapshot_id, team_id) REFERENCES fantasy_teams(snapshot_id, team_id)
);
CREATE INDEX IF NOT EXISTS fantasy_rosters_by_team
    ON fantasy_roster_entries(snapshot_id, team_id);
CREATE TABLE IF NOT EXISTS fantasy_stream_players (
    snapshot_id INTEGER NOT NULL, player_id INTEGER NOT NULL, default_position INTEGER,
    nba_team_id INTEGER, droppable INTEGER, roster_locked INTEGER, lineup_locked INTEGER,
    waiver_at_ms INTEGER, PRIMARY KEY (snapshot_id, player_id),
    FOREIGN KEY (snapshot_id, player_id) REFERENCES fantasy_players(snapshot_id, player_id)
);
CREATE VIEW IF NOT EXISTS player_trends AS
SELECT p.*, g.season, g.tipoff, p.team_id = g.home_id AS at_home,
       CASE WHEN p.team_id = g.home_id THEN g.away_id ELSE g.home_id END AS opponent_id,
       COUNT(*) OVER prior AS prior_games,
       AVG(pts) OVER prior AS prior5_pts, AVG(reb) OVER prior AS prior5_reb,
       AVG(ast) OVER prior AS prior5_ast, AVG(minutes) OVER prior AS prior5_minutes
FROM player_games p JOIN games g USING (game_id)
WHERE g.listed AND g.final AND g.box_fetched_at IS NOT NULL AND NOT p.dnp
WINDOW prior AS (PARTITION BY p.player_id, g.season ORDER BY g.tipoff, g.game_id
                 ROWS BETWEEN 5 PRECEDING AND 1 PRECEDING);

CREATE TABLE IF NOT EXISTS injury_report_metadata (
    snapshot_id INTEGER NOT NULL, report_id TEXT NOT NULL, source_url TEXT NOT NULL,
    headline TEXT, injury_type TEXT, body_side TEXT, expected_return TEXT,
    PRIMARY KEY (snapshot_id, report_id),
    FOREIGN KEY (snapshot_id, report_id) REFERENCES injuries(snapshot_id, report_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS rotation_games (
    game_id INTEGER PRIMARY KEY REFERENCES games, box_fetched_at TEXT NOT NULL,
    fetched_at TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('validated','rejected','unavailable')),
    source_url TEXT NOT NULL, validation_error TEXT
);
CREATE TABLE IF NOT EXISTS rotation_stints (
    game_id INTEGER NOT NULL REFERENCES rotation_games ON DELETE CASCADE, stint INTEGER NOT NULL,
    period INTEGER NOT NULL, start_seconds REAL NOT NULL, end_seconds REAL NOT NULL,
    home_margin INTEGER NOT NULL, garbage INTEGER NOT NULL, closing INTEGER NOT NULL,
    home_lineup TEXT NOT NULL, away_lineup TEXT NOT NULL, home_points INTEGER NOT NULL, away_points INTEGER NOT NULL,
    PRIMARY KEY (game_id, stint)
);
CREATE TABLE IF NOT EXISTS rotation_substitutions (
    game_id INTEGER NOT NULL REFERENCES rotation_games ON DELETE CASCADE, event INTEGER NOT NULL,
    team_id INTEGER NOT NULL, period INTEGER NOT NULL, elapsed_seconds REAL NOT NULL,
    entered INTEGER NOT NULL, exited INTEGER NOT NULL, PRIMARY KEY (game_id, event)
);
