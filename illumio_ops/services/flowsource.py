"""FlowSource: the one way the rest of the product reads flows (spec §6.3 point 3).

Every answer says where it came from. The store covers what live collection and backfill have
read (services.coverage); whatever part of the request lies outside that, or inside a recorded
failed / truncated window, is listed as a gap. Gaps are filled from the PCE only when the caller
asks (fill_gaps=True); rows read that way are paired, filtered and returned like stored ones, but
never written to the store.
"""
from __future__ import annotations

import json
import math
import sys
import time
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, NamedTuple, TypedDict

from loguru import logger
from pydantic import BaseModel, ConfigDict

from illumio_ops.domain.detectors import Obs
from illumio_ops.domain.echo import MIRROR_WINDOW, EchoRow, candidate, echoes
from illumio_ops.domain.filter import (
    PORT_KEY,
    FilterSpec,
    FlowCondition,
    PortProto,
    ip_list_hrefs,
    label_group_hrefs,
    matches,
    port_keys,
    port_matches,
    service_hrefs,
    sql_any,
    sql_functions,
    sql_port_pairs,
    to_pce_payload,
    to_sql,
)
from illumio_ops.domain.flows import (
    DENY_REASONS,
    FlowRecord,
    FlowShapeError,
    group_pairs,
    merge_sightings,
    normalize_flow,
    record_key,
    strictest,
)
from illumio_ops.domain.identity import endpoint_key
from illumio_ops.domain.lateral import AdminPortSet
from illumio_ops.domain.segment import (
    FIELD_COVERAGE_SQL,
    FlowSegment,
    compile_flow_ranking,
    user_key_sql,
)
from illumio_ops.domain.values import FlowDirection, IngestSource, PortClass
from illumio_ops.pce.async_query import run_traffic_query
from illumio_ops.pce.client import PceNotConfigured
from illumio_ops.services.collect.guard import require_same_pce
from illumio_ops.services.collect.mode import collects
from illumio_ops.services.collect.traffic import PCE_FAILURES
from illumio_ops.services.collect.windows import asked_end, day_end
from illumio_ops.services.context import AppContext
from illumio_ops.services.coverage import (
    Coverage,
    GapReason,
    merge_gaps,
    store_coverage,
)
from illumio_ops.settings.schema import PceSettings
from illumio_ops.store.flowdb import echo as echo_store
from illumio_ops.store.flowdb import ingest_state, ip_lists, policy_objects
from illumio_ops.store.flowdb.db import StaleGeneration, db_time
from illumio_ops.store.flowdb.flows import INCREMENT_PRIMARY_JOIN

__all__ = [
    "AggRow",
    "BaselineEdge",
    "BaselineEdges",
    "Coverage",
    "FieldCoverage",
    "FlowAggregate",
    "FlowQuery",
    "FlowRow",
    "GapReason",
    "IncrementTop",
    "IncrementTotals",
    "Observations",
    "UserPair",
    "aggregate_flows",
    "baseline_edges",
    "baseline_first_seen",
    "field_coverage",
    "increment_times",
    "increment_totals",
    "increments_watermark",
    "new_user_pairs",
    "observations",
    "query_flows",
]

Order = Literal["last_detected_desc", "connections_desc"]
# The one definition of a flow "with a decision" (UI redesign spec §9.2): the PCE reported it allowed, potentially
# blocked or blocked. 'unknown' is a flow it reported no decision for (on lab nearly all are VEN snapshots and flows
# between two addresses without a VEN). Every share a report prints is a share of the decided flows; a count that
# says "not blocked" counts NOT_BLOCKED. Only policy_decision is read: the daily rollups and the archive carry no
# state, and the stored modes are today's, not the flow's.
DECIDED = ("allowed", "potentially_blocked", "blocked")
NOT_BLOCKED = ("allowed", "potentially_blocked")
UNDECIDED = "unknown"
BLOCKED = "blocked"


def decision_sql(column: str, decisions: Sequence[str] = DECIDED) -> str:
    """`column` holds one of `decisions` (every decided one by default), as a SQL condition."""
    return f"{column} IN ({', '.join(repr(d) for d in decisions)})"
FILL_MAX_RESULTS = 200_000
# Records one query reads from the PCE over all its gaps, held in memory (~6 KB each once parsed).
FILL_BUDGET = 50_000
FILL_DEADLINE_SECONDS = 900


# Why the PCE did not allow a flow (domain/flows.py: DENY_REASONS), on a flows row `f`, as 1 or 0: a Deny Rule or an
# Override Deny decided it; or the reason is not known — the row was stored before 6.19.8 (NULL), or the PCE gave a
# value not known here. '' is the PCE giving none: no allow rule matched it.
_DENY_LIST = ", ".join(f"'{v}'" for v in DENY_REASONS)
DENY_REASON_SQL = f"COALESCE(f.boundary_decision IN ({_DENY_LIST}), 0)"
# a record stored before 6.19.8 (NULL): whether a Deny Rule decided it is not known. Any other value is what the PCE
# gave, and only the Deny Rule ones are said as such (an unknown one is not claimed as a Deny Rule).
UNSURE_REASON_SQL = "(f.boundary_decision IS NULL)"


class FlowRow(BaseModel):
    record_key: str
    conn_key: str
    direction: str
    src_ip: str
    dst_ip: str
    src_key: str
    dst_key: str
    src_href: str | None
    dst_href: str | None
    src_hostname: str | None
    dst_hostname: str | None
    src_managed: bool
    dst_managed: bool
    src_mode: str | None
    dst_mode: str | None
    src_labels: dict[str, str]
    dst_labels: dict[str, str]
    port: int | None
    proto: int
    initiator_process: str | None
    initiator_user: str | None
    service_process: str | None
    service_user: str | None
    windows_service: str | None
    transmission: str | None  # unicast / broadcast / multicast, as the PCE sent it
    policy_decision: str
    first_detected: datetime
    last_detected: datetime
    num_connections: int
    bytes_in: int | None
    bytes_out: int | None
    state: str | None
    origin: str  # ingest | backfill | pce (read live to fill a gap, not stored)


class FlowQuery(BaseModel):
    rows: list[FlowRow]
    coverage: Coverage
    limit_hit: bool


class AggRow(BaseModel):
    keys: list[str | int | None]       # one per grouping level
    display: list[str | None]          # what to show for each key (a host's name); None = the key itself
    managed: list[bool | None]         # per level; None for non-host dimensions and event groups
    value: int
    bytes_known: int | None            # rows behind a bytes value that had byte data


class FieldCoverage(BaseModel):
    """How many of the matching connections carry each optional field (spec §6.5.7: process and user
    are on few flows, bytes on fewer)."""
    total: int
    initiator_process: int
    initiator_user: int
    service_process: int
    service_user: int
    bytes: int


class FlowAggregate(BaseModel):
    rows: list[AggRow]
    coverage: Coverage
    field_coverage: FieldCoverage | None  # None when the caller skipped it
    limit_hit: bool


class UserPair(BaseModel):
    user: str
    dst_key: str
    port: int | None
    proto: int
    first_seen: datetime


_COLUMNS = ("record_key, conn_key, direction, src_ip, dst_ip, src_key, dst_key, src_href, dst_href, src_hostname, "
            "dst_hostname, src_managed, dst_managed, src_mode, dst_mode, src_label_set, dst_label_set, port, proto, "
            "initiator_process, initiator_user, service_process, service_user, windows_service, transmission, "
            "policy_decision, first_detected, last_detected, num_connections, bytes_in, bytes_out, state, origin")
_ORDER_SQL = {"last_detected_desc": "f.last_detected DESC, f.id DESC",
              "connections_desc": "f.num_connections DESC, f.last_detected DESC, f.id DESC"}


def _labels(conn: Any, set_ids: set[int]) -> dict[int, dict[str, str]]:
    if not set_ids:
        return {}
    out: dict[int, dict[str, str]] = {}
    marks = ",".join("?" * len(set_ids))
    for sid, key, value in conn.execute(
            f"SELECT set_id, key, value FROM label_set_members WHERE set_id IN ({marks})", sorted(set_ids)):
        out.setdefault(sid, {})[key] = value
    return out


def _row_from_store(r: Any, labels: dict[int, dict[str, str]]) -> FlowRow:
    d = dict(r)
    d["src_labels"] = labels.get(d.pop("src_label_set") or -1, {})
    d["dst_labels"] = labels.get(d.pop("dst_label_set") or -1, {})
    d["first_detected"] = datetime.fromisoformat(d["first_detected"])
    d["last_detected"] = datetime.fromisoformat(d["last_detected"])
    return FlowRow(**d)


def pair_row(primary: FlowRecord, partner: FlowRecord | None) -> FlowRow:
    """One connection's row from the records the PCE sent for it (one end, or both paired)."""
    return _row_from_pce(primary, partner)


def _row_from_pce(primary: FlowRecord, partner: FlowRecord | None) -> FlowRow:
    out = primary if primary.direction is FlowDirection.OUTBOUND else None
    inn = partner if partner is not None else (primary if primary.direction is FlowDirection.INBOUND else None)
    known_in = [v for v in (primary.bytes_in, partner.bytes_in if partner else None) if v is not None]
    known_out = [v for v in (primary.bytes_out, partner.bytes_out if partner else None) if v is not None]
    decision, _ = strictest((r.policy_decision, r.boundary_decision) for r in (primary, partner)
                            if r is not None and (r is primary or not r.ingest))
    return FlowRow(
        record_key=record_key(primary), conn_key=record_key(primary), direction=primary.direction.value,
        src_ip=primary.src_ip, dst_ip=primary.dst_ip,
        src_key=endpoint_key(primary.src_href, primary.src_ip), dst_key=endpoint_key(primary.dst_href, primary.dst_ip),
        src_href=primary.src_href, dst_href=primary.dst_href, src_hostname=primary.src_hostname,
        dst_hostname=primary.dst_hostname, src_managed=primary.src_managed, dst_managed=primary.dst_managed,
        src_mode=primary.src_mode, dst_mode=primary.dst_mode, src_labels=dict(primary.src_labels),
        dst_labels=dict(primary.dst_labels), port=primary.port, proto=primary.proto,
        initiator_process=out.own_process if out else None, initiator_user=out.own_user if out else None,
        service_process=inn.own_process if inn else None, service_user=inn.own_user if inn else None,
        windows_service=primary.windows_service, transmission=primary.transmission,
        policy_decision=decision,
        first_detected=primary.first_detected, last_detected=primary.last_detected,
        num_connections=primary.num_connections, bytes_in=max(known_in) if known_in else None,
        bytes_out=max(known_out) if known_out else None, state=primary.state, origin="pce",
    )


