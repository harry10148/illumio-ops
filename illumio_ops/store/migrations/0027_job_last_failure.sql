-- When a job last failed and with what (6.30.0): the page counted failures since the install, "15,154 runs, 96 failed",
-- and could not say whether that was this morning or a month ago. NULL: never, or before this column was there.
-- Owner: illumio_ops.store.job_health.
ALTER TABLE job_health ADD COLUMN last_failed_at TEXT;
ALTER TABLE job_health ADD COLUMN last_failure TEXT;
UPDATE job_health SET last_failed_at = last_finished_at, last_failure = last_error WHERE last_ok = 0;
