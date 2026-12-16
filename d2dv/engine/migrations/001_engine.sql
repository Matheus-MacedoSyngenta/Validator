CREATE TABLE IF NOT EXISTS batches (
    id TEXT PRIMARY KEY, state TEXT NOT NULL DEFAULT 'approved',
    workers INTEGER NOT NULL DEFAULT 1, cost_nusd INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS studies (
    code TEXT PRIMARY KEY, state TEXT NOT NULL DEFAULT 'queued', stage TEXT,
    error_type TEXT, error_message TEXT
);
CREATE TABLE IF NOT EXISTS stage_runs (
    id INTEGER PRIMARY KEY, code TEXT NOT NULL, stage TEXT NOT NULL,
    input_hash TEXT NOT NULL, artifact_hash TEXT, state TEXT NOT NULL,
    started REAL NOT NULL, ended REAL, duration REAL,
    prompt_tokens INTEGER NOT NULL DEFAULT 0, completion_tokens INTEGER NOT NULL DEFAULT 0,
    cost_nusd INTEGER NOT NULL DEFAULT 0, unpriced_calls INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS stage_history ON stage_runs(code,stage,id);
