-- When what a system alert reported is over (6.31.0; owner: illumio_ops.store.alerts). ongoing: 1 while the state it
-- reports goes on (the PCE does not answer, a collection, a job or a channel fails, a SIEM destination takes nothing,
-- the disk is short of room); 0 once that is over or nobody can tell any more (its destination was removed), and for an
-- alert about something that happened. recovered_at: when it was over; recovery_json: since when it had gone on, and
-- whether the data of that time is whole. The alerts from before this are never looked at: what they reported ended long
-- ago, and nobody is told so now.
ALTER TABLE alerts ADD COLUMN ongoing INTEGER NOT NULL DEFAULT 0;
ALTER TABLE alerts ADD COLUMN recovered_at TEXT;
ALTER TABLE alerts ADD COLUMN recovery_json TEXT;
CREATE INDEX ix_alerts_ongoing ON alerts (ongoing) WHERE ongoing = 1;
-- What a delivery says: the alert, or that what it reported is over.
ALTER TABLE alert_deliveries ADD COLUMN about TEXT NOT NULL DEFAULT 'alert' CHECK (about IN ('alert', 'recovery'));
-- Since when the PCE's health checks have gone the way the last one did, failing or passing (owner:
-- illumio_ops.services.pce_health). NULL: the last check was before this was kept.
ALTER TABLE pce_probe ADD COLUMN since TEXT;
