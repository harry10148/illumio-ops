"""On-demand traffic (spec §6.4, 2026-10-29): a period read from the PCE into a throwaway flow store when the
install keeps no traffic for it (lightweight mode, or a period past the local retention).

The store has the same schema as the install's own, so a report is built from it with the same SQL. It is read
a UTC day at a time (the PCE keeps traffic by UTC day, services/collect/windows.py), each query at most PER_QUERY
rows (lab: one download of 150k rows peaked at 1.4 GB) and written
before the next is read; a day at the cap is halved like a collection cycle's window, and what still caps at the
smallest window is kept and recorded as a truncated gap. What a report is about is read first and what it only compares
with (the baseline before it) after, going back a day at a time: read oldest first, a month of baseline used up the row
limit and the report's own week was never read (6.30.0). The file lives under the install's data directory and goes when the pull ends,
however it ends; the service sweeps leftovers at start."""
from __future__ import annotations

import dataclasses
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from illumio_ops.domain.filter import FilterSpec, to_pce_payload
from illumio_ops.domain.values import DataOrigin, IngestSource
from illumio_ops.paths import InstallPaths
from illumio_ops.pce.async_query import run_traffic_query, traffic_payload
from illumio_ops.services.collect.guard import ensure_binding, require_same_pce
from illumio_ops.services.collect.traffic import (
    PCE_FAILURES,
    QUERY_DEADLINE_SECONDS,
    normalize_all,
)
from illumio_ops.services.collect.windows import (
    MAX_DEPTH,
    MIN_WINDOW,
    asked_end,
    day_end,
)
from illumio_ops.services.context import AppContext
from illumio_ops.store.flowdb import (
    analysis,
    capabilities,
    ingest_state,
    ip_lists,
    labels,
    policy_objects,
    ransomware,
    workloads,
)
from illumio_ops.store.flowdb.db import FlowDb, transaction
from illumio_ops.store.flowdb.flows import refresh_rollups, upsert_flows

PER_QUERY = 50_000  # rows one query may return: about 400 MB held while it is parsed
QUIET = timedelta(days=3)  # a long weekend without one connection, before the first record of a pull
ONDEMAND_MAX_ROWS = 1_000_000  # rows one pull may read in all; the rest of the period is a recorded gap
QUERY_NAME = "illumio-ops on-demand"
# Lab, 2026-10-29: a query costs by the rows it returns (one dense day ~25k rows in 18 s; a capped 50k-row query
# 30 s, thrown away when halved), so the span is read a day at a time: halving from the whole span spent more on
# discarded capped answers than daily windows did (posture 1,290 s against 960 s).
WINDOW = timedelta(days=1)
# A day at the cap is halved until its pieces fit, and the next day is read in pieces of the size that fit (a day
# is like the one before; the PCE's matches_count stops near the cap — lab: 220,000 at 200,000 — so it cannot say
# how many pieces a day needs). A day that read under half a query's rows doubles them again, towards a day.
# One interactive pull at a time (the workbench, the lateral page's exposure and simulations; security review
# 2026-10-30): each holds up to PER_QUERY rows being parsed and a throwaway store, so a second click waits for the
# first instead of a second download running beside it.
INTERACTIVE_PULL = threading.Lock()


class OnDemandFailed(Exception):
    """The PCE could not answer part of the period; nothing was built from a partial read."""


class Superseded(Exception):
    """Nobody wants the period any more (the page that asked for it has asked for another since): reading stopped
    before the next piece, and the throwaway store is deleted."""


@dataclass(frozen=True)
class OnDemandResult:
    ctx: AppContext  # the caller's context with the throwaway store in place of the install's
    rows: int
    windows: int
    truncated: list[tuple[datetime, datetime, int]]
    earliest: datetime | None  # the first record the PCE returned: how far back it still keeps traffic
    capped_total: bool
    unread_from: datetime | None  # where reading the period itself stopped at ONDEMAND_MAX_ROWS
    read_from: datetime | None = None  # the row limit was reached before the days before this were read; None: all were


@dataclass
class _Pull:
    rows: int = 0
    windows: int = 0
    truncated: list[tuple[datetime, datetime, int]] = field(default_factory=list)
    earliest: datetime | None = None
    stopped_at: datetime | None = None  # the start of the first piece not read: the row limit was reached
    piece: timedelta = WINDOW  # the size the next day is read in
    reading: tuple[datetime, datetime] = (datetime.min.replace(tzinfo=UTC), datetime.min.replace(tzinfo=UTC))
    fit: timedelta | None = None  # the smallest halved window of the day being read that came back whole
    wanted: Callable[[], bool] = lambda: True  # asked before each piece is read from the PCE


