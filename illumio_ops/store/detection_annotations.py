"""Detections marked known (owner of detection_annotations, in data/app.sqlite)."""
from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import datetime


def add(conn: sqlite3.Connection, *, pce_url: str, org_id: str, detector: str, subject_key: str,
        fingerprint: str | None, reason: str, created_by: str, at: datetime) -> int:
    cur = conn.execute("INSERT INTO detection_annotations (pce_url, org_id, detector, subject_key, fingerprint, reason, "
                       "created_at, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       (pce_url, org_id, detector, subject_key, fingerprint, reason, at.isoformat(), created_by))
    return int(cur.lastrowid or 0)


def remove(conn: sqlite3.Connection, annotation_id: int, *, pce_url: str, org_id: str) -> bool:
    return conn.execute("DELETE FROM detection_annotations WHERE id = ? AND pce_url = ? AND org_id = ?",
                        (annotation_id, pce_url, org_id)).rowcount > 0


def for_pce(conn: sqlite3.Connection, pce_url: str, org_id: str) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM detection_annotations WHERE pce_url = ? AND org_id = ? ORDER BY id",
                        (pce_url, org_id)).fetchall()


def move_pce(conn: sqlite3.Connection, *, old_url: str, new_url: str, org_id: str) -> int:
    """The same PCE moved to a new address (System › PCE connection, decision D3): its rows follow it."""
    return int(conn.execute("UPDATE detection_annotations SET pce_url = ? WHERE pce_url = ? AND org_id = ?",
                            (new_url, old_url, org_id)).rowcount)


def marked(row: sqlite3.Row, marks: Sequence[sqlite3.Row]) -> bool:
    """A mark (of for_pce) covers this detection: its fingerprint, or its host for the whole detector."""
    return any(mark["detector"] == row["detector"] and
               (mark["fingerprint"] == row["fingerprint"] if mark["fingerprint"] is not None
                else mark["subject_key"] == row["subject_key"]) for mark in marks)
