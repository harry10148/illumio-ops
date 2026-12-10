-- 6.19.6: when one detector's rules changed for a store that held its detections. A detection of that kind the old
-- rules made and no run has found again since is not what the detector finds now: the reads that rank, count or list
-- detections leave it out (store/flowdb/analysis.CURRENT), and the reports say how many. Detections stay as made.
CREATE TABLE detector_change (
    detector   TEXT NOT NULL,
    version    TEXT NOT NULL,
    changed_at TEXT NOT NULL,
    PRIMARY KEY (detector, version)
) WITHOUT ROWID;
-- The pivot chain needs a new leg (domain/detectors.detect_pivot_chain): lab .106 reported two standing connections
-- through a file server as a high chain every day.
INSERT INTO detector_change (detector, version, changed_at)
    SELECT 'pivot_chain', '6.19.6', strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')
    WHERE EXISTS (SELECT 1 FROM detections WHERE detector = 'pivot_chain');