def _fetch(ctx: AppContext, pce: PceSettings, spec: FilterSpec,
           window: tuple[datetime, datetime], max_results: int) -> tuple[list[FlowRecord], bool]:
    """Read one gap window from the PCE with the pushable part of the filter: (records, capped).
    Raises a PCE failure for the caller to report."""
    sub = spec.model_copy(update={"start": window[0], "end": window[1]})
    payload, _ = to_pce_payload(sub, max_results=max_results, query_name="illumio-ops query", label_hrefs={})
    with ctx.pce_client(pce) as client:
        result = run_traffic_query(client, payload, deadline=time.monotonic() + FILL_DEADLINE_SECONDS)
    records = []
    for raw in result.rows:
        try:
            records.append(normalize_flow(raw))
        except FlowShapeError:
            continue
    return records, result.capped


_RECORD_COLUMNS = ("record_key, direction, src_ip, dst_ip, src_href, dst_href, src_hostname, dst_hostname, "
                   "src_managed, dst_managed, src_mode, dst_mode, src_label_set, dst_label_set, port, proto, "
                   "initiator_process, initiator_user, service_process, service_user, windows_service, "
                   "COALESCE(own_decision, policy_decision) AS policy_decision, first_detected, last_detected, "
                   "num_connections, own_bytes_in AS own_in, own_bytes_out AS own_out, "
                   "state, transmission, network_href, client_type, "
                   "CASE WHEN own_decision IS NULL THEN boundary_decision ELSE own_boundary END AS boundary_decision")


def _stored_records(conn: Any, tuples: set[tuple[str, str, int | None, int]]) -> dict[str, FlowRecord]:
    """The stored records of these (src, dst, port, proto) tuples, as the records they were stored from."""
    rows = []
    for src, dst, port, proto in sorted(tuples, key=str):
        rows += conn.execute(f"SELECT {_RECORD_COLUMNS} FROM flows WHERE src_ip = ? AND dst_ip = ? AND port IS ? "
                             "AND proto = ?", (src, dst, port, proto)).fetchall()
    labels = _labels(conn, {r[k] for r in rows for k in ("src_label_set", "dst_label_set") if r[k]})
    out: dict[str, FlowRecord] = {}
    for r in rows:
        outbound = r["direction"] == FlowDirection.OUTBOUND.value
        out[r["record_key"]] = FlowRecord(
            direction=FlowDirection(r["direction"]), src_ip=r["src_ip"], dst_ip=r["dst_ip"], src_href=r["src_href"],
            dst_href=r["dst_href"], src_hostname=r["src_hostname"], dst_hostname=r["dst_hostname"],
            src_managed=bool(r["src_managed"]), dst_managed=bool(r["dst_managed"]), src_mode=r["src_mode"],
            dst_mode=r["dst_mode"], src_labels=tuple(sorted(labels.get(r["src_label_set"] or -1, {}).items())),
            dst_labels=tuple(sorted(labels.get(r["dst_label_set"] or -1, {}).items())), port=r["port"],
            proto=r["proto"], own_process=r["initiator_process"] if outbound else r["service_process"],
            own_user=r["initiator_user"] if outbound else r["service_user"], windows_service=r["windows_service"],
            policy_decision=r["policy_decision"], first_detected=datetime.fromisoformat(r["first_detected"]),
            last_detected=datetime.fromisoformat(r["last_detected"]), num_connections=r["num_connections"],
            bytes_in=r["own_in"], bytes_out=r["own_out"], state=r["state"], transmission=r["transmission"],
            network_href=r["network_href"], client_type=r["client_type"], boundary_decision=r["boundary_decision"])
    return out


def _echo_row(key: object, r: FlowRecord) -> EchoRow:
    return EchoRow(key=key, src_ip=r.src_ip, dst_ip=r.dst_ip, port=r.port, proto=r.proto, ingest=r.ingest,
                   blocked=r.policy_decision == BLOCKED, first=r.first_detected, last=r.last_detected)


def record_echoes(conn: Any, records: dict[str, FlowRecord]) -> set[str]:
    """The record keys among `records` that are echoes, read against these records and the stored records between
    the same two addresses (either way: a VEN's record of the same port makes a candidate a copy) within the mirror
    window, as the store judges its own."""
    rows = {k: _echo_row(k, r) for k, r in records.items()}
    candidates = {k for k, row in rows.items() if candidate(row)}
    if not candidates:
        return set()
    # One read per two addresses and protocol, over the time all their candidates span: a busy pair has thousands of
    # candidates a day, and a read for each went over the pair's records every time (one week of rule usage on .106 had
    # not ended after 20 minutes). Records outside a candidate's own window change nothing: echoes() checks each
    # candidate's window itself.
    spans: dict[tuple[str, str, int], tuple[datetime, datetime]] = {}
    for k in candidates:
        r = records[k]
        pair = (min(r.src_ip, r.dst_ip), max(r.src_ip, r.dst_ip), r.proto)
        lo, hi = spans.get(pair, (r.first_detected, r.last_detected))
        spans[pair] = (min(lo, r.first_detected), max(hi, r.last_detected))
    stored: dict[int, EchoRow] = {}
    for (a, b, proto), (lo, hi) in sorted(spans.items()):
        for src, dst in {(a, b), (b, a)}:
            for s in conn.execute("SELECT id, record_key, src_ip, dst_ip, port, proto, ingest, policy_decision, "
                                  "first_detected, last_detected FROM flows WHERE src_ip = ? AND dst_ip = ? "
                                  "AND proto = ? AND last_detected >= ? AND first_detected <= ?",
                                  (src, dst, proto, db_time(lo - MIRROR_WINDOW), db_time(hi + MIRROR_WINDOW))):
                if s["record_key"] not in records:  # one read live as well is there as read
                    stored[s["id"]] = EchoRow(key=("stored", s["id"]), src_ip=s["src_ip"], dst_ip=s["dst_ip"],
                                              port=s["port"], proto=s["proto"], ingest=bool(s["ingest"]),
                                              blocked=s["policy_decision"] == BLOCKED,
                                              first=datetime.fromisoformat(s["first_detected"]),
                                              last=datetime.fromisoformat(s["last_detected"]))
    found = echoes([*rows.values(), *stored.values()], echo_store.recurrence(conn),
                   judge=lambda row: row.key in candidates)
    return {k for k in candidates if k in found}


def _live_rows(conn: Any, spec: FilterSpec, fetched: list[FlowRecord]) -> tuple[list[FlowRow], set[str]]:
    """Connections read live, built the way the store builds them: copies of one record are merged, the
    stored records of the same tuples join them (F7: a connection half stored, half only at the PCE is
    still one connection, with both ends' attributes), records are paired, a connection whose records are
    all stored is left to the store, and only then is the rest of the filter applied (process / user
    conditions name either end). Returns the rows and the stored record keys they supersede."""
    merged: dict[str, FlowRecord] = {}
    for r in fetched:
        k = record_key(r)
        merged[k] = merge_sightings(merged[k], r) if k in merged else r
    stored = _stored_records(conn, {(r.src_ip, r.dst_ip, r.port, r.proto) for r in merged.values()})
    for k, rec in stored.items():
        merged[k] = merge_sightings(rec, merged[k]) if k in merged else rec
    gone = record_echoes(conn, merged)  # an echo is no connection, read live or stored (domain/echo.py)
    merged = {k: r for k, r in merged.items() if k not in gone}
    # A tuple where the PCE brought a record the store lacks, or more about a stored one, is paired anew as a
    # whole: a new record can take a stored record's partner, and the pair it leaves must be rebuilt too
    # (P3 final review #3). A tuple with nothing new is left to the store.
    changed = {(r.src_ip, r.dst_ip, r.port, r.proto) for k, r in merged.items() if stored.get(k) != r}
    _, residual = to_pce_payload(spec, max_results=FILL_MAX_RESULTS, query_name="illumio-ops query", label_hrefs={})
    nets = ip_lists.networks(conn, ip_list_hrefs(residual))
    groups = policy_objects.label_groups(conn, label_group_hrefs(residual))
    ports = policy_objects.service_ports(conn, service_hrefs(residual))
    out: list[FlowRow] = []
    superseded: set[str] = set()
    # Every stored record of a tuple paired anew is superseded, an ingested copy group_pairs leaves out included.
    superseded |= {k for k, r in merged.items() if (r.src_ip, r.dst_ip, r.port, r.proto) in changed} & stored.keys()
    for primary, partner in group_pairs(list(merged.values())):
        if (primary.src_ip, primary.dst_ip, primary.port, primary.proto) not in changed:
            continue
        row = _row_from_pce(primary, partner)
        if matches(residual, row.model_dump(), ip_lists=nets, label_groups=groups, services=ports):
            out.append(row)
    return out, superseded


def _window_rows(conn: Any, spec: FilterSpec, order: Order, limit: int, now: datetime) -> list[Any]:
    """The stored rows a filter matches, the first `limit` in this order. A record belongs to every window it spans, and
    only its last sighting is indexed: a ten-minute window of three weeks ago was read up to now (.106: 5 seconds). The
    records last seen within a day of the window are read as such; the ones seen since span days, and have an index of
    their own (flow db 0026). Together they are every record of the window."""
    where, params = to_sql(spec)
    select = f"SELECT {_COLUMNS} FROM flows f WHERE {where}"
    tail = f"ORDER BY {_ORDER_SQL[order]} LIMIT ?"
    past = spec.end + timedelta(days=1)
    if past >= now:
        return list(conn.execute(f"{select} {tail}", [*params, limit]))
    at = db_time(past)
    # one statement: a record the collector refreshes between two reads would be in neither
    rows = conn.execute(
        f"SELECT * FROM ({select} AND f.last_detected > ? AND substr(f.last_detected, 1, 10) > "
        f"substr(f.first_detected, 1, 10) {tail}) UNION ALL SELECT * FROM ({select} AND f.last_detected <= ? {tail})",
        [*params, at, limit, *params, at, limit]).fetchall()
    by = ("num_connections", "last_detected") if order == "connections_desc" else ("last_detected",)
    return sorted(rows, key=lambda r: tuple(r[k] for k in by), reverse=True)[:limit]


