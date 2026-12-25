-- Maintenance windows (6.32.0; owner: illumio_ops.store.pauses): while one runs, alerts are recorded and not sent. settled_at:
-- when its end was dealt with (what still goes on sent, the rest put into one message); NULL until then. A window that
-- was ended early has ended_by, and its ends_at is when that was. AUTOINCREMENT: the id of one that was canceled is never
-- given again, or a page still showing it would change the next one.
CREATE TABLE notification_pauses (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    starts_at     TEXT NOT NULL,
    ends_at       TEXT NOT NULL,
    note          TEXT NOT NULL,
    keep_critical INTEGER NOT NULL,       -- 1: critical alerts are sent all the same
    created_by    TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    ended_by      TEXT,
    settled_at    TEXT,
    version       INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX ix_pauses_ends ON notification_pauses (ends_at);
-- A delivery held back by a window names it, also after the window released it; about 'pause' is the message that says
-- what was held (on the last alert it holds). SQLite does not change a CHECK: the table is made again.
CREATE TABLE alert_deliveries_new (
    id              INTEGER PRIMARY KEY,
    alert_id        INTEGER NOT NULL REFERENCES alerts(id) ON DELETE CASCADE,
    channel         TEXT NOT NULL,         -- a ChannelKind, or "-" for an alert that is not sent
    status          TEXT NOT NULL,
    attempts        INTEGER NOT NULL,
    next_attempt_at TEXT,
    sent_at         TEXT,
    last_error      TEXT,
    about           TEXT NOT NULL DEFAULT 'alert' CHECK (about IN ('alert', 'recovery', 'pause')),
    pause_id        INTEGER REFERENCES notification_pauses(id) ON DELETE SET NULL
);
INSERT INTO alert_deliveries_new (id, alert_id, channel, status, attempts, next_attempt_at, sent_at, last_error, about)
    SELECT id, alert_id, channel, status, attempts, next_attempt_at, sent_at, last_error, about FROM alert_deliveries;
DROP TABLE alert_deliveries;
ALTER TABLE alert_deliveries_new RENAME TO alert_deliveries;
CREATE INDEX ix_deliveries_due ON alert_deliveries (status, next_attempt_at);
CREATE INDEX ix_deliveries_alert ON alert_deliveries (alert_id);
CREATE INDEX ix_deliveries_pause ON alert_deliveries (pause_id) WHERE pause_id IS NOT NULL;
