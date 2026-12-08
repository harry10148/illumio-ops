-- 6.18.0: who reported each record (domain/flows.py): the PCE's client_type as it came (NULL: not said, as for every
-- record stored before this), and whether flow ingest reported it, from client_type or, without one, from the look of
-- an ingested record (a snapshot without a decision or a process of its own end). Only an ingested record can be an
-- echo, and one of a connection a VEN reported is that connection's copy (domain/echo.py).
ALTER TABLE flows ADD COLUMN client_type TEXT;
ALTER TABLE flows ADD COLUMN ingest INTEGER NOT NULL DEFAULT 0 CHECK (ingest IN (0, 1));
UPDATE flows SET ingest = 1 WHERE state = 'snapshot' AND policy_decision = 'unknown'
    AND (CASE WHEN direction = 'outbound' THEN initiator_process ELSE service_process END) IS NULL;
-- Every day's records are paired and judged again by these rules (store/flowdb/flows.py: judge_echo_backlog).
INSERT INTO echo_backlog (day, step) SELECT DISTINCT substr(last_detected, 1, 10), 1 FROM flows WHERE true
    ON CONFLICT(day) DO UPDATE SET step = 1, after = '';
-- When the counting rules changed for a store that held traffic already, and when the backlog had judged its every
-- day by them: numbers recorded before that (detections, daily snapshots, reports' key numbers) were counted the
-- old way, and a report compares nothing with them (services/reports/method.py). from_day: the first day the store
-- still had records of; the rollups and new-connection log of the days before it cannot be judged again.
CREATE TABLE counting_change (
    version    TEXT PRIMARY KEY,
    changed_at TEXT NOT NULL,
    settled_at TEXT,
    from_day   TEXT
) WITHOUT ROWID;
-- (no HAVING without GROUP BY: SQLite before 3.39 refuses it)
INSERT INTO counting_change (version, changed_at, from_day)
    SELECT '6.18.0', strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now'), first_day
    FROM (SELECT MIN(substr(last_detected, 1, 10)) AS first_day FROM flows) WHERE first_day IS NOT NULL;
