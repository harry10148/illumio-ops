"""What a SIEM received against what this product says it sent: "sent" means handed over, not read (Graylog once dropped
every line whose time had a zone, and the page said sent). The SIEM's side is a file exported from it, whatever its
make: any text with each record's identifier somewhere on its line — externalId / external_id (detection:42) for this
product's own, event_href / cs1 (/orgs/1/events/...) for a relayed PCE event. The product's side is read from its
databases with statements of our own."""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from pathlib import Path

from illumio_ops.crosscheck.io import open_ro
from illumio_ops.crosscheck.model import Finding, Run

AREA = "siem"
SAMPLE_MAX = 50
OWN = re.compile(r"\b(alert|detection_update|detection|new_connection|operation):(\d+)\b")
EVENT = re.compile(r"/orgs/\d+/events/[0-9A-Za-z-]+")
RECEIVED = "siem_received"   # Run.cache: the exported file
DESTINATION = "siem_destination"  # Run.cache: the destination's name (None: the only one)
# cursor source -> (its records' kind, database, statement for (first id kept, last id sent, from, to))
_SOURCES = {
    "audit": ("audit", "flows", ("SELECT id, href AS ref, timestamp AS at FROM events WHERE origin = 'ingest' AND id <= ? "
                                "AND ingested_at >= ? AND ingested_at < ?")),
    "detections": ("detection", "flows", ("SELECT id, 'detection:' || id AS ref, available_at AS at FROM detections "
                                         "WHERE withdrawn_at IS NULL AND id <= ? AND available_at >= ? AND available_at < ?")),
    "detection_updates": ("detection_update", "flows", ("SELECT r.id, 'detection_update:' || r.id AS ref, r.at FROM "
                          "detection_rises r JOIN detections d ON d.id = r.detection_id WHERE d.withdrawn_at IS NULL "
                          "AND r.id <= ? AND r.at >= ? AND r.at < ?")),
    "alerts": ("alert", "app", ("SELECT id, 'alert:' || id AS ref, fired_at AS at FROM alerts WHERE notify = 1 AND "
                               "withdrawn_at IS NULL AND id <= ? AND fired_at >= ? AND fired_at < ?")),
    "operations": ("operation", "app", ("SELECT id, 'operation:' || id AS ref, at FROM operator_log WHERE id <= ? "
                                       "AND at >= ? AND at < ?")),
    "new_connections": ("new_connection", "flows", ("SELECT id, 'new_connection:' || id AS ref, recorded_at AS at, "
                        "decision, public FROM new_connection_log WHERE id <= ? AND recorded_at >= ? AND recorded_at < ?")),
}


class NoReceivedFile(Exception):
    """--received was not given, or names no file."""


def read_received(path: Path) -> Counter[str]:
    """How often each identifier is there. One a line: a line that quotes another record's names it after its own."""
    out: Counter[str] = Counter()
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            own, event = OWN.search(line), EVENT.search(line)
            if own is not None:
                out[own.group(0)] += 1
            elif event is not None:
                out[event.group(0)] += 1
    return out


def check(run: Run) -> list[Finding]:
    path = run.cache.get(RECEIVED)
    if path is None:
        raise NoReceivedFile("give the records exported from the SIEM with --received FILE")
    named = run.cache.get(DESTINATION)
    dests = [d for d in run.settings.siem.destinations if d.enabled and named in (None, d.name)]
    if len(dests) != 1:
        return [Finding(AREA, "destination", "unchecked",
                        "name one with --destination: " + (", ".join(d.name for d in run.settings.siem.destinations) or "none is set"))]
    dest = dests[0]
    received = read_received(path)
    if not received:
        return [Finding(AREA, "received records", "inconsistent", "the file names no record of this product or of the PCE")]
    with open_ro(run.paths.app_db) as conn:
        cursors = {r["source"]: r for r in conn.execute("SELECT * FROM siem_cursor WHERE destination_id = ?", (dest.id,))}
        dead = {(r["source"], r["record_id"]) for r in conn.execute(
            "SELECT source, record_id FROM siem_dlq WHERE destination_id = ?", (dest.id,))}
    out: list[Finding] = []
    for source, (kind, db, sql) in _SOURCES.items():
        cur = cursors.get(source)
        if cur is None:
            continue
        with open_ro(run.paths.app_db if db == "app" else run.paths.flows_db) as conn:
            # Compared as text, as stored: both databases write UTC in one form each.
            rows = conn.execute(sql, (cur["last_id"], _text(run.start, db), _text(run.end, db))).fetchall()
        if source == "new_connections":
            wanted = {d.value for d in dest.new_connection_decisions}
            rows = [r for r in rows if (not wanted or (r["decision"] or "unknown") in wanted)
                    and not (dest.new_connection_internal_only and r["public"])]
        rows = [r for r in rows if (source, r["id"]) not in dead]
        missing = [r for r in rows if r["ref"] not in received]
        twice = sum(1 for r in rows if received[r["ref"]] > 1)
        said = f"{len(rows)} sent to {dest.name}, {len(rows) - len(missing)} of them received"
        if twice:
            said += f", {twice} more than once (at least once is the promise: externalId tells them apart)"
        if missing:
            out.append(Finding(AREA, f"{kind}: received", "inconsistent",
                               f"{said}; {len(missing)} are not in the file. Those of before the destination was added were "
                               "never sent; the others were handed over and not kept by the SIEM.",
                               sample=[{"ref": r["ref"], "at": r["at"]} for r in missing[:SAMPLE_MAX]]))
        else:
            out.append(Finding(AREA, f"{kind}: received", "consistent" if rows else "unchecked",
                               said if rows else f"nothing was sent to {dest.name} in the period"))
    return out


def _text(value: datetime, db: str) -> str:
    return value.isoformat(timespec="milliseconds" if db == "flows" else "microseconds")