def query_flows(ctx: AppContext, spec: FilterSpec, *, limit: int, order: Order,
                fill_gaps: bool = False, now: datetime | None = None) -> FlowQuery:
    """Raises StaleGeneration if the PCE was switched while the query ran (its parts would belong to two)."""
    at = (now or datetime.now(UTC)).astimezone(UTC)
    fdb = ctx.flows()
    gen = fdb.generation  # noted before the settings it goes with (FlowDb.generation)
    settings = ctx.settings.current()
    floor = ctx.traffic_floor(settings.collection.retention.flow_days, at)
    with fdb.connect() as conn:
        require_same_pce(conn, settings.pce)
        for name, fn in sql_functions().items():
            conn.create_function(name, -1, fn, deterministic=True)
        cov = store_coverage(conn, IngestSource.TRAFFIC, (spec.start, spec.end), floor=floor,
                             collected=ctx.ondemand or collects(settings, IngestSource.TRAFFIC))
        db_rows = _window_rows(conn, spec, order, limit + 1, at)
        labels = _labels(conn, {r[k] for r in db_rows for k in ("src_label_set", "dst_label_set") if r[k]})
        rows = [_row_from_store(r, labels) for r in db_rows]
    filled: list[tuple[datetime, datetime]] = []
    kept_gaps: list[tuple[datetime, datetime, str]] = []
    pce_rows: list[FlowRow] = []
    if fill_gaps:
        fetched: list[FlowRecord] = []
        budget = FILL_BUDGET
        for g in cov.gaps:  # no connection is held while the PCE answers (a PCE switch waits for them)
            if g[2] == "truncated" or budget <= 0:  # a capped window would cap again; a spent budget
                kept_gaps.append((g[0], g[1], "truncated"))  # leaves the rest unread, said so
                continue
            # One query per UTC day of the gap: a window touching two days comes back as one record per connection
            # holding both days' counts under the first day's key (collect/windows.py) — it would replace the
            # store's row of the first day and leave the second day's beside it, counted twice.
            records: list[FlowRecord] = []
            capped, cur = False, g[0]
            try:
                while cur < g[1] and budget - len(records) > 0:
                    nxt = min(day_end(cur), g[1])
                    part, part_capped = _fetch(ctx, settings.pce, spec, (cur, asked_end(cur, nxt)),
                                               min(budget - len(records), FILL_MAX_RESULTS))
                    records.extend(part)
                    capped = capped or part_capped
                    cur = nxt
            except (*PCE_FAILURES, PceNotConfigured) as exc:
                logger.warning("could not fill a gap from the PCE: {}", exc)
                kept_gaps.append((g[0], g[1], "ingest_failed"))
                continue
            capped = capped or cur < g[1]  # the budget ran out before the gap's last day
            fetched.extend(records)
            budget -= len(records)
            filled.append((g[0], g[1]))
            if capped:
                kept_gaps.append((g[0], g[1], "truncated"))
        with fdb.connect() as conn:
            pce_rows, superseded = _live_rows(conn, spec, fetched)
        rows = [r for r in rows if r.record_key not in superseded]
    else:
        kept_gaps = cov.gaps
    if fdb.generation != gen:
        raise StaleGeneration
    combined = rows + pce_rows
    if order == "last_detected_desc":
        combined.sort(key=lambda r: r.last_detected, reverse=True)
    else:
        combined.sort(key=lambda r: (r.num_connections, r.last_detected), reverse=True)
    used_store = bool(rows) or cov.covers_any
    source: Literal["store", "pce", "mixed"] = (
        "mixed" if filled and used_store else "pce" if filled else "store")
    kept_gaps = merge_gaps(kept_gaps)
    return FlowQuery(
        rows=combined[:limit], limit_hit=len(combined) > limit,
        coverage=Coverage(source=source, store_from=cov.store_from, store_to=cov.store_to,
                          gaps=kept_gaps, filled_from_pce=sorted(filled),
                          truncated=any(g[2] == "truncated" for g in kept_gaps)),
    )


WIDE_SHARE = 0.25  # of the stored time span: above it a window reads most rows, and a scan beats the index


def wide_window(conn: Any, spec: FilterSpec) -> bool:
    """The window covers most of what the store holds (to_sql's `wide`)."""
    lo, hi = conn.execute("SELECT MIN(last_detected), MAX(last_detected) FROM flows").fetchone()
    if lo is None:
        return False
    first, last = datetime.fromisoformat(lo), datetime.fromisoformat(hi)
    span = (last - first).total_seconds()
    overlap = (min(spec.end, last) - max(spec.start, first)).total_seconds()
    return overlap > 0 and (span <= 0 or overlap / span > WIDE_SHARE)


PORT_ROWS_MAX = 200_000  # records read one by one through ix_flows_port; past it a scan of the table is no slower


def port_index_pays(conn: Any, spec: FilterSpec) -> bool:
    """The filter names its ports and the store has few records on them (to_sql's `by_port`)."""
    keys = port_keys(spec)
    if not keys:
        return False
    n = conn.execute(f"SELECT COUNT(*) FROM (SELECT 1 FROM flows WHERE {PORT_KEY} IN ({','.join('?' * len(keys))}) "
                     "LIMIT ?)", (*keys, PORT_ROWS_MAX + 1)).fetchone()[0]
    return bool(n <= PORT_ROWS_MAX)


class ReadHints(TypedDict):
    wide: bool
    by_port: bool


def read_hints(conn: Any, spec: FilterSpec) -> ReadHints:
    """How to_sql should write the filter for what the store holds: the rows are the same, the time is not."""
    wide = wide_window(conn, spec)
    return {"wide": wide, "by_port": wide and port_index_pays(conn, spec)}


def _store_read(ctx: AppContext) -> tuple[Any, int, Any]:
    """(flow db, generation noted before the settings, settings) for a store-only read."""
    fdb = ctx.flows()
    gen = fdb.generation  # noted before the settings it goes with (FlowDb.generation)
    return fdb, gen, ctx.settings.current()


def _field_coverage(conn: Any, where: str, params: list[Any]) -> FieldCoverage:
    r = conn.execute(FIELD_COVERAGE_SQL.format(where=where), params).fetchone()
    return FieldCoverage(**dict(r))


def aggregate_flows(ctx: AppContext, seg: FlowSegment, *, now: datetime | None = None,
                    with_field_coverage: bool = True) -> FlowAggregate:
    """A segment's ranking, answered from the store only: what lies outside its coverage is listed as gaps
    (a ranking mixed with PCE rows could not be grouped the way the store groups connections). The field
    coverage is a second scan of the same rows; a caller that does not show it skips it."""
    at = (now or datetime.now(UTC)).astimezone(UTC)
    fdb, gen, settings = _store_read(ctx)
    floor = ctx.traffic_floor(settings.collection.retention.flow_days, at)
    with fdb.connect() as conn:
        require_same_pce(conn, settings.pce)
        for name, fn in sql_functions().items():
            conn.create_function(name, -1, fn, deterministic=True)
        cov = store_coverage(conn, IngestSource.TRAFFIC, (seg.filter.start, seg.filter.end), floor=floor,
                             collected=ctx.ondemand or collects(settings, IngestSource.TRAFFIC))
        hints = read_hints(conn, seg.filter)
        sql, params = compile_flow_ranking(seg, **hints)
        found = conn.execute(sql, params).fetchall()
        where, where_params = to_sql(seg.filter, **hints)
        fields = _field_coverage(conn, where, where_params) if with_field_coverage else None
    if fdb.generation != gen:
        raise StaleGeneration
    levels = len(seg.group_by)
    rows = [AggRow(keys=[r[f"k{i}"] for i in range(levels)], display=[r[f"d{i}"] for i in range(levels)],
                   managed=[None if r[f"m{i}"] is None else bool(r[f"m{i}"]) for i in range(levels)],
                   value=r["value"] or 0, bytes_known=r["bytes_known"]) for r in found]
    gaps = merge_gaps(cov.gaps)
    return FlowAggregate(
        rows=rows[:seg.limit], limit_hit=len(rows) > seg.limit, field_coverage=fields,
        coverage=Coverage(source="store", store_from=cov.store_from, store_to=cov.store_to, gaps=gaps,
                          filled_from_pce=[], truncated=any(g[2] == "truncated" for g in gaps)))


def field_coverage(ctx: AppContext, spec: FilterSpec) -> FieldCoverage:
    """The field coverage of the connections a filter matches in the store."""
    fdb, gen, settings = _store_read(ctx)
    with fdb.connect() as conn:
        require_same_pce(conn, settings.pce)
        for name, fn in sql_functions().items():
            conn.create_function(name, -1, fn, deterministic=True)
        where, params = to_sql(spec, **read_hints(conn, spec))
        fields = _field_coverage(conn, where, params)
    if fdb.generation != gen:
        raise StaleGeneration
    return fields


def _label_of(side: str) -> str:
    return (f"COALESCE((SELECT m.value FROM label_set_members m WHERE m.set_id = f.{side}_label_set "
            "AND m.key = ?), '')")


def _where_any(conn: Any, spec: FilterSpec | Sequence[FilterSpec]) -> tuple[str, list[Any]]:
    """The rows one filter matches, or any of several (one application's traffic in either direction: a flow
    both match is one row), as one SQL condition."""
    parts, params = [], []
    for s in [spec] if isinstance(spec, FilterSpec) else spec:
        w, p = to_sql(s, **read_hints(conn, s))
        parts.append(f"({w})")
        params += p
    return (f"({sql_any(parts)})" if parts else "()"), params


