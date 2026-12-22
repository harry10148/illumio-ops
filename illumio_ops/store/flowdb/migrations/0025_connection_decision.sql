-- 6.22.0. A connection's decision is the stricter of the two its VENs reported. Both ends report one: the source's
-- says whether its own policy lets the connection out, the destination's whether it is let in; it passes for good only
-- when both allow it. The primary row had the source's alone: on lab .106, 2026-12-15..21, 3.4 of 3.6 million
-- "allowed" connections were potentially blocked at the destination (the PCE's own draft recompute says so of them).
-- own_decision / own_boundary: what the record itself says; policy_decision and boundary_decision of a connection's
-- primary row are the connection's. NULL own_decision: the row was never combined, policy_decision is its own.
ALTER TABLE flows ADD COLUMN own_decision TEXT;
ALTER TABLE flows ADD COLUMN own_boundary TEXT;
CREATE TEMP TABLE stricter AS
    SELECT p.id AS id, q.policy_decision AS decision, q.boundary_decision AS boundary
    FROM flows q JOIN flows p ON p.conn_key = q.conn_key AND +p.is_primary = 1 AND p.ingest = 0
    WHERE q.is_primary = 0 AND q.ingest = 0 AND q.echo = 0
      AND (CASE q.policy_decision WHEN 'blocked' THEN 3 WHEN 'potentially_blocked' THEN 2 WHEN 'allowed' THEN 1 ELSE 0 END)
        > (CASE p.policy_decision WHEN 'blocked' THEN 3 WHEN 'potentially_blocked' THEN 2 WHEN 'allowed' THEN 1 ELSE 0 END);
CREATE INDEX temp.ix_stricter ON stricter (id);
UPDATE flows SET own_decision = policy_decision, own_boundary = boundary_decision,
    policy_decision = (SELECT decision FROM stricter s WHERE s.id = flows.id),
    boundary_decision = (SELECT boundary FROM stricter s WHERE s.id = flows.id)
    WHERE id IN (SELECT id FROM stricter);
-- The baseline keeps the decision of each connection's newest observation (the new connections report, the exposure
-- graph): put right where that observation is one of these. A newer one, or one no longer held, is left alone.
UPDATE connection_baseline SET last_decision = newest.policy_decision
    FROM (SELECT p.src_key, p.dst_key, COALESCE(p.port, -1) AS port, p.proto, p.policy_decision, p.last_detected,
                 ROW_NUMBER() OVER (PARTITION BY p.src_key, p.dst_key, COALESCE(p.port, -1), p.proto
                                    ORDER BY p.last_detected DESC, p.id DESC) AS rn
          FROM stricter s JOIN flows p ON p.id = s.id) AS newest
    WHERE newest.rn = 1 AND newest.src_key = connection_baseline.src_key AND newest.dst_key = connection_baseline.dst_key
      AND newest.port = connection_baseline.port AND newest.proto = connection_baseline.proto
      AND newest.last_detected >= connection_baseline.last_seen;
-- A VEN reports a connection that stays open every few minutes, each time with the bytes since it opened; the PCE adds
-- those up. The sum is no amount of traffic (lab .106: 14.7 TB in a week for a connection that moved some 2 GB), so a
-- snapshot carries none (domain/flows.py: normalize_flow). When the connection ends, its last record has its bytes.
CREATE TEMP TABLE opened AS SELECT DISTINCT conn_key FROM flows WHERE state = 'snapshot';
CREATE UNIQUE INDEX temp.ix_opened ON opened (conn_key);
UPDATE flow_increments SET bytes = NULL WHERE bytes IS NOT NULL
    AND record_key IN (SELECT f.record_key FROM opened o JOIN flows f ON f.conn_key = o.conn_key);
UPDATE flows SET bytes_in = NULL, bytes_out = NULL, own_bytes_in = NULL, own_bytes_out = NULL
    WHERE state = 'snapshot' AND (bytes_in IS NOT NULL OR own_bytes_in IS NOT NULL OR bytes_out IS NOT NULL
                                  OR own_bytes_out IS NOT NULL);
-- One end's record may have closed while the other's is still a snapshot: the primary row's bytes are the largest own
-- count left among the VENs' records (_merge_connection), not the sum it took from the snapshot, or none.
UPDATE flows SET
    bytes_in = (SELECT MAX(o.own_bytes_in) FROM flows o WHERE o.conn_key = flows.conn_key AND (o.ingest = 0
                OR NOT EXISTS (SELECT 1 FROM flows v WHERE v.conn_key = flows.conn_key AND v.ingest = 0))),
    bytes_out = (SELECT MAX(o.own_bytes_out) FROM flows o WHERE o.conn_key = flows.conn_key AND (o.ingest = 0
                 OR NOT EXISTS (SELECT 1 FROM flows v WHERE v.conn_key = flows.conn_key AND v.ingest = 0)))
    WHERE is_primary = 1 AND conn_key IN (
        SELECT o.conn_key FROM opened o JOIN flows f ON f.conn_key = o.conn_key WHERE f.state IS NOT 'snapshot');
-- What was counted of a connection already (_record_growth): the bytes it is left with. The old sum, kept, would be
-- larger than the connection's real count, which would then never be counted when it ends.
UPDATE flows SET counted_bytes = (SELECT COALESCE(SUM(COALESCE(p.bytes_in, 0) + COALESCE(p.bytes_out, 0)), 0)
                                  FROM flows p WHERE p.conn_key = flows.conn_key AND p.is_primary = 1)
    WHERE counted_bytes > 0 AND conn_key IN (SELECT conn_key FROM opened);
-- The daily rollups were built from the rows as they were: built again (refresh_rollups leaves the days whose rows are
-- partly gone as they are).
UPDATE rollup_state SET dirty = 1 WHERE day IN (
    SELECT substr(f.last_detected, 1, 10) FROM stricter s JOIN flows f ON f.id = s.id
    UNION SELECT substr(f.last_detected, 1, 10) FROM opened o JOIN flows f ON f.conn_key = o.conn_key);
DROP TABLE opened;
DROP TABLE stricter;
