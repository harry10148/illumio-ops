"""Background job health (owner of table job_health): when each job last ran and how it went."""
from __future__ import annotations

import sqlite3
from datetime import datetime

from pydantic import BaseModel


class JobHealth(BaseModel):
    job_id: str
    last_started_at: datetime
    last_finished_at: datetime | None
    last_ok: bool | None
    last_error: str | None
    runs: int
    failures: int
    consecutive_failures: int = 0
    last_failed_at: datetime | None = None  # None beside failures: they were before this was kept
    last_failure: str | None = None         # what it said; last_error is the last run's, gone once one goes well


def record_start(conn: sqlite3.Connection, job_id: str, at: datetime) -> None:
    with conn:
        conn.execute(
            "INSERT INTO job_health (job_id, last_started_at) VALUES (?, ?) "
            "ON CONFLICT(job_id) DO UPDATE SET last_started_at = excluded.last_started_at",
            (job_id, at.isoformat()),
        )


def record_finish(conn: sqlite3.Connection, job_id: str, at: datetime, error: str | None) -> None:
    with conn:
        conn.execute(
            "UPDATE job_health SET last_finished_at = ?, last_ok = ?, last_error = ?, "
            "runs = runs + 1, failures = failures + ?, "
            "consecutive_failures = CASE WHEN ? THEN 0 ELSE consecutive_failures + 1 END, "
            "last_failed_at = COALESCE(?, last_failed_at), last_failure = COALESCE(?, last_failure) WHERE job_id = ?",
            (at.isoformat(), error is None, error, 0 if error is None else 1, error is None,
             at.isoformat() if error is not None else None, error, job_id),
        )


def end_interrupted(conn: sqlite3.Connection, at: datetime) -> None:
    """At a start: what a stop cut off is over. A job only ever started by hand would read as running for ever."""
    with conn:
        conn.execute("UPDATE job_health SET last_finished_at = ? WHERE last_finished_at IS NULL "
                     "OR last_finished_at < last_started_at", (at.isoformat(),))


def list_health(conn: sqlite3.Connection) -> list[JobHealth]:
    rows = conn.execute(
        "SELECT job_id, last_started_at, last_finished_at, last_ok, last_error, runs, failures, consecutive_failures, "
        "last_failed_at, last_failure "
        "FROM job_health ORDER BY job_id"
    ).fetchall()
    return [JobHealth(
        job_id=r["job_id"],
        last_started_at=datetime.fromisoformat(r["last_started_at"]),
        last_finished_at=datetime.fromisoformat(r["last_finished_at"]) if r["last_finished_at"] else None,
        last_ok=None if r["last_ok"] is None else bool(r["last_ok"]),
        last_error=r["last_error"],
        runs=r["runs"],
        failures=r["failures"],
        consecutive_failures=r["consecutive_failures"],
        last_failed_at=datetime.fromisoformat(r["last_failed_at"]) if r["last_failed_at"] else None,
        last_failure=r["last_failure"],
    ) for r in rows]