def group_for_findings(conn: Any, spec: FilterSpec | Sequence[FilterSpec], *, env_key: str, table: str) -> None:
    """The findings engine's one read of a period (services.reports.findings): the primary rows grouped by
    source, destination, service, decision, managed sides, app and environment labels and user (and whether the
    destination is outside the estate), into the TEMP table `table` on `conn` (a connection from reports.reads.reading, which holds the PCE guard).
    `decided` is 1 on the rows whose decision is one of DECIDED: the rules read that column, none spells the
    decisions out. Several specs: the rows any of them matches (one application's traffic in either direction)."""
    for name, fn in sql_functions().items():
        conn.create_function(name, -1, fn, deterministic=True)
    where, params = _where_any(conn, spec)
    conn.execute(f"DROP TABLE IF EXISTS temp.{table}")
    conn.execute(
        f"CREATE TEMP TABLE {table} AS SELECT f.src_key, f.dst_key, COALESCE(f.port, -1) AS port, f.proto, "
        f"f.policy_decision AS decision, {decision_sql('f.policy_decision')} AS decided, "
        "f.src_managed, f.dst_managed, "
        f"{_label_of('src')} AS src_app, {_label_of('src')} AS src_env, "
        f"{_label_of('dst')} AS dst_app, {_label_of('dst')} AS dst_env, "
        f"COALESCE({user_key_sql('f.initiator_user')}, '') AS user, "
        "COUNT(*) AS flows, SUM(f.num_connections) AS connections, "
        "SUM(COALESCE(f.bytes_in, 0) + COALESCE(f.bytes_out, 0)) AS bytes, "
        "SUM(f.bytes_in IS NOT NULL OR f.bytes_out IS NOT NULL) AS bytes_rows, "
        # a public address no workload holds (domain.netaddr.outside): one per dst_key
        "MAX(is_outside(f.dst_ip, f.dst_href)) AS dst_outside, "
        f"SUM({DENY_REASON_SQL}) AS deny_flows, SUM({UNSURE_REASON_SQL}) AS unsure_flows "
        f"FROM flows f WHERE {where} GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13",
        ["app", env_key, "app", env_key, *params])


class DecisionTotals(BaseModel):
    decision: str
    flows: int
    connections: int
    into_managed: int  # flows whose destination is a managed host: the one definition of inbound
    from_managed: int  # flows whose source is a managed host
    # Of these, the ones the PCE said a Deny Rule (or an Override Deny) decided (DENY_REASON_SQL), and the ones whose
    # reason is not known (UNSURE_REASON_SQL: stored before 6.19.8, or a value not known here).
    deny_flows: int = 0
    deny_connections: int = 0
    unsure_flows: int = 0
    unsure_connections: int = 0


def records_into_workloads(ctx: AppContext, start: datetime, end: datetime) -> int:
    """The stored records of [start, end) into a workload, every one of them (not only the primary rows, and with no
    filter): about what the PCE gives back for the window asked with All Workloads as the destination (lab .106,
    2026-12-03: 1,649 against the PCE's 1,657 over two hours, 7,845 against 7,860 over twelve). The readiness
    recompute sizes its pieces by it (services/analysis/predicted_block.py); a store holding none of the window
    (lightweight mode) says 0, and the PCE is asked as it was."""
    fdb, gen, settings = _store_read(ctx)
    with fdb.connect() as conn:
        require_same_pce(conn, settings.pce)
        n = conn.execute("SELECT COUNT(*) FROM flows WHERE last_detected >= ? AND first_detected < ? "
                         "AND dst_href IS NOT NULL", (db_time(start), db_time(end))).fetchone()[0]
    if fdb.generation != gen:
        raise StaleGeneration
    return int(n)


def sources_without_ven(conn: Any, keys: Collection[str], *, since: datetime, until: datetime) -> frozenset[str]:
    """Of these source workloads, the ones the flows of [since, until) show, and none of them with a VEN: the PCE's
    unmanaged workloads (the inventory holds the managed ones only)."""
    if not keys:
        return frozenset()
    return frozenset(str(r[0]) for r in conn.execute(
        "SELECT src_key FROM flows WHERE last_detected >= ? AND first_detected < ? AND src_key IN "
        "(SELECT value FROM json_each(?)) GROUP BY src_key HAVING COALESCE(MAX(src_managed), 0) = 0",
        (db_time(since), db_time(until), json.dumps(sorted(keys)))))


def connections_by_day(ctx: AppContext, spec: FilterSpec) -> dict[str, int]:
    """UTC day (of a record's last detection) -> connections, over the primary rows a filter matches: the same rows
    flow_totals counts, so the days add up to its connections."""
    fdb, gen, settings = _store_read(ctx)
    with fdb.connect() as conn:
        require_same_pce(conn, settings.pce)
        for name, fn in sql_functions().items():
            conn.create_function(name, -1, fn, deterministic=True)
        where, params = to_sql(spec, **read_hints(conn, spec))
        rows = conn.execute("SELECT substr(f.last_detected, 1, 10), SUM(f.num_connections) FROM flows f "
                            f"WHERE {where} GROUP BY 1 ORDER BY 1", params).fetchall()
    if fdb.generation != gen:
        raise StaleGeneration
    return {str(day): int(n or 0) for day, n in rows}


class Undecided(BaseModel):
    """The flows of a period the PCE reported no decision for, in two kinds told apart by the managed flags stored
    with each flow (what the PCE said of the two ends when the flow was collected): neither end had a VEN
    (unmanaged_*), or at least one had (managed_*). The two add up to flows / connections."""
    model_config = ConfigDict(frozen=True)
    flows: int = 0
    connections: int = 0
    unmanaged_flows: int = 0
    unmanaged_connections: int = 0
    managed_flows: int = 0
    managed_connections: int = 0

    def __add__(self, other: Undecided) -> Undecided:
        """Over two disjoint sets of flows (one app's inbound and outbound traffic)."""
        return Undecided(**{name: getattr(self, name) + getattr(other, name) for name in Undecided.model_fields})


class FlowTotals(BaseModel):
    """A period's totals over the primary rows a filter matches (flows = connection records). flows, connections,
    sources, destinations, from_unmanaged and to_unmanaged are what was seen, with or without a decision; the
    numbers a risk or a share is read from count the decided flows only (DECIDED), and `undecided` holds the rest."""
    flows: int
    connections: int
    sources: int
    destinations: int
    from_unmanaged: int
    to_unmanaged: int
    from_unmanaged_connections: int  # of the decided flows
    admin_open_connections: int  # on the given management ports: decided and not blocked (NOT_BLOCKED)
    by_decision: list[DecisionTotals]  # every decision the rows carry, 'unknown' among them, most flows first
    decided_flows: int
    decided_connections: int
    undecided: Undecided

    def decided(self) -> list[DecisionTotals]:
        """The decided flows as one row per decision, in DECIDED's order; a decision no flow carries is a row of
        zeros (a table of the three decisions always has its three rows)."""
        by = {d.decision: d for d in self.by_decision}
        return [by.get(name) or DecisionTotals(decision=name, flows=0, connections=0, into_managed=0, from_managed=0)
                for name in DECIDED]



def _ports_sql(ports: Collection[tuple[int, int | None]], alias: str = "f") -> tuple[str, list[Any]]:
    """(port, proto) pairs as one SQL condition; proto None matches the port on any protocol. No pairs: false."""
    if not ports:
        return "0", []
    return sql_port_pairs(ports, port_expr=f"{alias}.port", proto_expr=f"{alias}.proto")

# A record of one UTC day spans less than a day (one collected live may reach a little into the next). The PCE keeps
# older traffic by the week — lab 26.2 and SaaS 26.30, 2026-11-14: a day of the week before last, asked alone, came
# back as records running Monday to Sunday and holding the week's count — so a period read from the PCE counts those
# weeks whole, and says so (reports/generate.py ondemand_lines).
LONG_RECORD_DAYS = 2


def longest_record_days(ctx: AppContext, start: datetime, end: datetime) -> int:
    """The days the longest record overlapping [start, end) spans, rounded up (0: no record there)."""
    fdb, gen, settings = _store_read(ctx)
    with fdb.connect() as conn:
        require_same_pce(conn, settings.pce)
        r = conn.execute("SELECT MAX(julianday(last_detected) - julianday(first_detected)) FROM flows "
                         "WHERE last_detected >= ? AND first_detected < ?", (db_time(start), db_time(end))).fetchone()
    if fdb.generation != gen:
        raise StaleGeneration
    return math.ceil(r[0]) if r[0] else 0


def flow_totals(ctx: AppContext, spec: FilterSpec, *,
                admin_ports: Collection[tuple[int, int | None]] = ()) -> FlowTotals:
    fdb, gen, settings = _store_read(ctx)
    admin_sql, admin_params = _ports_sql(admin_ports)
    if admin_ports:
        admin_sql = f"{admin_sql} AND {decision_sql('f.policy_decision', NOT_BLOCKED)}"
    no_ven = f"f.policy_decision = '{UNDECIDED}' AND f.src_managed = 0 AND f.dst_managed = 0"
    with fdb.connect() as conn:
        require_same_pce(conn, settings.pce)
        for name, fn in sql_functions().items():
            conn.create_function(name, -1, fn, deterministic=True)
        where, params = to_sql(spec, **read_hints(conn, spec))
        decisions = [DecisionTotals(decision=r[0], flows=r[1], connections=r[2] or 0, into_managed=r[3] or 0,
                                    from_managed=r[4] or 0, deny_flows=r[5] or 0, deny_connections=r[6] or 0,
                                    unsure_flows=r[7] or 0, unsure_connections=r[8] or 0)
                     for r in conn.execute(
                         "SELECT f.policy_decision, COUNT(*), SUM(f.num_connections), SUM(f.dst_managed = 1), "
                         f"SUM(f.src_managed = 1), SUM({DENY_REASON_SQL}), "
                         f"SUM(CASE WHEN {DENY_REASON_SQL} THEN f.num_connections ELSE 0 END), "
                         f"SUM({UNSURE_REASON_SQL}), "
                         f"SUM(CASE WHEN {UNSURE_REASON_SQL} THEN f.num_connections ELSE 0 END) "
                         f"FROM flows f WHERE {where} GROUP BY 1 ORDER BY 2 DESC", params)]
        r = conn.execute("SELECT COUNT(DISTINCT f.src_key), COUNT(DISTINCT f.dst_key), SUM(f.src_managed = 0), "
                         "SUM(f.dst_managed = 0), "
                         f"SUM(CASE WHEN f.src_managed = 0 AND {decision_sql('f.policy_decision')} "
                         "THEN f.num_connections END), "
                         f"SUM(CASE WHEN {admin_sql} THEN f.num_connections END), "
                         f"SUM({no_ven}), SUM(CASE WHEN {no_ven} THEN f.num_connections END) "
                         f"FROM flows f WHERE {where}", [*admin_params, *params]).fetchone()
    if fdb.generation != gen:
        raise StaleGeneration
    decided = [d for d in decisions if d.decision in DECIDED]
    none = next((d for d in decisions if d.decision == UNDECIDED), None)
    flows, connections = (none.flows, none.connections) if none is not None else (0, 0)
    undecided = Undecided(flows=flows, connections=connections, unmanaged_flows=r[6] or 0,
                          unmanaged_connections=r[7] or 0, managed_flows=flows - (r[6] or 0),
                          managed_connections=connections - (r[7] or 0))
    return FlowTotals(flows=sum(d.flows for d in decisions), connections=sum(d.connections for d in decisions),
                      sources=r[0], destinations=r[1], from_unmanaged=r[2] or 0, to_unmanaged=r[3] or 0,
                      from_unmanaged_connections=r[4] or 0, admin_open_connections=r[5] or 0, by_decision=decisions,
                      decided_flows=sum(d.flows for d in decided),
                      decided_connections=sum(d.connections for d in decided), undecided=undecided)


