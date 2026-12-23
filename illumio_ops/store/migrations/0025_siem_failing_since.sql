-- Since when a destination has taken nothing from a source: set by the first failure after a send, cleared by the next
-- send (6.27.0). A backlog alone says a quiet installation's dead SIEM only after weeks. Owner: illumio_ops.store.siem.
ALTER TABLE siem_cursor ADD COLUMN failing_since TEXT;