def ondemand_dir(paths: InstallPaths) -> Path:
    return paths.data_dir / "ondemand"


def sweep_leftovers(paths: InstallPaths) -> int:
    """Delete the files a pull interrupted by a crash or a stop left behind; returns how many."""
    d = ondemand_dir(paths)
    if not d.is_dir():
        return 0
    n = 0
    for p in d.iterdir():
        if p.is_file():
            p.unlink(missing_ok=True)
            n += 1
    return n


def _seed(conn: sqlite3.Connection, install: Path) -> None:
    """What the reports read besides traffic, copied from the install's store before the pull (label sets
    first: the pulled flows add to them). Traffic, its baselines and events stay behind."""
    conn.execute("ATTACH DATABASE ? AS install", (str(install),))
    try:
        with transaction(conn):
            for copy in (labels.copy_from, workloads.copy_from, ransomware.copy_from, capabilities.copy_from,
                         analysis.copy_from, ip_lists.copy_from, policy_objects.copy_from):
                copy(conn, "install")
    finally:
        conn.execute("DETACH DATABASE install")


def _payload(spec: FilterSpec | None, a: datetime, b: datetime) -> dict[str, object]:
    b = asked_end(a, b)
    if spec is None:
        return traffic_payload(a, b, max_results=PER_QUERY, query_name=QUERY_NAME)
    # Ports and decisions go to the PCE; label conditions stay with the report's own SQL (no label hrefs here).
    payload, _ = to_pce_payload(spec.model_copy(update={"start": a, "end": b}), max_results=PER_QUERY,
                                query_name=QUERY_NAME, label_hrefs={})
    return payload


def _walk(ctx: AppContext, fdb: FlowDb, client: object, spec: FilterSpec | None, a: datetime, b: datetime,
          depth: int, state: _Pull, at: datetime) -> None:
    if state.stopped_at is not None:
        return
    if state.rows >= ONDEMAND_MAX_ROWS:
        state.stopped_at = a
        return
    if not state.wanted():
        raise Superseded
    state.reading = (a, b)
    result = run_traffic_query(client, _payload(spec, a, b),  # type: ignore[arg-type]
                               deadline=time.monotonic() + QUERY_DEADLINE_SECONDS)
    state.windows += 1
    if result.capped and depth < MAX_DEPTH and (b - a) > MIN_WINDOW:
        del result  # not held while the halves are read (12 levels deep that was 600,000 rows)
        mid = a + (b - a) / 2
        _walk(ctx, fdb, client, spec, a, mid, depth + 1, state, at)
        _walk(ctx, fdb, client, spec, mid, b, depth + 1, state, at)
        return
    capped = result.capped
    if not capped and depth:  # a piece found by halving (a first or last day shorter than a day found nothing)
        state.fit = (b - a) if state.fit is None else min(state.fit, b - a)
    records, _skipped = normalize_all(result.rows)
    del result
    if records:
        first = min(r.first_detected for r in records)
        state.earliest = first if state.earliest is None else min(state.earliest, first)
    with fdb.writing(fdb.generation) as conn, transaction(conn):
        upsert_flows(conn, records, origin=DataOrigin.INGEST, now=at)
        if capped:
            ingest_state.record_gap(conn, IngestSource.TRAFFIC, a, b, "truncated",
                                    f"{len(records)} rows returned at the per-query limit", at)
            state.truncated.append((a, b, len(records)))
    state.rows += len(records)


def _next_piece(piece: timedelta, fit: timedelta | None, rows: int) -> timedelta:
    """The size the next day is read in: what fit today when today had to be halved, double it after a day that
    read under half a query's rows."""
    if fit is not None and fit < piece:
        return fit
    if rows * 2 <= PER_QUERY:
        return min(piece * 2, WINDOW)
    return piece


def _read_day(ctx: AppContext, fdb: FlowDb, client: object, spec: FilterSpec | None, a: datetime, b: datetime,
              state: _Pull, at: datetime) -> None:
    """[a, b), within one UTC day: what the PCE keeps traffic by (collect/windows.py)."""
    state.fit, before = None, state.rows
    p = a
    while p < b and state.stopped_at is None:
        q = min(p + state.piece, b)
        _walk(ctx, fdb, client, spec, p, q, 0, state, at)
        p = q
    state.piece = _next_piece(state.piece, state.fit, state.rows - before)


