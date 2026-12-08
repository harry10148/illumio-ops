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
-- Per address and protocol, the most days any of its ports has in port_days (its busiest port): kept as days are
-- noted, so judging never counts a gateway's thousands of ports again; recounted when retention drops days.
CREATE TABLE port_tops (
    dst_ip TEXT NOT NULL,
    proto  INTEGER NOT NULL,
    top    INTEGER NOT NULL,
    PRIMARY KEY (dst_ip, proto)
) WITHOUT ROWID;
-- Days whose records were stored without being judged (all of them at this upgrade; an archived day read back):
-- step 1 counts their ports, step 2, once no day is left at step 1, judges their records a few address pairs at a
-- time (after: the last pair judged, as JSON; '' none yet), so that no transaction holds the store for long.
CREATE TABLE echo_backlog (
    day   TEXT PRIMARY KEY,
    step  INTEGER NOT NULL CHECK (step IN (1, 2)),
    after TEXT NOT NULL DEFAULT ''
) WITHOUT ROWID;
-- An echo's line in the new-connection log is looked up by its connection (it had only recorded_at).
CREATE INDEX ix_new_connection_log_conn ON new_connection_log (src_key, dst_key, port, proto);
INSERT INTO echo_backlog (day, step) SELECT DISTINCT substr(last_detected, 1, 10), 1 FROM flows;
