CREATE TABLE IF NOT EXISTS review_events (
    id INTEGER PRIMARY KEY, study TEXT NOT NULL, field TEXT NOT NULL, report_hash TEXT NOT NULL,
    action TEXT NOT NULL, status TEXT, reviewer TEXT NOT NULL, role TEXT NOT NULL,
    note TEXT NOT NULL, created_at TEXT NOT NULL, previous_id INTEGER, active_id INTEGER
);
CREATE INDEX IF NOT EXISTS review_field ON review_events(study,field,report_hash,id);