class UndecidedEnd(BaseModel):
    """One source or destination of the flows without a decision."""
    key: str
    flows: int
    connections: int


class UndecidedKind(BaseModel):
    """The busiest ends of one kind of undecided flows (most connections first, at most `top`), and how many
    distinct ends there are."""
    sources: list[UndecidedEnd] = []
    sources_total: int = 0
    destinations: list[UndecidedEnd] = []
    destinations_total: int = 0


class UndecidedHost(BaseModel):
    """A host on a managed end of flows without a decision: the flows it is on (either end), and which end."""
    key: str
    flows: int
    connections: int
    as_source: bool
    as_destination: bool


class UndecidedBreakdown(BaseModel):
    """Who the flows without a decision are between (the monitor-only chapter of the flow reports)."""
    unmanaged: UndecidedKind = UndecidedKind()  # neither end had a VEN
    managed: UndecidedKind = UndecidedKind()  # at least one end had
    managed_hosts: list[UndecidedHost] = []  # most connections first, at most `hosts`
    managed_hosts_total: int = 0


_UNDECIDED = "rpt_undecided"  # the TEMP table undecided_breakdown groups the period's undecided flows into
# The two kinds, on that table: what the PCE said of the two ends when the flow was collected.
_NO_VEN = "src_managed = 0 AND dst_managed = 0"
_SOME_VEN = f"NOT ({_NO_VEN})"


def undecided_breakdown(ctx: AppContext, spec: FilterSpec | Sequence[FilterSpec], *, top: int = 10,
                        hosts: int = 200) -> UndecidedBreakdown:
    """Who the flows without a decision are between, over the rows flow_totals counts as `undecided` (several
    specs: the rows any of them matches, each once). One read of the period: the undecided rows are grouped by
    source, destination and managed flags into a TEMP table, and every list is a query on that.
    Only the managed flags stored with a flow are read. The modes stored beside them are not: they are the mode of
    the day the row was last written, not the flow's, so a caller shows the inventory's current mode instead."""
    fdb, gen, settings = _store_read(ctx)
    with fdb.connect() as conn:
        require_same_pce(conn, settings.pce)
        for name, fn in sql_functions().items():
            conn.create_function(name, -1, fn, deterministic=True)
        where, params = _where_any(conn, spec)
        conn.execute(f"DROP TABLE IF EXISTS temp.{_UNDECIDED}")
        conn.execute(
            f"CREATE TEMP TABLE {_UNDECIDED} AS SELECT f.src_key, f.dst_key, f.src_managed, f.dst_managed, "
            "COUNT(*) AS flows, COALESCE(SUM(f.num_connections), 0) AS connections FROM flows f "
            f"WHERE {where} AND f.policy_decision = '{UNDECIDED}' GROUP BY 1, 2, 3, 4", params)

        def ends(column: str, kind: str) -> tuple[list[UndecidedEnd], int]:
            rows = conn.execute(
                f"SELECT {column}, SUM(flows) AS f, SUM(connections) AS n FROM {_UNDECIDED} WHERE {kind} "
                f"GROUP BY {column} ORDER BY n DESC, f DESC, {column} LIMIT ?", (top,)).fetchall()
            total = conn.execute(f"SELECT COUNT(DISTINCT {column}) FROM {_UNDECIDED} WHERE {kind}").fetchone()[0]
            return [UndecidedEnd(key=k, flows=f, connections=n) for k, f, n in rows], total

        def kind_of(kind: str) -> UndecidedKind:
            sources, n_sources = ends("src_key", kind)
            destinations, n_destinations = ends("dst_key", kind)
            return UndecidedKind(sources=sources, sources_total=n_sources, destinations=destinations,
                                 destinations_total=n_destinations)
        unmanaged, managed = kind_of(_NO_VEN), kind_of(_SOME_VEN)
        # A host is listed once, with the flows it is on at either end; a flow from a host to itself is one flow.
        on_hosts = (f"SELECT src_key AS k, 1 AS s, (dst_managed = 1 AND dst_key = src_key) AS d, flows, connections "
                    f"FROM {_UNDECIDED} WHERE src_managed = 1 UNION ALL "
                    f"SELECT dst_key, 0, 1, flows, connections FROM {_UNDECIDED} WHERE dst_managed = 1 "
                    "AND NOT (src_managed = 1 AND src_key = dst_key)")
        found = conn.execute(f"SELECT k, SUM(s), SUM(d), SUM(flows) AS f, SUM(connections) AS n FROM ({on_hosts}) "
                             "GROUP BY k ORDER BY n DESC, f DESC, k LIMIT ?", (hosts,)).fetchall()
        n_hosts = conn.execute(f"SELECT COUNT(*) FROM (SELECT k FROM ({on_hosts}) GROUP BY k)").fetchone()[0]
        conn.execute(f"DROP TABLE IF EXISTS temp.{_UNDECIDED}")
    if fdb.generation != gen:
        raise StaleGeneration
    return UndecidedBreakdown(
        unmanaged=unmanaged, managed=managed, managed_hosts_total=n_hosts,
        managed_hosts=[UndecidedHost(key=k, flows=f, connections=n, as_source=bool(s), as_destination=bool(d))
                       for k, s, d, f, n in found])


class LabelMix(BaseModel):
    """How the period's flows sit against the labels (network inventory report)."""
    unlabeled_app_flows: int  # flows where a managed end has no app label
    same_env_connections: int
    cross_env_connections: int
    unknown_env_connections: int  # an end without an environment label
    unmanaged_into_apps: list[tuple[str | None, int, int]]  # (destination app, connections, sources), busiest first
    unmanaged_into_apps_total: int  # destination apps unmanaged sources reached


def label_mix(ctx: AppContext, spec: FilterSpec, *, app_key: str, env_key: str, top: int) -> LabelMix:
    fdb, gen, settings = _store_read(ctx)
    rows = (f"SELECT f.src_key, f.src_managed, f.dst_managed, f.num_connections, {_label_of('src')} AS sa, "
            f"{_label_of('src')} AS se, {_label_of('dst')} AS da, {_label_of('dst')} AS de FROM flows f WHERE {{where}}")
    with fdb.connect() as conn:
        require_same_pce(conn, settings.pce)
        for name, fn in sql_functions().items():
            conn.create_function(name, -1, fn, deterministic=True)
        where, params = to_sql(spec, **read_hints(conn, spec))
        sub = rows.format(where=where)
        keys = [app_key, env_key, app_key, env_key, *params]
        r = conn.execute(
            "SELECT SUM((src_managed = 1 AND sa = '') OR (dst_managed = 1 AND da = '')), "
            "SUM(CASE WHEN se != '' AND de != '' AND se = de THEN num_connections END), "
            "SUM(CASE WHEN se != '' AND de != '' AND se != de THEN num_connections END), "
            f"SUM(CASE WHEN se = '' OR de = '' THEN num_connections END) FROM ({sub})", keys).fetchone()
        into = conn.execute(f"SELECT NULLIF(da, ''), SUM(num_connections) AS n, COUNT(DISTINCT src_key) FROM ({sub}) "
                            "WHERE src_managed = 0 AND dst_managed = 1 GROUP BY da ORDER BY n DESC, da", keys).fetchall()
    if fdb.generation != gen:
        raise StaleGeneration
    return LabelMix(unlabeled_app_flows=r[0] or 0, same_env_connections=r[1] or 0, cross_env_connections=r[2] or 0,
                    unknown_env_connections=r[3] or 0, unmanaged_into_apps=[(a, n, s) for a, n, s in into[:top]],
                    unmanaged_into_apps_total=len(into))


def connections_by_app(ctx: AppContext, spec: FilterSpec, *, app_key: str) -> dict[str, int]:
    """Destination app label -> connections, over the rows flow_totals counts; a destination without the label is
    left out (an address outside, an unlabeled host: no app)."""
    fdb, gen, settings = _store_read(ctx)
    with fdb.connect() as conn:
        require_same_pce(conn, settings.pce)
        for name, fn in sql_functions().items():
            conn.create_function(name, -1, fn, deterministic=True)
        where, params = to_sql(spec, **read_hints(conn, spec))
        rows = conn.execute(f"SELECT {_label_of('dst')} AS app, SUM(f.num_connections) FROM flows f WHERE {where} "
                            "GROUP BY 1", [app_key, *params]).fetchall()
    if fdb.generation != gen:
        raise StaleGeneration
    return {str(app): int(n or 0) for app, n in rows if app}


class ProtoTotals(BaseModel):
    proto: int
    flows: int
    connections: int


class VolumeRow(BaseModel):
    src: str  # the flow's hostname, else its address
    dst: str
    port: int | None
    proto: int
    bytes: int
    connections: int
    seconds: float  # first to last detection
    mbps: float | None  # bytes over that span; None under a second


class TrafficVolume(BaseModel):
    """Protocols, and the byte-carrying flow records ranked by rate and by bytes per connection (traffic report)."""
    by_proto: list[ProtoTotals]  # most connections first
    with_bytes: int  # records that carry byte counts
    with_rate: int  # of those, records seen over at least a second
    max_mbps: float | None
    by_rate: list[VolumeRow]  # highest rate first, at most `top`
    multi_conn: int  # byte-carrying records of more than one connection
    by_per_conn: list[VolumeRow]  # most bytes per connection first, at most `top`
    by_app: list[tuple[str, str, int]]  # (source app, destination app, bytes) over byte-carrying records, '' = none
    app_pairs: int  # app pairs with byte data


_SPAN = "((julianday(f.last_detected) - julianday(f.first_detected)) * 86400.0)"
_HAS_BYTES = "(f.bytes_in IS NOT NULL OR f.bytes_out IS NOT NULL)"
_BYTES = "(COALESCE(f.bytes_in, 0) + COALESCE(f.bytes_out, 0))"


