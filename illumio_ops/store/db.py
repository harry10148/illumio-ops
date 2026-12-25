"""SQLite connection setup and schema migrations for the application state database
(data/app.sqlite) and, with another migrations package, the flow database."""
from __future__ import annotations

import re
import sqlite3
import time
from importlib import resources
from pathlib import Path
from typing import Literal, Self

_MIGRATION_NAME = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")


# How long a statement waits for another connection's write. Every write is short; what holds one up is the disk under
# it (.106 and .135, 2026-12-25: a stall of over five seconds, and with the five seconds this was, every job started in
# the same second said "database is locked").
BUSY_TIMEOUT_SECONDS = 30.0


class ClosingConnection(sqlite3.Connection):
    """A connection whose outermost `with` block ends it: committed or rolled back as sqlite3 does, then closed.
    sqlite3's own `with` only ends the transaction, and a Connection is part of a reference cycle, so one left open
    kept its file descriptors until the cycle collector ran — 31 open after 80 requests, measured 2026-11-14. The
    service may hold 1,024 files. A `with conn:` inside (the store's functions use it for a transaction) ends that
    transaction and leaves the connection open. What is used after the outermost block must be read inside it."""

    _depth = 0

    def __enter__(self) -> Self:
        self._depth += 1
        super().__enter__()
        return self

    def __exit__(self, *exc: object) -> Literal[False]:
        self._depth -= 1
        try:
            super().__exit__(*exc)  # type: ignore[arg-type]
        finally:
            if self._depth <= 0:
                self.close()
        return False


def connect(path: Path, *, factory: type[sqlite3.Connection] = sqlite3.Connection) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=BUSY_TIMEOUT_SECONDS, factory=factory)
    conn.row_factory = sqlite3.Row
    try:
        _use_wal(conn)
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(f"PRAGMA busy_timeout={int(BUSY_TIMEOUT_SECONDS * 1000)}")
    except BaseException:
        conn.close()
        raise
    return conn


def _use_wal(conn: sqlite3.Connection) -> None:
    """Switch a new database to WAL (a database switched once stays switched). SQLite refuses the
    switch at once, without the busy timeout, while another connection holds a write lock — job
    threads opening a brand-new store at the same moment — so this waits for it like a busy lock."""
    deadline = time.monotonic() + BUSY_TIMEOUT_SECONDS
    while True:
        try:
            if conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal":
                return
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) or time.monotonic() >= deadline:
                raise
        else:
            raise sqlite3.OperationalError("the database could not be switched to WAL")
        time.sleep(0.05)


APP_MIGRATIONS = "illumio_ops.store.migrations"


def _migrations(package: str = APP_MIGRATIONS) -> list[tuple[int, str]]:
    out = []
    for entry in resources.files(package).iterdir():
        m = _MIGRATION_NAME.match(entry.name)
        if m:
            out.append((int(m.group(1)), entry.read_text(encoding="utf-8")))
    out.sort()
    versions = [v for v, _ in out]
    if versions != list(range(1, len(versions) + 1)):
        raise RuntimeError(f"migration files are not numbered 1..N without gaps: {versions}")
    return out


def migrate(conn: sqlite3.Connection, package: str = APP_MIGRATIONS) -> int:
    """Apply pending migrations, one transaction per file; return the resulting version.

    A database newer than this program is refused rather than used: running an
    older build against a newer schema is how data gets silently mangled.
    """
    migrations = _migrations(package)
    latest = migrations[-1][0] if migrations else 0
    current = _user_version(conn)
    if current > latest:
        raise RuntimeError(f"database schema version {current} is newer than this program ({latest})")
    pending = [(v, sql) for v, sql in migrations if v > current]
    if not pending:
        return current
    # Job threads (and the rescue command) open a new database at the same moment: each step
    # takes the write lock first and re-reads the version under it, so it is applied once.
    legacy = conn.autocommit
    conn.autocommit = True  # executescript must not commit the BEGIN IMMEDIATE below
    try:
        for version, sql in pending:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if _user_version(conn) < version:
                    conn.executescript(f"{sql}\nPRAGMA user_version = {version};")
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
    finally:
        conn.autocommit = legacy
    return _user_version(conn)


def pending_migrations(conn: sqlite3.Connection, package: str = APP_MIGRATIONS) -> int:
    """How many migrations migrate() would apply (0 for a database newer than this program)."""
    return max(0, len(_migrations(package)) - _user_version(conn))


def _user_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])
