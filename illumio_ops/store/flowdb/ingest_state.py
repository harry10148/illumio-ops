"""Collection progress per source (ingest_state) and the windows that failed or were truncated
(ingest_gaps). A watermark only moves through mark_ok; a failure never advances it."""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from illumio_ops.store.flowdb.db import db_time, transaction

GapKind = Literal["failed", "truncated"]


@dataclass(frozen=True)
class IngestState:
    source: str
    watermark: datetime | None
    last_started_at: datetime | None
    last_finished_at: datetime | None
    last_ok_at: datetime | None
    last_error: str | None
    last_rows: int | None
    consecutive_failures: int
    progress: dict[str, Any] | None


@dataclass(frozen=True)
class Gap:
    id: int
    source: str
    window_start: datetime
    window_end: datetime
    kind: str
    detail: str | None
    recorded_at: datetime
    resolved_at: datetime | None


def _t(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def get(conn: sqlite3.Connection, source: str) -> IngestState | None:
    row = conn.execute("SELECT * FROM ingest_state WHERE source = ?", (source,)).fetchone()
    if row is None:
        return None
    return IngestState(
        source=row["source"], watermark=_t(row["watermark"]), last_started_at=_t(row["last_started_at"]),
        last_finished_at=_t(row["last_finished_at"]), last_ok_at=_t(row["last_ok_at"]),
        last_error=row["last_error"], last_rows=row["last_rows"],
        consecutive_failures=row["consecutive_failures"],
        progress=json.loads(row["progress_json"]) if row["progress_json"] else None,
    )


def all_states(conn: sqlite3.Connection) -> dict[str, IngestState]:
    out: dict[str, IngestState] = {}
    for (source,) in conn.execute("SELECT source FROM ingest_state").fetchall():
        state = get(conn, source)
        if state is not None:
            out[source] = state
    return out


def mark_started(conn: sqlite3.Connection, source: str, at: datetime) -> None:
    with transaction(conn):
        conn.execute("INSERT INTO ingest_state (source, last_started_at) VALUES (?, ?) "
                     "ON CONFLICT(source) DO UPDATE SET last_started_at = excluded.last_started_at",
                     (source, db_time(at)))


def mark_ok(conn: sqlite3.Connection, source: str, at: datetime, *, watermark: datetime | None, rows: int,
            progress: dict[str, Any] | None = None) -> None:
    with transaction(conn):
        conn.execute(
            "INSERT INTO ingest_state (source, watermark, last_finished_at, last_ok_at, last_error, last_rows, "
            "consecutive_failures, progress_json) VALUES (?, ?, ?, ?, NULL, ?, 0, ?) "
            "ON CONFLICT(source) DO UPDATE SET watermark = COALESCE(excluded.watermark, watermark), "
            "last_finished_at = excluded.last_finished_at, last_ok_at = excluded.last_ok_at, last_error = NULL, "
            "last_rows = excluded.last_rows, consecutive_failures = 0, "
            "progress_json = COALESCE(excluded.progress_json, progress_json)",
            (source, db_time(watermark) if watermark else None, db_time(at), db_time(at), rows,
             json.dumps(progress) if progress is not None else None))


def mark_failed(conn: sqlite3.Connection, source: str, at: datetime, error: str) -> None:
    with transaction(conn):
        conn.execute(
            "INSERT INTO ingest_state (source, last_finished_at, last_error, consecutive_failures) "
            "VALUES (?, ?, ?, 1) ON CONFLICT(source) DO UPDATE SET last_finished_at = excluded.last_finished_at, "
            "last_error = excluded.last_error, consecutive_failures = consecutive_failures + 1",
            (source, db_time(at), error[:500]))


def set_progress(conn: sqlite3.Connection, source: str, progress: dict[str, Any] | None) -> None:
    with transaction(conn):
        conn.execute("INSERT INTO ingest_state (source, progress_json) VALUES (?, ?) "
                     "ON CONFLICT(source) DO UPDATE SET progress_json = excluded.progress_json",
                     (source, json.dumps(progress) if progress is not None else None))


def record_gap(conn: sqlite3.Connection, source: str, start: datetime, end: datetime, kind: GapKind,
               detail: str | None, at: datetime) -> None:
    with transaction(conn):
        conn.execute("INSERT INTO ingest_gaps (source, window_start, window_end, kind, detail, recorded_at) "
                     "VALUES (?, ?, ?, ?, ?, ?)",
                     (source, db_time(start), db_time(end), kind, (detail or "")[:500] or None, db_time(at)))


def resolve_failed_gaps(conn: sqlite3.Connection, source: str, start: datetime, end: datetime,
                        at: datetime) -> int:
    """A later successful read of [start, end] covers earlier failed windows inside it."""
    with transaction(conn):
        cur = conn.execute(
            "UPDATE ingest_gaps SET resolved_at = ? WHERE source = ? AND kind = 'failed' AND resolved_at IS NULL "
            "AND window_start >= ? AND window_end <= ?", (db_time(at), source, db_time(start), db_time(end)))
        return cur.rowcount


def resolve_covered_gaps(conn: sqlite3.Connection, source: str, at: datetime) -> int:
    """Failed windows that later reads have covered completely, however many reads that took (a
    catch-up read an hour at a time can fail part-way more than once)."""
    ranges = conn.execute("SELECT range_start, range_end FROM ingest_coverage WHERE source = ?", (source,)).fetchall()
    gaps = conn.execute("SELECT id, window_start, window_end FROM ingest_gaps WHERE source = ? AND kind = 'failed' "
                        "AND resolved_at IS NULL", (source,)).fetchall()
    done = [(db_time(at), g[0]) for g in gaps if any(a <= g[1] and g[2] <= b for a, b in ranges)]
    with transaction(conn):
        conn.executemany("UPDATE ingest_gaps SET resolved_at = ? WHERE id = ?", done)
    return len(done)


def add_coverage(conn: sqlite3.Connection, source: str, start: datetime, end: datetime) -> None:
    """[start, end] has been read and stored; join it with the ranges it overlaps or touches."""
    lo, hi = db_time(start), db_time(end)
    with transaction(conn):
        rows = conn.execute("SELECT range_start, range_end FROM ingest_coverage WHERE source = ? "
                            "AND range_start <= ? AND range_end >= ?", (source, hi, lo)).fetchall()
        conn.executemany("DELETE FROM ingest_coverage WHERE source = ? AND range_start = ?",
                         [(source, r[0]) for r in rows])
        lo = min([lo, *(r[0] for r in rows)])
        hi = max([hi, *(r[1] for r in rows)])
        conn.execute("INSERT INTO ingest_coverage (source, range_start, range_end) VALUES (?, ?, ?)",
                     (source, lo, hi))


def coverage(conn: sqlite3.Connection, source: str) -> list[tuple[datetime, datetime]]:
    return [(datetime.fromisoformat(a), datetime.fromisoformat(b)) for a, b in conn.execute(
        "SELECT range_start, range_end FROM ingest_coverage WHERE source = ? ORDER BY range_start", (source,))]


def open_gaps(conn: sqlite3.Connection, source: str | None = None) -> list[Gap]:
    sql = "SELECT * FROM ingest_gaps WHERE resolved_at IS NULL"
    args: tuple[Any, ...] = ()
    if source is not None:
        sql += " AND source = ?"
        args = (source,)
    rows = conn.execute(sql + " ORDER BY window_start", args).fetchall()
    return [Gap(id=r["id"], source=r["source"], window_start=datetime.fromisoformat(r["window_start"]),
                window_end=datetime.fromisoformat(r["window_end"]), kind=r["kind"], detail=r["detail"],
                recorded_at=datetime.fromisoformat(r["recorded_at"]), resolved_at=_t(r["resolved_at"]))
            for r in rows]


def gaps_after(conn: sqlite3.Connection, after_id: int, and_ids: Sequence[int] = ()) -> list[Gap]:
    """Every gap recorded after this id, and these earlier ones, resolved or not."""
    rows = conn.execute(f"SELECT * FROM ingest_gaps WHERE id > ? OR id IN ({','.join('?' * len(and_ids))}) ORDER BY id",
                        (after_id, *and_ids)).fetchall()
    return [Gap(id=r["id"], source=r["source"], window_start=datetime.fromisoformat(r["window_start"]),
                window_end=datetime.fromisoformat(r["window_end"]), kind=r["kind"], detail=r["detail"],
                recorded_at=datetime.fromisoformat(r["recorded_at"]), resolved_at=_t(r["resolved_at"]))
            for r in rows]


def max_gap_id(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COALESCE(MAX(id), 0) FROM ingest_gaps").fetchone()[0])


def delete_gaps_before(conn: sqlite3.Connection, cutoff: datetime) -> int:
    with transaction(conn):
        return conn.execute("DELETE FROM ingest_gaps WHERE recorded_at < ?", (db_time(cutoff),)).rowcount