def traffic_volume(ctx: AppContext, spec: FilterSpec, *, top: int, app_key: str = "app") -> TrafficVolume:
    """Rates are averages over the time the PCE saw a flow record (first to last detection), so a lower bound of its
    peak: the PCE reports no transfer duration on these records."""
    fdb, gen, settings = _store_read(ctx)
    cols = (f"COALESCE(f.src_hostname, f.src_ip), COALESCE(f.dst_hostname, f.dst_ip), f.port, f.proto, {_BYTES}, "
            f"f.num_connections, {_SPAN}")
    with fdb.connect() as conn:
        require_same_pce(conn, settings.pce)
        for name, fn in sql_functions().items():
            conn.create_function(name, -1, fn, deterministic=True)
        where, params = to_sql(spec, **read_hints(conn, spec))
        protos = conn.execute(f"SELECT f.proto, COUNT(*), COALESCE(SUM(f.num_connections), 0) AS n FROM flows f "
                              f"WHERE {where} GROUP BY f.proto ORDER BY n DESC, f.proto", params).fetchall()
        counts = conn.execute(
            f"SELECT COUNT(*), SUM({_SPAN} >= 1), SUM(f.num_connections > 1), "
            f"MAX(CASE WHEN {_SPAN} >= 1 THEN {_BYTES} * 8.0 / {_SPAN} / 1000000 END) "
            f"FROM flows f WHERE {where} AND {_HAS_BYTES}", params).fetchone()
        by_rate = conn.execute(f"SELECT {cols} FROM flows f WHERE {where} AND {_HAS_BYTES} AND {_SPAN} >= 1 "
                               f"ORDER BY {_BYTES} * 1.0 / {_SPAN} DESC, f.id LIMIT ?", [*params, top]).fetchall()
        by_conn = conn.execute(f"SELECT {cols} FROM flows f WHERE {where} AND {_HAS_BYTES} AND f.num_connections > 1 "
                               f"ORDER BY {_BYTES} * 1.0 / f.num_connections DESC, f.id LIMIT ?",
                               [*params, top]).fetchall()
        apps = conn.execute(f"SELECT {_label_of('src')} AS sa, {_label_of('dst')} AS da, SUM({_BYTES}) AS b FROM flows f "
                            f"WHERE {where} AND {_HAS_BYTES} GROUP BY sa, da ORDER BY b DESC, sa, da",
                            [app_key, app_key, *params]).fetchall()
    if fdb.generation != gen:
        raise StaleGeneration

    def row(r: Any) -> VolumeRow:
        secs = float(r[6] or 0.0)
        return VolumeRow(src=r[0], dst=r[1], port=r[2], proto=r[3], bytes=r[4], connections=r[5], seconds=secs,
                         mbps=r[4] * 8 / secs / 1_000_000 if secs >= 1 else None)
    return TrafficVolume(by_proto=[ProtoTotals(proto=p, flows=f, connections=n) for p, f, n in protos],
                         with_bytes=counts[0] or 0, with_rate=counts[1] or 0, multi_conn=counts[2] or 0,
                         max_mbps=counts[3], by_rate=[row(r) for r in by_rate], by_per_conn=[row(r) for r in by_conn],
                         by_app=[(a, b, n) for a, b, n in apps[:top]], app_pairs=len(apps))


class LabelConflict(BaseModel):
    """A managed endpoint the period's flows show with more than one label combination."""
    key: str
    sets: list[dict[str, str]]  # every combination, {} for "no labels", ordered by their text
    connections: int


class LabelConflicts(BaseModel):
    rows: list[LabelConflict]  # most combinations first, at most `top`
    total: int  # endpoints with more than one combination


def label_conflicts(ctx: AppContext, spec: FilterSpec, *, top: int) -> LabelConflicts:
    """Managed endpoints (either side of a flow) whose flows in the period carried more than one label combination
    — relabelled during the period, or reported differently by the two ends. A flow without labels counts as one
    combination ("no labels")."""
    fdb, gen, settings = _store_read(ctx)
    with fdb.connect() as conn:
        require_same_pce(conn, settings.pce)
        for name, fn in sql_functions().items():
            conn.create_function(name, -1, fn, deterministic=True)
        where, params = to_sql(spec, **read_hints(conn, spec))
        ends = (f"SELECT f.src_key AS k, COALESCE(f.src_label_set, 0) AS ls, f.num_connections AS n FROM flows f "
                f"WHERE {where} AND f.src_managed = 1 UNION ALL "
                f"SELECT f.dst_key, COALESCE(f.dst_label_set, 0), f.num_connections FROM flows f "
                f"WHERE {where} AND f.dst_managed = 1")
        found = conn.execute(f"SELECT k, COUNT(DISTINCT ls) AS sets, GROUP_CONCAT(DISTINCT ls), SUM(n) FROM ({ends}) "
                             "GROUP BY k HAVING sets > 1 ORDER BY sets DESC, k", [*params, *params]).fetchall()
        kept = found[:top]
        ids = {int(i) for r in kept for i in str(r[2]).split(",")}
        members = _labels(conn, ids - {0})
    if fdb.generation != gen:
        raise StaleGeneration

    def text(labels: dict[str, str]) -> str:
        return ", ".join(f"{k}={v}" for k, v in sorted(labels.items()))
    rows = [LabelConflict(key=r[0], connections=r[3] or 0,
                          sets=sorted((members.get(int(i), {}) for i in str(r[2]).split(",")), key=text))
            for r in kept]
    return LabelConflicts(rows=rows, total=len(found))


class ReadinessRow(BaseModel):
    """Connections into one app (environment)'s managed hosts (the readiness report)."""
    app: str | None
    env: str | None
    connections: int
    unknown: int  # without a reported decision
    allowed: int
    same_app: int
    potentially_blocked: int
    remote: int  # on the remote-access ports, with a reported decision (DECIDED)
    remote_allowed: int


def readiness_rows(ctx: AppContext, spec: FilterSpec, *, app_key: str, env_key: str,
                   remote_ports: Collection[tuple[int, int | None]]) -> list[ReadinessRow]:
    """Per destination app and environment, the connections into its managed hosts: one pass. `remote` counts the
    remote-access connections the PCE gave a decision for: the share allowed among them is a share of decisions."""
    fdb, gen, settings = _store_read(ctx)
    remote_sql, remote_params = _ports_sql(remote_ports, "r")
    with fdb.connect() as conn:
        require_same_pce(conn, settings.pce)
        for name, fn in sql_functions().items():
            conn.create_function(name, -1, fn, deterministic=True)
        where, params = to_sql(spec, **read_hints(conn, spec))
        sub = (f"SELECT f.port, f.proto, f.policy_decision AS d, f.num_connections AS n, {_label_of('src')} AS sa, "
               f"{_label_of('dst')} AS da, {_label_of('dst')} AS de FROM flows f WHERE {where} AND f.dst_managed = 1")
        found = conn.execute(
            "SELECT NULLIF(da, ''), NULLIF(de, ''), SUM(n), SUM(CASE WHEN d = 'allowed' THEN n END), "
            "SUM(CASE WHEN d IS NULL OR d = 'unknown' THEN n END), "
            "SUM(CASE WHEN da != '' AND sa = da THEN n END), SUM(CASE WHEN d = 'potentially_blocked' THEN n END), "
            f"SUM(CASE WHEN {remote_sql} AND {decision_sql('d')} THEN n END), "
            f"SUM(CASE WHEN {remote_sql} AND d = 'allowed' THEN n END) "
            f"FROM ({sub}) r GROUP BY da, de",
            [*remote_params, *remote_params, app_key, app_key, env_key, *params]).fetchall()
    if fdb.generation != gen:
        raise StaleGeneration
    return [ReadinessRow(app=r[0], env=r[1], connections=r[2] or 0, allowed=r[3] or 0, unknown=r[4] or 0,
                         same_app=r[5] or 0, potentially_blocked=r[6] or 0, remote=r[7] or 0, remote_allowed=r[8] or 0)
            for r in found]

class UnruledLink(BaseModel):
    model_config = ConfigDict(frozen=True)
    src_app: str | None
    port: int | None
    proto: int
    connections: int


def unruled_inbound(ctx: AppContext, spec: FilterSpec, *, app_key: str, env_key: str,
                    top: int) -> dict[tuple[str | None, str | None], list[UnruledLink]]:
    """Per destination app and environment, the busiest inbound connections with no rule allowing them (reported
    potentially blocked: enforcement would block them), by source app and service: the rules to write first."""
    fdb, gen, settings = _store_read(ctx)
    with fdb.connect() as conn:
        require_same_pce(conn, settings.pce)
        for name, fn in sql_functions().items():
            conn.create_function(name, -1, fn, deterministic=True)
        where, params = to_sql(spec, **read_hints(conn, spec))
        sub = (f"SELECT f.port, f.proto, f.num_connections AS n, {_label_of('src')} AS sa, {_label_of('dst')} AS da, "
               f"{_label_of('dst')} AS de FROM flows f WHERE {where} AND f.dst_managed = 1 "
               "AND f.policy_decision = 'potentially_blocked'")
        found = conn.execute(
            "SELECT da, de, sa, port, proto, n FROM (SELECT NULLIF(da, '') AS da, NULLIF(de, '') AS de, "
            "NULLIF(sa, '') AS sa, port, proto, SUM(n) AS n, ROW_NUMBER() OVER (PARTITION BY da, de "
            "ORDER BY SUM(n) DESC, sa, port) AS rn FROM (" + sub + ") GROUP BY da, de, sa, port, proto) WHERE rn <= ?",
            [app_key, app_key, env_key, *params, top]).fetchall()
    if fdb.generation != gen:
        raise StaleGeneration
    out: dict[tuple[str | None, str | None], list[UnruledLink]] = {}
    for da, de, sa, port, proto, n in found:
        out.setdefault((da, de), []).append(UnruledLink(src_app=sa, port=port, proto=proto, connections=n or 0))
    return out


