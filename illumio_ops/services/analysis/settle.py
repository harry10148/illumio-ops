"""Whether a detection's connections are connections (store flowdb 0024). Flow ingest (a firewall's NetFlow through
Flowlink) reports a connection's reply half as a connection of its own, its ends swapped; the store tells it from the
other half (domain/echo.py) — once that half is stored, a cycle or two later. Until 6.21.0 the detectors' findings
went straight to the rules: on lab .106 28 of a week's 62 medium alerts were such reply halves (Fortigate "starting"
port 32681 on a node that was reading Fortigate's port 443), each flagged an echo within 10 minutes of its alert.

So a detection about one connection waits: it is let through at once when a VEN reported the connection (a VEN knows
its direction), else after SETTLE; when by then its records are all echoes it is withdrawn, with any alert raised for
it. A detection about many connections (a fan-out, a surge) is let through at once: no single record decides it."""
from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Literal

from illumio_ops.domain.values import DetectorKind
from illumio_ops.services.context import AppContext
from illumio_ops.store import alerts as alert_store
from illumio_ops.store.flowdb import analysis
from illumio_ops.store.flowdb.db import db_time, transaction
from illumio_ops.store.flowdb.echo import reporters_between

# The detectors whose finding is one source → destination, named in this order after the fingerprint's prefix.
ONE_CONNECTION = frozenset({DetectorKind.NEW_ADMIN_CONNECTION, DetectorKind.NEW_PAIR_PORT,
                            DetectorKind.DIRECTION_REVERSAL, DetectorKind.CROSS_ENV, DetectorKind.NON_ADMIN_GROUP,
                            DetectorKind.AUTH_TO_NON_DC})
# How long a detection only flow ingest supports waits: lab .106, 2026-12-14..21, the last run to still see one that
# turned out an echo was 10 minutes after the first (28 of 28); two 5-minute cycles, and one to spare.
SETTLE = timedelta(minutes=15)
BATCH = 1_000  # of the detections kept from before 6.21.0, judged once more, per run

State = Literal["ven", "ingested", "echo", "none"]


def connection_state(conn: sqlite3.Connection, row: sqlite3.Row) -> State:
    """What the stored records of a one-connection detection are now: a VEN's among them, flow ingest's only, echoes
    only, or none (no longer kept, or a detection stored without its ends' addresses)."""
    parts = str(row["fingerprint"]).split("|")
    ports: set[tuple[int, int | None]]
    if len(parts) > 3 and parts[3].isdigit():
        ports = {(int(parts[3]), int(parts[4]) if len(parts) > 4 else None)}
    else:  # several ports in one finding, TCP and UDP perhaps: its evidence names each
        ports = {(p["port"], p["proto"]) for p in json.loads(row["segment_json"])["filter"].get("ports") or ()}
    ends = json.loads(row["ends_json"]) if row["ends_json"] else []
    sources = {ip for role, _, ip in ends if role == "s" and ip}
    targets = {ip for role, _, ip in ends if role == "t" and ip}
    seen: set[State] = set()
    for src in sorted(sources):
        for dst in sorted(targets):
            for echo, ingested in reporters_between(conn, src, dst, ports, row["first_seen"], row["last_seen"]):
                seen.add("echo" if echo else "ingested" if ingested else "ven")
    return "ven" if "ven" in seen else "ingested" if "ingested" in seen else "echo" if seen else "none"


def judge(conn: sqlite3.Connection, at: datetime) -> int:
    """Judge the detections still waiting, in the caller's transaction: a run's own detections and the ones it lets
    through are seen by the rules together, or an evaluation in between would pass over the latter. Returns how many
    were withdrawn. The first runs after an upgrade also judge those already kept."""
    withdrawn = 0
    for row in analysis.unsettled(conn, limit=BATCH):
        if DetectorKind(row["detector"]) not in ONE_CONNECTION:
            analysis.let_through(conn, row["id"], at=at, for_good=True)
            continue
        waited = str(row["created_at"]) <= db_time(at - SETTLE)
        state = connection_state(conn, row)
        if state == "echo" and waited:
            analysis.withdraw(conn, row["id"], at=at)
            withdrawn += 1
        elif state == "ven" or waited:
            analysis.let_through(conn, row["id"], at=at, for_good=waited)
    return withdrawn


def tell_alerts(ctx: AppContext, *, generation: int, now: datetime) -> None:
    """Withdraw the alerts raised for withdrawn detections. They are another database: a detection stays untold until
    its alerts are marked, so a run stopped in between is made up for by the next."""
    fdb = ctx.flows()
    with fdb.connect() as conn:
        gone = analysis.withdrawn_untold(conn)
    if not gone:
        return
    pce = ctx.settings.current().pce
    with ctx.db() as conn:
        alert_store.withdraw_alerts(conn, gone, now, pce_url=pce.url, org_id=pce.org_id)
    with fdb.writing(generation) as conn:
        analysis.alerts_told(conn, [i for i, _ in gone])


def settle(ctx: AppContext, *, generation: int, now: datetime | None = None) -> int:
    """judge and tell_alerts, for a run that found nothing to detect in."""
    at = (now or datetime.now(UTC)).astimezone(UTC)
    with ctx.flows().writing(generation) as conn, transaction(conn):
        withdrawn = judge(conn, analysis.next_stamp(conn, at))
    tell_alerts(ctx, generation=generation, now=at)
    return withdrawn
