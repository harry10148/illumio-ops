"""Detections marked known (owner of detection_annotations, in data/app.sqlite)."""
from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import datetime

_SAME = ("pce_url = ? AND org_id = ? AND detector = ? AND subject_key = ? AND fingerprint IS ?")


def add(conn: sqlite3.Connection, *, pce_url: str, org_id: str, detector: str, subject_key: str,
        fingerprint: str | None, reason: str, created_by: str, at: datetime) -> int:
    """One mark per detector, subject and fingerprint: marking the same again (a second press, a second operator)
    gives it the new reason, by whom and when, and answers its id. One statement inserts, so two at once make one."""
    key = (pce_url, org_id, detector, subject_key, fingerprint)
    cur = conn.execute("INSERT INTO detection_annotations (pce_url, org_id, detector, subject_key, fingerprint, reason, "
                       "created_at, created_by) SELECT ?, ?, ?, ?, ?, ?, ?, ? "
                       f"WHERE NOT EXISTS (SELECT 1 FROM detection_annotations WHERE {_SAME})",
                       (*key, reason, at.isoformat(), created_by, *key))
    if cur.rowcount:
        return int(cur.lastrowid or 0)
    # marks made twice before 6.31.0 are all the same mark: each gets the new reason
    conn.execute(f"UPDATE detection_annotations SET reason = ?, created_at = ?, created_by = ? WHERE {_SAME}",
                 (reason, at.isoformat(), created_by, *key))
    row = conn.execute(f"SELECT MAX(id) FROM detection_annotations WHERE {_SAME}", key).fetchone()
    return int(row[0])


def remove(conn: sqlite3.Connection, annotation_id: int, *, pce_url: str, org_id: str) -> bool:
    """With it, the marks of the same detector, subject and fingerprint made twice before 6.31.0: one left behind
    would keep the notifications off."""
    row = conn.execute("SELECT * FROM detection_annotations WHERE id = ? AND pce_url = ? AND org_id = ?",
                       (annotation_id, pce_url, org_id)).fetchone()
    if row is None:
        return False
    conn.execute(f"DELETE FROM detection_annotations WHERE {_SAME}",
                 (pce_url, org_id, row["detector"], row["subject_key"], row["fingerprint"]))
    return True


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
