-- 6.18.0: mirrored snapshot records (domain/echo.py). An echo stays in flows, flagged, and is no connection's
-- primary row, so nothing that counts connections counts it.
ALTER TABLE flows ADD COLUMN echo INTEGER NOT NULL DEFAULT 0 CHECK (echo IN (0, 1));
-- The days each address was a destination on each port (by a record's last_detected): how an echo is told from the
-- record it mirrors. Kept as long as the raw flows.
CREATE TABLE port_days (
    dst_ip TEXT NOT NULL,
    port   INTEGER NOT NULL,
    proto  INTEGER NOT NULL,
    day    TEXT NOT NULL,
    PRIMARY KEY (dst_ip, port, proto, day)
) WITHOUT ROWID;
CREATE INDEX ix_port_days_day ON port_days (day);
-- Days whose records were stored without being judged (all of them at this upgrade; an archived day read back):
-- step 1 counts their ports, step 2, once no day is left at step 1, judges their records.
CREATE TABLE echo_backlog (
    day  TEXT PRIMARY KEY,
    step INTEGER NOT NULL CHECK (step IN (1, 2))
) WITHOUT ROWID;
INSERT INTO echo_backlog (day, step) SELECT DISTINCT substr(last_detected, 1, 10), 1 FROM flows;