def new_user_pairs(ctx: AppContext, ports: Sequence[PortProto], *, since: datetime) -> list[UserPair]:
    """User x destination x port combinations first seen since `since` (spec §6.5.7, "new combinations
    against the baseline"). user_baseline holds only connections with a user (about a tenth of them on
    lab), so it is scanned whole."""
    fdb, gen, settings = _store_read(ctx)
    numbers = sorted({p.port for p in ports if p.port is not None})
    with fdb.connect() as conn:
        require_same_pce(conn, settings.pce)
        sql = "SELECT initiator_user, dst_key, port, proto, first_seen FROM user_baseline WHERE first_seen >= ?"
        params: list[Any] = [db_time(since)]
        if numbers:
            sql += f" AND port IN ({','.join('?' * len(numbers))})"
            params += numbers
        found = conn.execute(sql + " ORDER BY first_seen, initiator_user", params).fetchall()
    if fdb.generation != gen:
        raise StaleGeneration
    out = []
    for r in found:
        port = None if r["port"] == -1 else r["port"]
        if ports and not any(port_matches(p, port, r["proto"]) for p in ports):
            continue
        out.append(UserPair(user=r["initiator_user"], dst_key=r["dst_key"], port=port, proto=r["proto"],
                            first_seen=datetime.fromisoformat(r["first_seen"])))
    return out



@dataclass(frozen=True, slots=True)  # hundreds of thousands at 1,000 workloads (P3 Task 15 scale)
class BaselineEdge:
    src_key: str
    dst_key: str
    port: int
    proto: int
    decision: str | None  # the reported decision of the newest observation; None before flow db 0002


