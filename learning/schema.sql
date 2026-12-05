CREATE TABLE IF NOT EXISTS learning_runs (
    id INTEGER PRIMARY KEY,
    forecast_at TEXT NOT NULL UNIQUE,
    local_day TEXT NOT NULL,
    league_snapshot_id INTEGER NOT NULL REFERENCES league_snapshots,
    model_version TEXT NOT NULL,
    assessment_json TEXT NOT NULL,
    recommendations_json TEXT NOT NULL,
    signals_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS learning_runs_by_day ON learning_runs(local_day, id);
CREATE INDEX IF NOT EXISTS learning_runs_by_model_day ON learning_runs(model_version, local_day, id);
CREATE TABLE IF NOT EXISTS learning_predictions (
    run_id INTEGER NOT NULL REFERENCES learning_runs,
    player_id INTEGER NOT NULL,
    horizon INTEGER NOT NULL CHECK(horizon IN (7, 14)),
    team_id INTEGER NOT NULL,
    games INTEGER NOT NULL,
    points REAL NOT NULL,
    lower80 REAL NOT NULL,
    upper80 REAL NOT NULL,
    payload_zlib BLOB NOT NULL,
    actual REAL,
    evaluated_at TEXT,
    brier_sum REAL,
    brier_games INTEGER,
    PRIMARY KEY (run_id, player_id, horizon)
);
CREATE TABLE IF NOT EXISTS learning_games (
    run_id INTEGER NOT NULL REFERENCES learning_runs,
    player_id INTEGER NOT NULL,
    game_id INTEGER NOT NULL,
    scheduled_day TEXT NOT NULL,
    points REAL NOT NULL,
    probability REAL NOT NULL,
    PRIMARY KEY (run_id, player_id, game_id)
);
CREATE TABLE IF NOT EXISTS learning_alerts (
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES learning_runs,
    observed_at TEXT NOT NULL,
    kind TEXT NOT NULL,
    subject TEXT NOT NULL,
    signal TEXT NOT NULL,
    message TEXT NOT NULL,
    UNIQUE (run_id, kind, subject)
);
CREATE INDEX IF NOT EXISTS learning_alerts_by_subject
    ON learning_alerts(kind, subject, observed_at);
CREATE VIEW IF NOT EXISTS learning_recommendation_outcomes AS
SELECT r.id AS run_id, r.forecast_at, r.local_day, move.value AS move, a.horizon,
       a.actual AS added, d.actual AS dropped, a.actual - d.actual AS observed_gain,
       max(a.evaluated_at, d.evaluated_at) AS evaluated_at
FROM learning_runs r
JOIN json_each(r.recommendations_json, '$.summary.recommendations') move
JOIN learning_predictions a ON a.run_id=r.id AND a.player_id=json_extract(move.value, '$.player_id')
JOIN learning_predictions d ON d.run_id=r.id AND d.horizon=a.horizon
                           AND d.player_id=json_extract(move.value, '$.drop_player_id');
