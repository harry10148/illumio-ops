"""The operator log (table operator_log): added to and read, and past its age deleted by the retention job. There is no
other delete and no update on purpose: whoever is signed in must not be able to erase what they did."""
from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any


@dataclass(frozen=True)
class Entry:
    at: datetime
    actor: str
    channel: str
    source_ip: str | None
    action: str
    target: str | None
    outcome: str
    reason: str | None
    changes_json: str


def add(conn: sqlite3.Connection, e: Entry) -> int:
    with conn:
        cur = conn.execute("INSERT INTO operator_log (at, actor, channel, source_ip, action, target, outcome, reason, "
                           "changes_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (e.at.isoformat(), e.actor, e.channel, e.source_ip, e.action, e.target, e.outcome, e.reason,
                            e.changes_json))
    return int(cur.lastrowid or 0)


def _where(since: datetime, actions: Sequence[str] | None, problems: bool, text: str | None) -> tuple[str, list[Any]]:
    parts, args = ["at >= ?"], [since.isoformat()]
    if actions is not None:
        parts.append(f"action IN ({','.join('?' * len(actions))})")
        args += actions
    if problems:
        parts.append("outcome <> 'done'")
    if text:
        parts.append("(instr(lower(actor), lower(?)) OR instr(COALESCE(source_ip, ''), ?) OR "
                     "instr(lower(COALESCE(target, '')), lower(?)) OR instr(lower(changes_json), lower(?)))")
        args += [text] * 4
    return " AND ".join(parts), args


def page(conn: sqlite3.Connection, *, since: datetime, actions: Sequence[str] | None = None, problems: bool = False,
         text: str | None = None, limit: int, offset: int) -> tuple[list[sqlite3.Row], int]:
    where, args = _where(since, actions, problems, text)
    rows = conn.execute(f"SELECT * FROM operator_log WHERE {where} ORDER BY id DESC LIMIT ? OFFSET ?",
                        [*args, limit, offset]).fetchall()
    return rows, int(conn.execute(f"SELECT COUNT(*) FROM operator_log WHERE {where}", args).fetchone()[0])


def after(conn: sqlite3.Connection, after_id: int, limit: int) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM operator_log WHERE id > ? ORDER BY id LIMIT ?", (after_id, limit)).fetchall()


def has_signed_in(conn: sqlite3.Connection) -> bool:
    """Somebody has signed in (within the time entries are kept)."""
    return conn.execute("SELECT 1 FROM operator_log WHERE action = 'auth.login' AND outcome = 'done' LIMIT 1").fetchone() is not None


def count_before(conn: sqlite3.Connection, cutoff: datetime, *, after_id: int) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM operator_log WHERE id > ? AND at < ?",
                            (after_id, cutoff.isoformat())).fetchone()[0])


def delete_before(conn: sqlite3.Connection, cutoff: datetime) -> int:
    with conn:
        return conn.execute("DELETE FROM operator_log WHERE at < ?", (cutoff.isoformat(),)).rowcount
