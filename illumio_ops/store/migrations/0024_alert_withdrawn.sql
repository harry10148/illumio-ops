-- An alert whose detection was withdrawn (flow database 0024: its connections were the reply halves of others). Kept
-- and marked, counted nowhere. NULL: stands. Owner: illumio_ops.store.alerts.
ALTER TABLE alerts ADD COLUMN withdrawn_at TEXT;
