-- 6.23.0. "Who initiates management-port connections" read 30 days by scanning every record, seven times over: 130 s
-- on .106 (2.8 million records, 5,023 of them on a management port). The key is written as one number so that only a
-- read that asks for it uses this index (filter.PORT_KEY): on a busy port walking it is slower than a scan, and the
-- planner, which has no statistics, could not tell (flowsource.port_index_pays decides).
CREATE INDEX IF NOT EXISTS ix_flows_port ON flows (port * 256 + proto);
