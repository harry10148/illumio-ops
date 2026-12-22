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
UPDATE flows SET own_decision = policy_decision, own_boundary = boundary_decision,
    policy_decision = (SELECT decision FROM stricter s WHERE s.id = flows.id),
    boundary_decision = (SELECT boundary FROM stricter s WHERE s.id = flows.id)
    WHERE id IN (SELECT id FROM stricter);
DROP TABLE stricter;
-- A VEN reports a connection that stays open every few minutes, each time with the bytes since it opened; the PCE adds
-- those up. The sum is no amount of traffic (lab .106: 14.7 TB in a week for a connection that moved some 2 GB), so a
-- snapshot carries none (domain/flows.py: normalize_flow). When the connection ends, its last record has its bytes.
UPDATE flow_increments SET bytes = NULL WHERE bytes IS NOT NULL
    AND record_key IN (SELECT record_key FROM flows WHERE state = 'snapshot');
UPDATE flows SET bytes_in = NULL, bytes_out = NULL, own_bytes_in = NULL, own_bytes_out = NULL
    WHERE state = 'snapshot' AND (bytes_in IS NOT NULL OR own_bytes_in IS NOT NULL OR bytes_out IS NOT NULL
                                  OR own_bytes_out IS NOT NULL);
