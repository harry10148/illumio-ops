-- Who did what to this product, from where, and how it ended (6.28.0): sign-ins, settings changed (before and after,
-- never a secret), writes to the PCE, deletions. Rows are added and, past their age, deleted by the daily retention;
-- nothing else changes one and no page or API deletes one. Owner: illumio_ops.store.operator_log.
CREATE TABLE operator_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    at           TEXT NOT NULL,
    actor        TEXT NOT NULL,
    channel      TEXT NOT NULL CHECK (channel IN ('web', 'shell', 'service')),
    source_ip    TEXT,
    action       TEXT NOT NULL,
    target       TEXT,
    outcome      TEXT NOT NULL CHECK (outcome IN ('done', 'refused', 'failed')),
    reason       TEXT,
    changes_json TEXT NOT NULL
);
CREATE INDEX ix_operator_log_at ON operator_log (at);
