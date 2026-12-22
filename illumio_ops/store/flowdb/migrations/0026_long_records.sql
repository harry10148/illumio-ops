-- 6.22.1. A record belongs to every window it spans, so a window of weeks ago was read up to now for the ones still
-- seen since. Those last over days, and there are few of them (lab .106: none of 2.8 million; the PCE keeps traffic by
-- UTC day): found by themselves here, the others are bounded by a day past the window (flowsource.query_flows).
CREATE INDEX IF NOT EXISTS ix_flows_long ON flows (last_detected) WHERE substr(last_detected, 1, 10) > substr(first_detected, 1, 10);
