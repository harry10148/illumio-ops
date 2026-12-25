"""Known causes of tampering (owner of tamper_annotations, in data/app.sqlite)."""
from __future__ import annotations

import sqlite3
from datetime import datetime

_SAME = "pce_url = ? AND org_id = ? AND host_href IS ? AND pattern IS ? AND process IS ?"


def add(conn: sqlite3.Connection, *, pce_url: str, org_id: str, host_href: str | None, pattern: str | None,
        process: str | None, reason: str, created_by: str, at: datetime) -> int:
    """One known cause per host, pattern and process (as detection_annotations.add): the same one noted again, by a
    second press or a second operator, is given the new reason."""
    same = (pce_url, org_id, host_href, pattern, process)
    cur = conn.execute("INSERT INTO tamper_annotations (pce_url, org_id, host_href, pattern, process, reason, created_at, "
                       f"created_by) SELECT ?, ?, ?, ?, ?, ?, ?, ? WHERE NOT EXISTS (SELECT 1 FROM tamper_annotations WHERE {_SAME})",
                       (*same, reason, at.isoformat(), created_by, *same))
    if cur.rowcount:
        return int(cur.lastrowid or 0)
    conn.execute(f"UPDATE tamper_annotations SET reason = ?, created_at = ?, created_by = ? WHERE {_SAME}",
                 (reason, at.isoformat(), created_by, *same))
    return int(conn.execute(f"SELECT MAX(id) FROM tamper_annotations WHERE {_SAME}", same).fetchone()[0])


def remove(conn: sqlite3.Connection, annotation_id: int, *, pce_url: str, org_id: str) -> bool:
    """With it, the same cause noted twice before 6.31.0: one left behind would go on explaining the tampering away."""
    row = conn.execute("SELECT * FROM tamper_annotations WHERE id = ? AND pce_url = ? AND org_id = ?",
                       (annotation_id, pce_url, org_id)).fetchone()
    if row is None:
        return False
    conn.execute(f"DELETE FROM tamper_annotations WHERE {_SAME}",
                 (pce_url, org_id, row["host_href"], row["pattern"], row["process"]))
    return True


def for_pce(conn: sqlite3.Connection, pce_url: str, org_id: str) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM tamper_annotations WHERE pce_url = ? AND org_id = ? ORDER BY id",
                        (pce_url, org_id)).fetchall()


def move_pce(conn: sqlite3.Connection, *, old_url: str, new_url: str, org_id: str) -> int:
    """The same PCE moved to a new address (System › PCE connection, decision D3): its rows follow it."""
    return int(conn.execute("UPDATE tamper_annotations SET pce_url = ? WHERE pce_url = ? AND org_id = ?",
                            (new_url, old_url, org_id)).rowcount)
