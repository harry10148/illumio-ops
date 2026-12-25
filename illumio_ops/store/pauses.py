"""Maintenance windows, the times notifications are paused (owner of notification_pauses, in data/app.sqlite). Windows
never overlap: each says on its own what it held back when it ends. What a window holds are deliveries (store.alerts)."""
from __future__ import annotations

import sqlite3
from datetime import datetime


def _t(value: datetime) -> str:
    return value.isoformat()


_FREE = ("NOT EXISTS (SELECT 1 FROM notification_pauses o WHERE o.id != :id AND o.ends_at > :starts AND o.starts_at < :ends)")


def create(conn: sqlite3.Connection, *, starts_at: datetime, ends_at: datetime, note: str, keep_critical: bool, by: str,
           at: datetime) -> int | None:
    """None: another window covers a part of this one (looked at by the statement that writes it, so two saved at
    once cannot both be taken)."""
    cur = conn.execute(
        "INSERT INTO notification_pauses (starts_at, ends_at, note, keep_critical, created_by, created_at) "
        f"SELECT :starts, :ends, :note, :keep, :by, :at WHERE {_FREE}",
        {"id": 0, "starts": _t(starts_at), "ends": _t(ends_at), "note": note, "keep": int(keep_critical), "by": by, "at": _t(at)})
    return int(cur.lastrowid or 0) if cur.rowcount else None


def get(conn: sqlite3.Connection, pause_id: int) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute("SELECT * FROM notification_pauses WHERE id = ?", (pause_id,)).fetchone()
    return row


def change(conn: sqlite3.Connection, pause_id: int, *, starts_at: datetime, ends_at: datetime, note: str, keep_critical: bool,
           version: int, at: datetime) -> bool:
    """False: changed or over meanwhile, or another window covers a part of what it would be (the caller tells which)."""
    return conn.execute(
        "UPDATE notification_pauses SET starts_at = :starts, ends_at = :ends, note = :note, keep_critical = :keep, "
        f"version = version + 1 WHERE id = :id AND version = :version AND ends_at > :at AND settled_at IS NULL AND {_FREE}",
        {"id": pause_id, "starts": _t(starts_at), "ends": _t(ends_at), "note": note, "keep": int(keep_critical),
         "version": version, "at": _t(at)}).rowcount > 0


def end_now(conn: sqlite3.Connection, pause_id: int, *, by: str, at: datetime) -> bool:
    """False: it is not running."""
    return conn.execute("UPDATE notification_pauses SET ends_at = ?, ended_by = ?, version = version + 1 "
                        "WHERE id = ? AND starts_at <= ? AND ends_at > ?", (_t(at), by, pause_id, _t(at), _t(at))).rowcount > 0


def cancel(conn: sqlite3.Connection, pause_id: int, *, at: datetime) -> bool:
    """A window that has not begun is taken away; False: it has."""
    return conn.execute("DELETE FROM notification_pauses WHERE id = ? AND starts_at > ?", (pause_id, _t(at))).rowcount > 0


def running(conn: sqlite3.Connection, at: datetime) -> sqlite3.Row | None:
    """The window `at` falls in. One whose end was dealt with holds nothing any more: an evaluation that began before
    the end and records after it would leave its alert held for good."""
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM notification_pauses WHERE starts_at <= ? AND ends_at > ? AND settled_at IS NULL", (_t(at), _t(at))).fetchone()
    return row


def upcoming(conn: sqlite3.Connection, at: datetime) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM notification_pauses WHERE starts_at > ? ORDER BY starts_at", (_t(at),)).fetchall()


def past(conn: sqlite3.Connection, at: datetime, *, limit: int) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM notification_pauses WHERE ends_at <= ? ORDER BY ends_at DESC, id DESC LIMIT ?",
                        (_t(at), limit)).fetchall()


def to_settle(conn: sqlite3.Connection, at: datetime) -> list[sqlite3.Row]:
    """The windows that are over and whose end was not dealt with, oldest first."""
    return conn.execute("SELECT * FROM notification_pauses WHERE ends_at <= ? AND settled_at IS NULL ORDER BY ends_at",
                        (_t(at),)).fetchall()


def settle(conn: sqlite3.Connection, pause_id: int, at: datetime) -> bool:
    """False: somebody dealt with it meanwhile, or made it longer since it was read."""
    return conn.execute("UPDATE notification_pauses SET settled_at = ? WHERE id = ? AND settled_at IS NULL AND ends_at <= ?",
                        (_t(at), pause_id, _t(at))).rowcount > 0


def delete_before(conn: sqlite3.Connection, cutoff: datetime) -> int:
    """Not one whose word is still to be sent: the message is written from it."""
    with conn:
        return conn.execute("DELETE FROM notification_pauses WHERE ends_at < ? AND settled_at IS NOT NULL AND id NOT IN "
                            "(SELECT pause_id FROM alert_deliveries WHERE status = 'pending' AND pause_id IS NOT NULL)",
                            (_t(cutoff),)).rowcount
