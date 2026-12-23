-- Each time a detection already let through rose in severity (6.28.0): the SIEM was sent a detection once, as it was
-- first found, and never heard that it had become critical. Owner: illumio_ops.store.flowdb.analysis.
CREATE TABLE detection_rises (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    detection_id  INTEGER NOT NULL,
    severity_from TEXT NOT NULL,
    severity_to   TEXT NOT NULL,
    at            TEXT NOT NULL
);
CREATE INDEX ix_detection_rises_detection ON detection_rises (detection_id);