class BaselineEdges(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    edges: list[BaselineEdge]
    baseline_from: datetime | None  # where the traffic coverage begins
    collected: bool


def baseline_edges(ctx: AppContext, ports: AdminPortSet, *, since: datetime,
                   classes: Collection[PortClass] | None = None, until: datetime | None = None) -> BaselineEdges:
    """The management-port connections seen since `since`, from the connection baseline (kept for the
    baseline period in every collection mode). Reads by port through ix_baseline_port_src; the protocol and
    the time are checked here. `until`: only the connections first seen by then (the graph as it was computed)."""
    fdb, gen, settings = _store_read(ctx)
    collected = ctx.ondemand or collects(settings, IngestSource.TRAFFIC)
    numbers = sorted({e.port for e in ports.entries if classes is None or e.category in classes})
    if not collected or not numbers:
        return BaselineEdges(edges=[], baseline_from=None, collected=collected)
    stamp = db_time(since)
    with fdb.connect() as conn:
        require_same_pce(conn, settings.pce)
        # Rows are turned into edges as they are read, never all held at once.
        cur = conn.execute(
            "SELECT src_key, dst_key, port, proto, last_decision FROM connection_baseline "
            f"WHERE port IN ({','.join('?' * len(numbers))}) AND last_seen >= ?"
            + ("" if until is None else " AND first_seen <= ?"),
            [*numbers, stamp, *([] if until is None else [db_time(until)])])
        # Host keys repeat on every row of a host: one string per host, not one per row.
        edges = [BaselineEdge(src_key=sys.intern(src), dst_key=sys.intern(dst), port=port, proto=proto,
                              decision=decision)
                 for src, dst, port, proto, decision in cur if ports.matches(port, proto, classes)]
        ranges = ingest_state.coverage(conn, IngestSource.TRAFFIC)
    if fdb.generation != gen:
        raise StaleGeneration
    return BaselineEdges(edges=edges, baseline_from=ranges[0][0] if ranges else None, collected=True)


class Observations(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    rows: list[Obs]
    coverage: Coverage


_OBS_COLUMNS = ("src_key, dst_key, src_href, dst_href, src_ip, dst_ip, src_hostname, dst_hostname, port, proto, "
                "policy_decision, first_detected, last_detected, num_connections, initiator_user, initiator_process, "
                "src_label_set, dst_label_set, src_managed, origin")


def observations(ctx: AppContext, spec: FilterSpec, *, now: datetime | None = None) -> Observations:
    """The connections a filter matches in the store, as slim rows for the detectors. No row limit: the
    caller bounds the time window and the ports."""
    at = (now or datetime.now(UTC)).astimezone(UTC)
    fdb, gen, settings = _store_read(ctx)
    floor = ctx.traffic_floor(settings.collection.retention.flow_days, at)
    with fdb.connect() as conn:
        require_same_pce(conn, settings.pce)
        for name, fn in sql_functions().items():
            conn.create_function(name, -1, fn, deterministic=True)
        cov = store_coverage(conn, IngestSource.TRAFFIC, (spec.start, spec.end), floor=floor,
                             collected=ctx.ondemand or collects(settings, IngestSource.TRAFFIC))
        where, params = to_sql(spec, **read_hints(conn, spec))
        found = conn.execute(f"SELECT {_OBS_COLUMNS} FROM flows f WHERE {where}", params).fetchall()
        labels = _labels(conn, {r[k] for r in found for k in ("src_label_set", "dst_label_set") if r[k]})
    if fdb.generation != gen:
        raise StaleGeneration
    rows = [Obs(src_key=r["src_key"], dst_key=r["dst_key"], src_href=r["src_href"], dst_href=r["dst_href"],
                src_ip=r["src_ip"], dst_ip=r["dst_ip"], src_hostname=r["src_hostname"], dst_hostname=r["dst_hostname"],
                port=r["port"], proto=r["proto"], decision=r["policy_decision"],
                first=datetime.fromisoformat(r["first_detected"]), last=datetime.fromisoformat(r["last_detected"]),
                num_connections=r["num_connections"], initiator_user=r["initiator_user"],
                initiator_process=r["initiator_process"], src_labels=labels.get(r["src_label_set"] or -1, {}),
                dst_labels=labels.get(r["dst_label_set"] or -1, {}), src_managed=bool(r["src_managed"]),
                origin=r["origin"]) for r in found]
    gaps = merge_gaps(cov.gaps)
    return Observations(rows=rows, coverage=Coverage(
        source="store", store_from=cov.store_from, store_to=cov.store_to, gaps=gaps, filled_from_pce=[],
        truncated=any(g[2] == "truncated" for g in gaps)))


def baseline_first_seen(ctx: AppContext,
                        tuples: Collection[tuple[str, str, int, int]]) -> dict[tuple[str, str, int, int], datetime]:
    """When the baseline first saw each (src_key, dst_key, port or -1, proto), by primary key."""
    fdb, gen, settings = _store_read(ctx)
    keys = sorted(set(tuples))
    out: dict[tuple[str, str, int, int], datetime] = {}
    with fdb.connect() as conn:
        require_same_pce(conn, settings.pce)
        for i in range(0, len(keys), 200):
            chunk = keys[i:i + 200]
            marks = ",".join("(?, ?, ?, ?)" for _ in chunk)
            for r in conn.execute("SELECT src_key, dst_key, port, proto, first_seen FROM connection_baseline "
                                  f"WHERE (src_key, dst_key, port, proto) IN (VALUES {marks})",
                                  [v for k in chunk for v in k]):
                out[(r[0], r[1], r[2], r[3])] = datetime.fromisoformat(r[4])
    if fdb.generation != gen:
        raise StaleGeneration
    return out


@dataclass(frozen=True)
class TrafficSummary:
    sources: int | None  # None: traffic was not watched over the whole period, so "nobody" cannot be said
    last_seen: datetime | None
    decisions: frozenset[str]


FRESH = timedelta(hours=1)  # how far behind now the newest traffic coverage may end and still count as current


def service_traffic(ctx: AppContext, targets: Collection[tuple[str, int, int]], *, since: datetime,
                    now: datetime) -> dict[tuple[str, int, int], TrafficSummary]:
    """Recent traffic to each (destination key, port, proto), from the connection baseline (read by port
    through ix_baseline_port_src). A target nobody reached since `since` has sources 0 — only when traffic was
    collected over that whole period; otherwise every target's sources are None (P3 final review #4)."""
    fdb, gen, settings = _store_read(ctx)
    wanted = set(targets)
    numbers = sorted({port for _, port, _ in wanted})
    unknown = {t: TrafficSummary(sources=None, last_seen=None, decisions=frozenset()) for t in wanted}
    if not numbers or not (ctx.ondemand or collects(settings, IngestSource.TRAFFIC)):
        return unknown
    out = {t: TrafficSummary(sources=0, last_seen=None, decisions=frozenset()) for t in wanted}
    stamp = db_time(since)
    acc: dict[tuple[str, int, int], tuple[set[str], str | None, set[str]]] = {}
    with fdb.connect() as conn:
        require_same_pce(conn, settings.pce)
        # Watched without a hole from `since` up to about now, and no read in that stretch failed or was cut
        # short: only then does "nobody connected" hold.
        ranges = ingest_state.coverage(conn, IngestSource.TRAFFIC)
        if not ranges or ranges[-1][0] > since or ranges[-1][1] < now - FRESH or any(
                g.window_end > since for g in ingest_state.open_gaps(conn, IngestSource.TRAFFIC)):
            return unknown
        for r in conn.execute("SELECT src_key, dst_key, port, proto, last_seen, last_decision FROM connection_baseline "
                              f"WHERE port IN ({','.join('?' * len(numbers))})", numbers):
            key = (r["dst_key"], r["port"], r["proto"])
            if key not in wanted or r["last_seen"] < stamp:
                continue
            srcs, last, decisions = acc.setdefault(key, (set(), None, set()))
            srcs.add(r["src_key"])
            if r["last_decision"]:
                decisions.add(r["last_decision"])
            acc[key] = (srcs, max(last or "", r["last_seen"]), decisions)
    if fdb.generation != gen:
        raise StaleGeneration
    for key, (srcs, last, decisions) in acc.items():
        out[key] = TrafficSummary(sources=len(srcs), last_seen=datetime.fromisoformat(last) if last else None,
                                  decisions=frozenset(decisions))
    return out


# ── flow increments (alert thresholds, spec §6.6 F12) ────────────────────────

class IncrementTop(BaseModel):
    src: str
    dst: str
    port: int | None
    proto: int
    connections: int
    mbps: float | None
    src_key: str | None = None  # the hosts' keys: an alert lists them as hosts to open
    dst_key: str | None = None


class IncrementTotals(BaseModel):
    """Growth observed within (start, end] on the connections a condition matches. Late growth (the daily
    re-read, a catch-up) is left out: counted at the moment it arrives it would look like a burst."""
    connections: int
    bytes: int | None        # None: no growth in the window carried byte data
    bytes_rows: int
    rows: int
    new_rows: int            # observed after new_after: whether anything arrived since the last evaluation
    max_mbps: float | None   # bytes over the flow time they span — a lower bound
    top: list[IncrementTop]
    coverage: Coverage


TOP_INCREMENTS = 10
# The connections whose growth was observed in a window were active shortly before it; this much flow time is
# allowed on either side so the join never drops one, while observed_at does the real windowing.
_FLOW_SLACK_BEFORE = timedelta(hours=24)
_FLOW_SLACK_AFTER = timedelta(hours=1)


def _mbps(bytes_: int | None, seconds: float) -> float | None:
    return None if bytes_ is None else bytes_ * 8 / max(seconds, 1.0) / 1_000_000


def increment_totals(ctx: AppContext, cond: FlowCondition, *, start: datetime, end: datetime, new_after: datetime,
                     rank_by: Literal["connections", "mbps"], now: datetime | None = None) -> IncrementTotals:
    at = (now or datetime.now(UTC)).astimezone(UTC)
    fdb, gen, settings = _store_read(ctx)
    floor = ctx.traffic_floor(settings.collection.retention.flow_days, at)
    where, params = to_sql(cond.within(start - _FLOW_SLACK_BEFORE, end + _FLOW_SLACK_AFTER))
    with fdb.connect() as conn:
        require_same_pce(conn, settings.pce)
        for name, fn in sql_functions().items():
            conn.create_function(name, -1, fn, deterministic=True)
        cov = store_coverage(conn, IngestSource.TRAFFIC, (start, end), floor=floor,
                             collected=ctx.ondemand or collects(settings, IngestSource.TRAFFIC))
        rows = conn.execute(
            "SELECT i.connections, i.bytes, i.seconds, i.observed_at, f.src_key, f.dst_key, f.src_hostname, "
            "f.dst_hostname, f.port, f.proto FROM flow_increments i "
            # The record measured may have paired since: the connection's current primary row gives its dimensions.
            f"{INCREMENT_PRIMARY_JOIN} "
            f"WHERE i.late = 0 AND i.observed_at > ? AND i.observed_at <= ? AND {where}",
            [db_time(start), db_time(end), *params]).fetchall()
    if fdb.generation != gen:
        raise StaleGeneration
    with_bytes = [r for r in rows if r["bytes"] is not None]
    rates = [(r, _mbps(r["bytes"], r["seconds"])) for r in rows]
    key = (lambda pair: (pair[1] or 0.0)) if rank_by == "mbps" else (lambda pair: pair[0]["connections"])
    top = [IncrementTop(src=r["src_hostname"] or r["src_key"], dst=r["dst_hostname"] or r["dst_key"], port=r["port"],
                        proto=r["proto"], connections=r["connections"], mbps=rate, src_key=r["src_key"],
                        dst_key=r["dst_key"])
           for r, rate in sorted(rates, key=key, reverse=True)[:TOP_INCREMENTS]]
    stamp = db_time(new_after)
    gaps = merge_gaps(cov.gaps)
    return IncrementTotals(
        connections=sum(r["connections"] for r in rows),
        bytes=sum(r["bytes"] for r in with_bytes) if with_bytes else None, bytes_rows=len(with_bytes),
        rows=len(rows), new_rows=sum(1 for r in rows if r["observed_at"] > stamp),
        max_mbps=max((rate for _, rate in rates if rate is not None), default=None), top=top,
        coverage=Coverage(source="store", store_from=cov.store_from, store_to=cov.store_to, gaps=gaps,
                          filled_from_pce=[], truncated=any(g[2] == "truncated" for g in gaps)))


def increments_watermark(ctx: AppContext) -> datetime | None:
    """When growth was last recorded (an alert evaluation's first run starts here, not at history)."""
    fdb, _gen, settings = _store_read(ctx)
    with fdb.connect() as conn:
        require_same_pce(conn, settings.pce)
        value = conn.execute("SELECT MAX(observed_at) FROM flow_increments").fetchone()[0]
    return datetime.fromisoformat(value) if value else None


def increment_times(ctx: AppContext, *, start: datetime, end: datetime) -> list[datetime]:
    """When growth was recorded within (start, end] — the moments a live evaluation ran (rule preview)."""
    fdb, _gen, settings = _store_read(ctx)
    with fdb.connect() as conn:
        require_same_pce(conn, settings.pce)
        found = conn.execute("SELECT DISTINCT observed_at FROM flow_increments WHERE late = 0 AND observed_at > ? "
                             "AND observed_at <= ? ORDER BY observed_at", (db_time(start), db_time(end))).fetchall()
    return [datetime.fromisoformat(r[0]) for r in found]


def workload_at(ctx: AppContext, ip: str) -> str | None:
    """The workload the flows saw with this address (the inventory keeps no addresses): the first row is enough."""
    with ctx.flows().connect() as conn:
        row = conn.execute("SELECT src_key FROM flows WHERE src_ip = ? AND src_key LIKE '/orgs/%' UNION ALL "
                           "SELECT dst_key FROM flows WHERE dst_ip = ? AND dst_key LIKE '/orgs/%' LIMIT 1",
                           (ip, ip)).fetchone()
    return str(row[0]) if row else None


def host_addresses(ctx: AppContext, hrefs: set[str]) -> dict[str, str]:
    """What the flows called each workload href, else an address it was seen with: how to show a host the
    inventory does not hold (a Kubernetes, container or deleted workload)."""
    out: dict[str, str] = {}
    if not hrefs:
        return out
    with ctx.flows().connect() as conn:
        for h in sorted(hrefs):
            # one lookup, stopping at the first row (src_key / dst_key carry no index): a host's flows are named
            # alike, so the first row's name, else its address (final review: a name-first scan cost two full scans
            # for a host the flows never named)
            row = conn.execute("SELECT dst_hostname, dst_ip FROM flows WHERE dst_key = ? UNION ALL "
                               "SELECT src_hostname, src_ip FROM flows WHERE src_key = ? LIMIT 1", (h, h)).fetchone()
            if row:
                out[h] = row[0] or row[1]
    return out


REMOVED_KEYS_CHUNK = 400  # keys per query: under SQLite's oldest bind-variable limit (999) with both columns


class Trace(NamedTuple):
    """What the latest flow record called a Workload the inventory does not hold."""
    hostname: str | None
    address: str
    managed: bool
    name_held: bool  # a Workload the inventory holds now has this hostname (a host paired again: ca, game on .106)


def uninventoried_traces(ctx: AppContext, hrefs: Iterable[str], ranges: Sequence[tuple[datetime, datetime]]
                         ) -> dict[str, Trace]:
    """href -> Trace of the latest flow record in `ranges` that names each Workload href the
    inventory does not hold, at whichever end it was. The inventory holds managed Workloads only, so such an href is
    a managed Workload since removed (managed in the record), or an unmanaged Workload: an object an operator made
    in the PCE for a device with no VEN (wg, Fortigate on .106, still in the PCE 2026-12-09) — not removed. Hrefs
    the inventory holds, and those no record in `ranges` names, are not in the result. The period bounds each
    lookup by its last-detected index; the hrefs are the few a report names."""
    from illumio_ops.store.flowdb import workloads as workloads_store
    wanted = {h for h in hrefs if "/workloads/" in h}
    if not wanted or not ranges:
        return {}
    period_sql = " OR ".join("(last_detected >= ? AND last_detected < ?)" for _ in ranges)
    period_params = [db_time(a) for pair in ranges for a in pair]
    newest: dict[str, tuple[str, int, str | None, str, bool]] = {}
    with ctx.flows().connect() as conn:
        inventory = workloads_store.all_workloads(conn)
        missing = sorted(wanted - {w.href for w in inventory})
        held = {n.casefold() for w in inventory for n in (w.hostname, w.name) if n}
        for i in range(0, len(missing), REMOVED_KEYS_CHUNK):
            chunk = missing[i:i + REMOVED_KEYS_CHUNK]
            marks = ",".join("?" * len(chunk))
            rows = conn.execute(
                "SELECT id, last_detected, src_key, src_hostname, src_ip, src_managed, "
                "dst_key, dst_hostname, dst_ip, dst_managed "
                f"FROM flows WHERE ({period_sql}) AND (src_key IN ({marks}) OR dst_key IN ({marks}))",
                (*period_params, *chunk, *chunk))
            keys = set(chunk)
            for row in rows:
                for end in ("src", "dst"):
                    key = str(row[f"{end}_key"])
                    if key in keys:
                        candidate = (str(row["last_detected"]), int(row["id"]), row[f"{end}_hostname"],
                                     str(row[f"{end}_ip"]), bool(row[f"{end}_managed"]))
                        if key not in newest or candidate[:2] > newest[key][:2]:
                            newest[key] = candidate
    return {key: Trace(hostname, address, managed, hostname is not None and hostname.casefold() in held)
            for key, (_, _, hostname, address, managed) in newest.items()}


RECENT_WALK = timedelta(days=7)


def latest_host_managed(ctx: AppContext, hrefs: set[str]) -> dict[str, bool]:
    """Whether each workload href has a VEN, by what is known last: the inventory's flag, else the latest stored flow's.
    IP keys are addresses, not workloads. No index is on the keys (each would be one more write per stored record), so
    the recent days are walked from the newest and the walk ends once every host was met; what the week does not name
    costs one read of the table, for all of them together (one each took 31 of the host page's 34 seconds on .106)."""
    from illumio_ops.store.flowdb import workloads as workloads_store
    if not hrefs:
        return {}
    keys = "src_key, src_managed, dst_key, dst_managed"
    with ctx.flows().connect() as conn:
        out = {w.href: bool(w.managed) for w in workloads_store.all_workloads(conn) if w.href in hrefs}
        left = hrefs - out.keys()
        newest = conn.execute("SELECT MAX(last_detected) FROM flows").fetchone()[0] if left else None
        if newest is None:
            return out
        since = db_time(datetime.fromisoformat(newest) - RECENT_WALK)

        def meet(rows: Iterable[Any]) -> None:
            for src, src_managed, dst, dst_managed in rows:
                for key, managed in ((src, src_managed), (dst, dst_managed)):
                    if key in left:
                        out[key] = bool(managed)
                        left.discard(key)
                if not left:
                    return
        names = json.dumps(sorted(left))
        named = "(src_key IN (SELECT value FROM json_each(?)) OR dst_key IN (SELECT value FROM json_each(?)))"
        meet(conn.execute(f"SELECT {keys} FROM flows INDEXED BY ix_flows_last WHERE last_detected >= ? AND {named} "
                          "ORDER BY last_detected DESC, id DESC", (since, names, names)))
        if left:
            names = json.dumps(sorted(left))
            meet(conn.execute(f"SELECT {keys} FROM flows WHERE +last_detected < ? AND {named} "
                              "ORDER BY last_detected DESC, id DESC", (since, names, names)))
    return out
