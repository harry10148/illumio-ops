-- A detection is seen by the rules, the pages and the SIEM once its records are told apart from a reply's
-- (services/analysis/settle.py). Flow ingest reports both halves of a connection, and the one that is the reply is
-- told only when the other half is stored: lab .106, 2026-12-14..21, 28 medium "new service port" detections were a
-- reply half, every one flagged an echo within 10 minutes of being made — after its alert was recorded.
-- available_at: when it was let through (NULL: waiting). settled: 1 once judged for good. withdrawn_at: when its
-- records turned out to be echoes; it is kept, and read nowhere. alerts_told: 1 once the alerts raised for
-- it, which are in the other database, are marked too. Those made before this count as let through, and
-- are judged once more.
ALTER TABLE detections ADD COLUMN available_at TEXT;
ALTER TABLE detections ADD COLUMN settled INTEGER NOT NULL DEFAULT 0;
ALTER TABLE detections ADD COLUMN withdrawn_at TEXT;
ALTER TABLE detections ADD COLUMN alerts_told INTEGER NOT NULL DEFAULT 0;
UPDATE detections SET available_at = created_at;
CREATE INDEX ix_detections_unsettled ON detections (id) WHERE settled = 0;
CREATE INDEX ix_detections_untold ON detections (id) WHERE withdrawn_at IS NOT NULL AND alerts_told = 0;