def open_period(ctx: AppContext, *, start: datetime, end: datetime, spec: FilterSpec | None = None,
                now: datetime | None = None, about: datetime | None = None,
                wanted: Callable[[], bool] | None = None) -> tuple[OnDemandResult, Callable[[], None]]:
    """Read [start, end) from the PCE into a throwaway store; returns the result and the function that closes and
    deletes it (the workbench keeps one open across requests, services/workbench_store.py). Raises OnDemandFailed
    when the PCE could not answer a window; nothing is left behind then.
    about: where the period asked about starts, when `start` is earlier (the days before it are what it is compared
    with): [about, end) is read first, then the days before it, the latest first.
    wanted: asked before each piece is read from the PCE; once it says no, Superseded is raised and the store deleted
    (the workbench: the page asked for another period since). Reports and background work leave it out."""
    at = (now or datetime.now(UTC)).astimezone(UTC)
    settings = ctx.settings.current()
    d = ondemand_dir(ctx.paths)
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = d / f"{uuid.uuid4().hex}.sqlite"
    fdb = FlowDb(path)

    def close() -> None:
        fdb.close()
        for suffix in ("", "-wal", "-shm", "-journal"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)
    try:
        state = _Pull(wanted=wanted or (lambda: True))
        # from the UTC midnight at or before it: the same windows whatever is read first
        first = max(start, day_end(about) - timedelta(days=1)) if about is not None else start
        read_from: datetime | None = None
        unread_from: datetime | None = None
        # A tracked connection to the install's store, held while it is attached: a PCE switch's reset waits for
        # it before deleting the file. The store is migrated, and about this PCE, before anything is copied.
        with ctx.flows().connect() as install, fdb.writing(fdb.generation) as conn:
            require_same_pce(install, settings.pce)
            ensure_binding(conn, settings.pce, at)
            _seed(conn, ctx.flows().path)
        try:
            with ctx.pce_client(settings.pce) as client:
                cur = first
                while cur < end and state.stopped_at is None:
                    nxt = min(day_end(cur), end)
                    _read_day(ctx, fdb, client, spec, cur, nxt, state, at)
                    cur = nxt
                unread_from = state.stopped_at
                back = first
                while back > start and state.stopped_at is None:
                    before = max(day_end(back - timedelta(microseconds=1)) - timedelta(days=1), start)
                    _read_day(ctx, fdb, client, spec, before, back, state, at)
                    if state.stopped_at is None:  # a day read in part counts as unread: its records stay in the store
                        back = before
                read_from = back if back > start else None
        except PCE_FAILURES as exc:
            since, until = state.reading
            raise OnDemandFailed(f"the PCE could not answer {since.isoformat()} – {until.isoformat()}: {exc}") from exc
        # Of the days before what is asked about, the ones older than any record the PCE returned are not known to be
        # days without traffic: it may no longer keep them. They count as neither read nor empty (QUIET days aside).
        covered = read_from or start
        if about is not None and (state.earliest is None or state.earliest > covered + QUIET):
            covered = max(covered, first if state.earliest is None else min(first, day_end(state.earliest) - timedelta(days=1)))
        with fdb.writing(fdb.generation) as conn, transaction(conn):
            ingest_state.add_coverage(conn, IngestSource.TRAFFIC, covered, unread_from or end)
            for a, b in ((start, read_from), (unread_from, end)):
                if a is not None and b is not None:
                    ingest_state.record_gap(conn, IngestSource.TRAFFIC, a, b, "truncated",
                                            f"stopped at {ONDEMAND_MAX_ROWS} rows", at)
            refresh_rollups(conn, at, today_every=timedelta(0))
    except BaseException:
        close()
        raise
    return OnDemandResult(ctx=dataclasses.replace(ctx, flowdb=fdb, ondemand=True), rows=state.rows,
                          windows=state.windows, truncated=state.truncated, earliest=state.earliest,
                          capped_total=state.stopped_at is not None, unread_from=unread_from, read_from=read_from), close


@contextmanager
def pull_period(ctx: AppContext, *, start: datetime, end: datetime, spec: FilterSpec | None = None,
                now: datetime | None = None, about: datetime | None = None) -> Iterator[OnDemandResult]:
    """Read [start, end) from the PCE into a throwaway store and yield a context that reads it (open_period).
    Raises OnDemandFailed when the PCE could not answer a window."""
    result, close = open_period(ctx, start=start, end=end, spec=spec, now=now, about=about)
    try:
        yield result
    finally:
        close()
