"""Writes to flows, flow_rollup_daily, the baselines (connection, user, account × source, process) and
the hourly activity of sources and destinations.

One PCE record is one row. When both ends of a connection report it (spec §6.6 F11), the two
rows share conn_key, exactly one is primary (the outbound one when present), and each row is
completed with the other side's process / user; the primary also carries the larger byte counts.
Counting connections means counting primary rows, so a two-sided connection counts once.
An echo (domain/echo.py: a record mirroring another with its ends swapped) is never primary: a connection
of echoes only has none, and counts nowhere.
"""
from __future__ import annotations

import sqlite3
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from illumio_ops.domain.anomaly import is_public
from illumio_ops.domain.echo import MIRROR_WINDOW
from illumio_ops.domain.flows import (
    INGEST_CLIENT,
    FlowRecord,
    connections,
    record_key,
    strictest,
)
from illumio_ops.domain.identity import account_key, endpoint_key
from illumio_ops.domain.netaddr import outside
from illumio_ops.domain.values import (
    DIRECTORY_PORTS,
    DYNAMIC_PORTS_FROM,
    DataOrigin,
    FlowDirection,
)
from illumio_ops.store.flowdb import archive
from illumio_ops.store.flowdb import echo as echo_store
from illumio_ops.store.flowdb.db import db_day, db_time, transaction
from illumio_ops.store.flowdb.labels import label_set_id

NO_PORT = -1  # rollup and baseline keys cannot be NULL


@dataclass(frozen=True)
class UpsertStats:
    inserted: int
    refreshed: int
    paired: int
    days_touched: frozenset[str]
    unchanged: int = 0  # re-pulled exactly as stored: nothing written


def _max_bytes(column: str) -> str:
    # A NULL (no byte data) never replaces a known count; a smaller re-pull never shrinks it.
    return f"{column} = CASE WHEN ? IS NULL THEN {column} WHEN {column} IS NULL THEN ? ELSE MAX({column}, ?) END"


_REFRESH = (
    "UPDATE flows SET "
    "last_detected = MAX(last_detected, ?), "
    "num_connections = MAX(num_connections, ?), "
    f"{_max_bytes('bytes_in')}, {_max_bytes('bytes_out')}, "
    f"{_max_bytes('own_bytes_in')}, {_max_bytes('own_bytes_out')}, "
    "state = CASE WHEN ? > last_detected THEN ? ELSE state END, "
    "initiator_process = CASE WHEN direction = 'outbound' THEN COALESCE(initiator_process, ?) "
    "ELSE initiator_process END, "
    "initiator_user = CASE WHEN direction = 'outbound' THEN COALESCE(initiator_user, ?) ELSE initiator_user END, "
    "service_process = CASE WHEN direction = 'inbound' THEN COALESCE(service_process, ?) ELSE service_process END, "
    "service_user = CASE WHEN direction = 'inbound' THEN COALESCE(service_user, ?) ELSE service_user END, "
    "origin = CASE WHEN origin = 'ingest' THEN 'ingest' ELSE ? END, "
    "ingested_at = CASE WHEN ? = 'ingest' THEN ? ELSE ingested_at END, "
    "own_boundary = CASE WHEN own_decision IS NULL THEN NULL ELSE COALESCE(own_boundary, ?) END, "
    "client_type = COALESCE(client_type, ?), "  # once said, kept: one record has one reporter
    "boundary_decision = COALESCE(boundary_decision, ?) "  # a row stored before 6.19.8 learns it when pulled again
    "WHERE id = ?"
)

_INSERT = (
    "INSERT INTO flows (record_key, conn_key, is_primary, direction, src_ip, dst_ip, src_key, dst_key, "
    "src_href, dst_href, src_hostname, dst_hostname, src_managed, dst_managed, src_mode, dst_mode, "
    "src_label_set, dst_label_set, port, proto, initiator_process, initiator_user, service_process, "
    "service_user, windows_service, policy_decision, first_detected, last_detected, num_connections, "
    "bytes_in, bytes_out, own_bytes_in, own_bytes_out, state, transmission, network_href, origin, ingested_at, "
    "client_type, ingest, boundary_decision, counted_connections, counted_bytes) "  # a new record: no growth yet
    "VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
    "?, ?, ?, 0, 0)"
)

# Whether flow ingest reported a row (domain/flows.py: ingested), for a row whose client_type or own process changed.
INGEST_SQL = (f"CASE WHEN client_type IS NOT NULL THEN client_type = '{INGEST_CLIENT}' ELSE state = 'snapshot' "
              "AND policy_decision = 'unknown' AND (CASE WHEN direction = 'outbound' THEN initiator_process "
              "ELSE service_process END) IS NULL END")


def _insert(conn: sqlite3.Connection, r: FlowRecord, key: str, conn_key: str, origin: DataOrigin, stamp: str) -> None:
    outbound = r.direction is FlowDirection.OUTBOUND
    conn.execute(_INSERT, (
        key, conn_key, r.direction.value, r.src_ip, r.dst_ip,
        endpoint_key(r.src_href, r.src_ip), endpoint_key(r.dst_href, r.dst_ip),
        r.src_href, r.dst_href, r.src_hostname, r.dst_hostname, int(r.src_managed), int(r.dst_managed),
        r.src_mode, r.dst_mode, label_set_id(conn, r.src_labels), label_set_id(conn, r.dst_labels),
        r.port, r.proto,
        r.own_process if outbound else None, r.own_user if outbound else None,
        None if outbound else r.own_process, None if outbound else r.own_user,
        r.windows_service, r.policy_decision, db_time(r.first_detected), db_time(r.last_detected),
        r.num_connections, r.bytes_in, r.bytes_out, r.bytes_in, r.bytes_out, r.state, r.transmission, r.network_href,
        origin.value, stamp, r.client_type, int(r.ingest), r.boundary_decision,
    ))


def _refresh(conn: sqlite3.Connection, row_id: int, r: FlowRecord, origin: DataOrigin, stamp: str) -> None:
    last = db_time(r.last_detected)
    conn.execute(_REFRESH, (
        last, r.num_connections,
        r.bytes_in, r.bytes_in, r.bytes_in, r.bytes_out, r.bytes_out, r.bytes_out,
        r.bytes_in, r.bytes_in, r.bytes_in, r.bytes_out, r.bytes_out, r.bytes_out,
        last, r.state,
        r.own_process, r.own_user, r.own_process, r.own_user,
        origin.value, origin.value, stamp, r.boundary_decision, r.client_type, r.boundary_decision, row_id,
    ))
    conn.execute(f"UPDATE flows SET ingest = {INGEST_SQL} WHERE id = ?", (row_id,))


# The record's own counts (a primary row's bytes_* are its connection's).
_STORED = ("SELECT id, conn_key, direction, last_detected, num_connections, own_bytes_in AS bytes_in, "
           "own_bytes_out AS bytes_out, initiator_process, "
           "initiator_user, service_process, service_user, origin, counted_connections, client_type, ingest, "
           "boundary_decision FROM flows "
           "WHERE record_key = ?")

# A VEN's record replacing an ingested one stored under the same key (domain/flows.py: merge_sightings): it is taken
# as it came. What was recorded as counted stays: the growth after it is measured from there.
_OVERWRITE = (
    "UPDATE flows SET src_key = ?, dst_key = ?, src_href = ?, dst_href = ?, src_hostname = ?, dst_hostname = ?, "
    "src_managed = ?, dst_managed = ?, src_mode = ?, dst_mode = ?, src_label_set = ?, dst_label_set = ?, "
    "initiator_process = CASE WHEN direction = 'outbound' THEN ? ELSE initiator_process END, "
    "initiator_user = CASE WHEN direction = 'outbound' THEN ? ELSE initiator_user END, "
    "service_process = CASE WHEN direction = 'inbound' THEN ? ELSE service_process END, "
    "service_user = CASE WHEN direction = 'inbound' THEN ? ELSE service_user END, "
    "windows_service = ?, policy_decision = ?, last_detected = ?, num_connections = ?, bytes_in = ?, bytes_out = ?, "
    "own_bytes_in = ?, own_bytes_out = ?, state = ?, transmission = ?, network_href = ?, client_type = ?, ingest = 0, "
    "boundary_decision = ?, own_decision = NULL, own_boundary = NULL, "
    "origin = CASE WHEN origin = 'ingest' THEN 'ingest' ELSE ? END, "
    "ingested_at = CASE WHEN ? = 'ingest' THEN ? ELSE ingested_at END WHERE id = ?")


def _overwrite(conn: sqlite3.Connection, row_id: int, r: FlowRecord, origin: DataOrigin, stamp: str) -> None:
    conn.execute(_OVERWRITE, (
        endpoint_key(r.src_href, r.src_ip), endpoint_key(r.dst_href, r.dst_ip), r.src_href, r.dst_href,
        r.src_hostname, r.dst_hostname, int(r.src_managed), int(r.dst_managed), r.src_mode, r.dst_mode,
        label_set_id(conn, r.src_labels), label_set_id(conn, r.dst_labels),
        r.own_process, r.own_user, r.own_process, r.own_user, r.windows_service, r.policy_decision,
        db_time(r.last_detected), r.num_connections, r.bytes_in, r.bytes_out, r.bytes_in, r.bytes_out, r.state,
        r.transmission, r.network_href, r.client_type, r.boundary_decision, origin.value, origin.value, stamp,
        row_id,
    ))


def _adds_nothing(old: sqlite3.Row, r: FlowRecord, origin: DataOrigin) -> bool:
    """Whether _refresh would leave the stored row as it is (ingested_at aside, which nothing reads)."""
    def more_bytes(new: int | None, have: int | None) -> bool:
        return new is not None and (have is None or new > have)
    side = "initiator" if old["direction"] == FlowDirection.OUTBOUND.value else "service"
    return (db_time(r.last_detected) <= old["last_detected"]
            and r.num_connections <= old["num_connections"]
            and not more_bytes(r.bytes_in, old["bytes_in"]) and not more_bytes(r.bytes_out, old["bytes_out"])
            and not (r.own_process and old[f"{side}_process"] is None)
            and not (r.own_user and old[f"{side}_user"] is None)
            and not (r.client_type and old["client_type"] is None)
            and not (r.boundary_decision is not None and old["boundary_decision"] is None)
            and (old["origin"] == DataOrigin.INGEST.value or old["origin"] == origin.value))


def _first(values: list[str | None]) -> str | None:
    return next((v for v in values if v), None)


def _merge_connection(conn: sqlite3.Connection, conn_key: str) -> None:
    """Pick the primary row of one connection (a VEN's record over an ingested copy) and complete each row with
    the other side's attributes (a lone row has nothing from the other side). The primary row's bytes are the largest
    own count among the connection's records, and its decision the stricter its VENs reported, recomputed every time: a record re-paired into another
    connection takes its bytes along (F10). Every other row shows its own count."""
    rows = conn.execute(
        "SELECT id, direction, initiator_process, initiator_user, service_process, service_user, "
        "bytes_in, bytes_out, own_bytes_in, own_bytes_out, echo, ingest, policy_decision, boundary_decision, "
        "own_decision, own_boundary FROM flows WHERE conn_key = ? ORDER BY id",
        (conn_key,)).fetchall()
    if not rows:
        return
    outs = [row for row in rows if row["direction"] == FlowDirection.OUTBOUND.value]
    ins = [row for row in rows if row["direction"] == FlowDirection.INBOUND.value]
    # A VEN's record before an ingested copy (connections()), then outbound before inbound.
    live = sorted((row for row in outs + ins if not row["echo"]), key=lambda row: row["ingest"])
    primary = live[0] if live else None
    conn.execute("UPDATE flows SET is_primary = CASE WHEN id = ? THEN 1 ELSE 0 END WHERE conn_key = ?",
                 (primary["id"] if primary else None, conn_key))
    conn.execute("UPDATE flows SET initiator_process = ?, initiator_user = ? WHERE conn_key = ? AND direction = ?",
                 (_first([o["initiator_process"] for o in outs]), _first([o["initiator_user"] for o in outs]),
                  conn_key, FlowDirection.INBOUND.value))
    conn.execute("UPDATE flows SET service_process = ?, service_user = ? WHERE conn_key = ? AND direction = ?",
                 (_first([i["service_process"] for i in ins]), _first([i["service_user"] for i in ins]),
                  conn_key, FlowDirection.OUTBOUND.value))
    own = {row["id"]: (_own(row, "in"), _own(row, "out")) for row in rows}
    basis = [own[row["id"]] for row in ([row for row in rows if not row["ingest"]] or rows)]
    known_in = [v[0] for v in basis if v[0] is not None]  # a VEN's counts, when it reported the connection
    known_out = [v[1] for v in basis if v[1] is not None]
    total = (max(known_in) if known_in else None, max(known_out) if known_out else None)
    for row in rows:
        want = total if primary is not None and row["id"] == primary["id"] else own[row["id"]]
        if (row["bytes_in"], row["bytes_out"]) != want:
            conn.execute("UPDATE flows SET bytes_in = ?, bytes_out = ? WHERE id = ?", (*want, row["id"]))
    said = {row["id"]: ((row["policy_decision"], row["boundary_decision"]) if row["own_decision"] is None
                        else (row["own_decision"], row["own_boundary"])) for row in rows}
    ends = [r for r in live if not r["ingest"]] or live[:1]
    for row in rows:
        want_decision = (strictest([said[r["id"]] for r in ends]) if primary is not None and row["id"] == primary["id"]
                         else said[row["id"]])
        if (row["policy_decision"], row["boundary_decision"]) != want_decision:
            conn.execute("UPDATE flows SET policy_decision = ?, boundary_decision = ?, own_decision = ?, "
                         "own_boundary = ? WHERE id = ?", (*want_decision, *said[row["id"]], row["id"]))


def _own(row: sqlite3.Row, side: str) -> int | None:
    """A row's own byte count; None = the record carried no byte data (flow db 0002 filled every older row)."""
    value: int | None = row[f"own_bytes_{side}"]
    return value


def _repair_tuple(conn: sqlite3.Connection, tup: tuple[str, str, int | None, int],
                  written: set[str]) -> tuple[set[str], int]:
    """Re-decide which records of one (src, dst, port, proto) are the same connection.

    Deterministic whatever order the records arrived in: the records in (first_detected, record_key) order go to
    domain/flows.py's connections() (a VEN's records pair, an ingested record joins the connection a VEN reported as
    its copy, the ingested records left pair among themselves). Everything else stands alone — when it is unclear,
    count separately (spec §6.5.7). Returns (the connections that changed — those holding a record written in this
    batch, and both sides of every record that moved — and the pairs formed). Connections of the tuple that did not
    change are left alone: the tuple recurs daily, and touching them would mark every past day's rollup and archive
    as changed."""
    rows = conn.execute(
        "SELECT id, record_key, conn_key, direction, first_detected, last_detected, ingest FROM flows "
        "WHERE src_ip = ? AND dst_ip = ? AND port IS ? AND proto = ? ORDER BY first_detected, record_key", tup,
    ).fetchall()
    want = {r["id"]: str(r["record_key"]) for r in rows}
    pairs = 0
    for primary, partner, copies in connections(
            rows, outbound=lambda r: r["direction"] == FlowDirection.OUTBOUND.value,
            span=lambda r: (datetime.fromisoformat(r["first_detected"]), datetime.fromisoformat(r["last_detected"])),
            ingest=lambda r: bool(r["ingest"])):
        for other in ([partner] if partner is not None else []) + copies:
            want[other["id"]] = str(primary["record_key"])
        pairs += partner is not None
    keys: set[str] = set()
    for r in rows:
        if r["conn_key"] != want[r["id"]]:
            conn.execute("UPDATE flows SET conn_key = ? WHERE id = ?", (want[r["id"]], r["id"]))
            keys |= {str(r["conn_key"]), want[r["id"]]}
        elif r["record_key"] in written:
            keys.add(want[r["id"]])
    return keys, pairs


# "+is_primary" keeps the planner on ix_flows_conn: left to itself it picks ix_flows_primary_last
# and walks every primary row, making each cycle slower as the store grows (test_query_plans).
PRIMARY_OF_CONNECTION = ("SELECT src_key, dst_key, port, proto, first_detected, last_detected, initiator_user, "
                         "initiator_process, policy_decision FROM flows WHERE conn_key = ? AND +is_primary = 1")


# From an increment to its connection's current primary row (pairing may have moved it since the measure). The
# record measured nearly always still is that row: reaching it by rowid spares a conn_key lookup per increment,
# 14 s against 1.3 s cold for a peak hour on 8.3M rows (test_query_plans).
INCREMENT_PRIMARY_JOIN = ("JOIN flows r ON r.record_key = i.record_key "
                          "JOIN flows f ON f.id = CASE WHEN r.is_primary = 1 THEN r.id ELSE "
                          "(SELECT p.id FROM flows p WHERE p.conn_key = r.conn_key AND +p.is_primary = 1) END")

_BASELINE_HAS = "SELECT 1 FROM connection_baseline WHERE src_key = ? AND dst_key = ? AND port = ? AND proto = ?"
_LOG_FIELDS = ("SELECT src_key, dst_key, proto, policy_decision, first_detected, src_ip, dst_ip, src_hostname, "
               "dst_hostname, src_label_set, dst_label_set FROM flows WHERE conn_key = ? AND +is_primary = 1")
_LOG_NEW = ("INSERT INTO new_connection_log (src_key, dst_key, port, proto, decision, first_seen, src_ip, dst_ip, "
            "src_hostname, dst_hostname, src_label_set, dst_label_set, public, recorded_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)")
NEW_CONNECTION_LOG_KEEP = timedelta(days=14)


def _outside(key: str, ip: str | None) -> bool:
    return outside(ip, None if key.startswith("ip:") else key)


def _update_baselines(conn: sqlite3.Connection, conn_key: str, *, log_new: bool = False,
                      stamp: str = "") -> sqlite3.Row | None:
    """Fold the connection's primary row into the baselines; returns that row (None: the connection is gone).
    log_new: a connection the baseline did not hold (on a service port) is written to new_connection_log."""
    row: sqlite3.Row | None = conn.execute(PRIMARY_OF_CONNECTION, (conn_key,)).fetchone()
    if row is None:
        return None
    port = row["port"] if row["port"] is not None else NO_PORT
    if log_new and 0 <= port < DYNAMIC_PORTS_FROM and conn.execute(
            _BASELINE_HAS, (row["src_key"], row["dst_key"], port, row["proto"])).fetchone() is None:
        r = conn.execute(_LOG_FIELDS, (conn_key,)).fetchone()
        conn.execute(_LOG_NEW, (r["src_key"], r["dst_key"], port, r["proto"], r["policy_decision"], r["first_detected"],
                                r["src_ip"], r["dst_ip"], r["src_hostname"], r["dst_hostname"], r["src_label_set"],
                                r["dst_label_set"], int(_outside(r["src_key"], r["src_ip"]) or
                                                        _outside(r["dst_key"], r["dst_ip"])), stamp))
    # The newest observation's decision wins (SET expressions all read the row as it was before).
    conn.execute(
        "INSERT INTO connection_baseline (src_key, dst_key, port, proto, first_seen, last_seen, last_decision) "
        "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(src_key, dst_key, port, proto) DO UPDATE SET "
        "first_seen = MIN(first_seen, excluded.first_seen), last_seen = MAX(last_seen, excluded.last_seen), "
        "last_decision = CASE WHEN excluded.last_seen >= last_seen THEN excluded.last_decision ELSE last_decision END",
        (row["src_key"], row["dst_key"], port, row["proto"], row["first_detected"], row["last_detected"],
         row["policy_decision"]))
    if row["initiator_user"]:
        conn.execute(
            "INSERT INTO user_baseline (initiator_user, dst_key, port, proto, first_seen, last_seen) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(initiator_user, dst_key, port, proto) DO UPDATE SET "
            "first_seen = MIN(first_seen, excluded.first_seen), last_seen = MAX(last_seen, excluded.last_seen)",
            (row["initiator_user"], row["dst_key"], port, row["proto"], row["first_detected"], row["last_detected"]))
        conn.execute(
            "INSERT INTO account_source_baseline (account, src_key, first_seen, last_seen) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(account, src_key) DO UPDATE SET "
            "first_seen = MIN(first_seen, excluded.first_seen), last_seen = MAX(last_seen, excluded.last_seen)",
            (account_key(row["initiator_user"]), row["src_key"], row["first_detected"], row["last_detected"]))
    if row["initiator_process"]:
        conn.execute(
            "INSERT INTO process_baseline (src_key, process, first_seen, last_seen) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(src_key, process) DO UPDATE SET "
            "first_seen = MIN(first_seen, excluded.first_seen), last_seen = MAX(last_seen, excluded.last_seen)",
            (row["src_key"], row["initiator_process"], row["first_detected"], row["last_detected"]))
    return row


def rebuild_baselines(conn: sqlite3.Connection) -> None:
    """The four baselines from the primary rows held, as _update_baselines would have left them: for a store whose
    rows were loaded without upsert_flows (the archive's throwaway store). What the tables held is dropped."""
    conn.execute("DELETE FROM connection_baseline")
    conn.execute("DELETE FROM user_baseline")
    conn.execute("DELETE FROM account_source_baseline")
    conn.execute("DELETE FROM process_baseline")
    conn.create_function("account_key", 1, account_key, deterministic=True)
    span = "first_seen = MIN(first_seen, excluded.first_seen), last_seen = MAX(last_seen, excluded.last_seen)"
    rows = "FROM flows WHERE is_primary = 1"
    port = f"COALESCE(port, {NO_PORT})"
    conn.execute(
        "INSERT INTO connection_baseline (src_key, dst_key, port, proto, first_seen, last_seen, last_decision) "
        f"SELECT src_key, dst_key, {port}, proto, first_detected, last_detected, policy_decision {rows} "
        f"ORDER BY last_detected, id ON CONFLICT(src_key, dst_key, port, proto) DO UPDATE SET {span}, "
        "last_decision = CASE WHEN excluded.last_seen >= last_seen THEN excluded.last_decision ELSE last_decision END")
    users = f"{rows} AND initiator_user IS NOT NULL AND initiator_user != ''"
    conn.execute(
        "INSERT INTO user_baseline (initiator_user, dst_key, port, proto, first_seen, last_seen) "
        f"SELECT initiator_user, dst_key, {port}, proto, first_detected, last_detected {users} "
        f"ON CONFLICT(initiator_user, dst_key, port, proto) DO UPDATE SET {span}")
    conn.execute(
        "INSERT INTO account_source_baseline (account, src_key, first_seen, last_seen) "
        f"SELECT account_key(initiator_user), src_key, first_detected, last_detected {users} "
        f"ON CONFLICT(account, src_key) DO UPDATE SET {span}")
    conn.execute(
        "INSERT INTO process_baseline (src_key, process, first_seen, last_seen) "
        f"SELECT src_key, initiator_process, first_detected, last_detected {rows} "
        "AND initiator_process IS NOT NULL AND initiator_process != '' "
        f"ON CONFLICT(src_key, process) DO UPDATE SET {span}")


def split_unseen(conn: sqlite3.Connection, records: Sequence[FlowRecord]) -> tuple[list[FlowRecord], list[FlowRecord]]:
    """(records not stored yet, stored records with something to add). Read-only, so a caller can
    leave the unchanged ones out before it takes the write lock."""
    new: list[FlowRecord] = []
    grown: list[FlowRecord] = []
    for r in records:
        old = conn.execute(_STORED, (record_key(r),)).fetchone()
        if old is None:
            new.append(r)
        elif not _adds_nothing(old, r, DataOrigin.BACKFILL):  # backfill: an ingest row stays ingest
            grown.append(r)
    return new, grown


Increments = Literal["cycle", "late", "none"]
# Rule windows are at most 24 hours; the traffic overlap and some margin on top.
INCREMENT_KEEP = timedelta(hours=26)

_CONNECTION_ROWS = ("SELECT record_key, is_primary, num_connections, bytes_in, bytes_out, own_bytes_in, own_bytes_out, "
                    "first_detected, last_detected, counted_connections, counted_bytes, ingest FROM flows "
                    "WHERE conn_key = ?")


def _counting(rows: list[sqlite3.Row]) -> list[sqlite3.Row]:
    """The rows whose counts are the connection's: a VEN's, when it has one (an ingested copy's are the exporter's)."""
    return [r for r in rows if not r["ingest"]] or rows


def _bytes_total(bytes_in: int | None, bytes_out: int | None) -> int | None:
    return None if bytes_in is None and bytes_out is None else (bytes_in or 0) + (bytes_out or 0)


def _settle_untracked(conn: sqlite3.Connection, conn_key: str) -> None:
    """A connection written before increments were kept per connection: what it holds now counts as recorded,
    before this batch changes any of its rows (only rows still untracked are set)."""
    rows = conn.execute(_CONNECTION_ROWS, (conn_key,)).fetchall()
    primary = next((r for r in rows if r["is_primary"]), None)
    if primary is None:
        return
    conn.execute("UPDATE flows SET counted_connections = ?, counted_bytes = ? "
                 "WHERE conn_key = ? AND counted_connections IS NULL",
                 (max(int(r["num_connections"]) for r in _counting(rows)),
                  _bytes_total(primary["bytes_in"], primary["bytes_out"]) or 0, conn_key))


def _record_growth(conn: sqlite3.Connection, conn_key: str, *, before_last: dict[str, str | None],
                   increments: Increments, stamp: str) -> tuple[int, int | None]:
    """Record how much one connection grew past what its rows say was recorded already, then mark that much
    recorded on every row. A connection's count is the largest of its records' (both sides count the same
    connections), its bytes the primary row's. before_last: each written record's last_detected before this
    batch (None: new), for the flow time the growth spans."""
    rows = conn.execute(_CONNECTION_ROWS, (conn_key,)).fetchall()
    primary = next((r for r in rows if r["is_primary"]), None)
    if primary is None:
        return 0, None
    total = max(int(r["num_connections"]) for r in _counting(rows))
    total_bytes = _bytes_total(primary["bytes_in"], primary["bytes_out"])
    # A row that never had its counts recorded (written before 0005, joined by a pairing) counts in full.
    counted = max(int(r["num_connections"] if r["counted_connections"] is None else r["counted_connections"])
                  for r in rows)
    counted_bytes = max((r["counted_bytes"] if r["counted_bytes"] is not None
                         else _bytes_total(r["own_bytes_in"], r["own_bytes_out"]) if r["counted_connections"] is None
                         else 0) or 0 for r in rows)
    grew = max(0, total - counted)
    grew_bytes = None if total_bytes is None else max(0, total_bytes - counted_bytes)
    recorded = increments != "none" and (grew > 0 or bool(grew_bytes))
    if recorded:
        last = max(str(r["last_detected"]) for r in rows)
        prior = [before_last.get(r["record_key"], r["last_detected"]) for r in rows]
        known = [p for p in prior if p is not None]
        if known:
            seconds = (datetime.fromisoformat(last) - datetime.fromisoformat(max(known))).total_seconds()
        else:  # every record of it is new: the growth spans the connection's whole range
            seconds = (datetime.fromisoformat(last)
                       - datetime.fromisoformat(min(str(r["first_detected"]) for r in rows))).total_seconds() + 1
        conn.execute("INSERT INTO flow_increments (record_key, observed_at, connections, bytes, seconds, late) "
                     "VALUES (?, ?, ?, ?, ?, ?)", (primary["record_key"], stamp, grew, grew_bytes, max(seconds, 0.0),
                                                   int(increments == "late")))
    conn.execute("UPDATE flows SET counted_connections = ?, counted_bytes = ? WHERE conn_key = ?",
                 (max(counted, total), max(counted_bytes, total_bytes or 0), conn_key))
    return (grew, grew_bytes) if recorded else (0, None)


# Hourly activity is kept 14 days and the hour being filled: a surge compares 7 days, a quiet host's silence and a
# host's usual hours (spec §6.5.8 第二批) reach 14.
ACTIVITY_KEEP = timedelta(days=15)
Activity = dict[tuple[str, str, str], list[int]]  # (hour, src_key, class) -> [connections, bytes, bytes_known]
DestActivity = dict[tuple[str, str], list[int]]   # (hour, dst_key) -> [connections, bytes, bytes_known]


def _add_activity(activity: Activity, dest: DestActivity, row: sqlite3.Row, hour: str,
                  grew: tuple[int, int | None]) -> None:
    """Live growth that was not blocked counts toward its source's hour (directory ports again on their own) and its
    destination's."""
    connections, grown_bytes = grew
    if not connections and not grown_bytes:
        return
    if str(row["policy_decision"]).startswith("blocked"):
        return
    classes = ("all", "directory") if (row["port"], row["proto"]) in DIRECTORY_PORTS else ("all",)
    slots = [activity.setdefault((hour, row["src_key"], cls), [0, 0, 0]) for cls in classes]
    src = str(row["src_key"])
    if not (src.startswith("ip:") and is_public(src[3:])):  # staging is internal hosts sending to one
        slots.append(dest.setdefault((hour, row["dst_key"]), [0, 0, 0]))
    for slot in slots:
        slot[0] += connections
        if grown_bytes is not None:
            slot[1] += grown_bytes
            slot[2] += 1


def _write_activity(conn: sqlite3.Connection, activity: Activity, dest: DestActivity) -> None:
    conn.executemany(
        "INSERT INTO source_activity_hourly (hour, src_key, port_class, connections, bytes, bytes_known) "
        "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(hour, src_key, port_class) DO UPDATE SET "
        "connections = connections + excluded.connections, bytes = bytes + excluded.bytes, "
        "bytes_known = bytes_known + excluded.bytes_known",
        [(*k, *v) for k, v in sorted(activity.items())])
    conn.executemany(
        "INSERT INTO destination_activity_hourly (hour, dst_key, connections, bytes, bytes_known) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT(hour, dst_key) DO UPDATE SET "
        "connections = connections + excluded.connections, bytes = bytes + excluded.bytes, "
        "bytes_known = bytes_known + excluded.bytes_known",
        [(*k, *v) for k, v in sorted(dest.items())])


def _apply_echoes(conn: sqlite3.Connection, judged: Sequence[echo_store.Judged]) -> set[str]:
    """Set the flags judged; the connections whose primary row is to be picked again."""
    conn.executemany("UPDATE flows SET echo = ? WHERE id = ?", [(int(j.echo), j.id) for j in judged])
    return {j.conn_key for j in judged}


def _forget_echoes(conn: sqlite3.Connection, ids: Sequence[int]) -> None:
    """What records found to be echoes left behind when they were stored as connections: their baseline entry (when
    no connection of theirs is left) and their line in the new-connection log."""
    if not ids:
        return
    gone: set[tuple[str, str, int, int, str]] = set()
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        for r in conn.execute(f"SELECT src_ip, dst_ip, src_key, dst_key, port, proto, first_detected FROM flows "
                              f"WHERE id IN ({','.join('?' * len(chunk))})", chunk).fetchall():
            port = r["port"] if r["port"] is not None else NO_PORT
            gone.add((r["src_key"], r["dst_key"], port, r["proto"], r["first_detected"]))
            if conn.execute("SELECT 1 FROM flows WHERE src_ip = ? AND dst_ip = ? AND port IS ? AND proto = ? "
                            "AND is_primary = 1 LIMIT 1", (r["src_ip"], r["dst_ip"], r["port"], r["proto"])
                            ).fetchone() is None:
                conn.execute("DELETE FROM connection_baseline WHERE src_key = ? AND dst_key = ? AND port = ? "
                             "AND proto = ?", (r["src_key"], r["dst_key"], port, r["proto"]))
    conn.executemany("DELETE FROM new_connection_log WHERE src_key = ? AND dst_key = ? AND port = ? AND proto = ? "
                     "AND first_seen = ?", sorted(gone))


def upsert_flows(conn: sqlite3.Connection, records: Sequence[FlowRecord], *, origin: DataOrigin,
                 now: datetime, increments: Increments = "none", log_new_connections: bool = False) -> UpsertStats:
    """Write a batch in one transaction (nested in the caller's, if any). The caller holds
    FlowDb.write_lock. increments: "cycle" for live collection and "late" for the daily re-read record how
    much each touched connection grew (flow_increments); a backfill records none (spec §7: history is not
    alerted), but its counts are marked recorded all the same, so later growth is measured from them.
    log_new_connections: live data once the baseline period is full — each connection the baseline did not hold
    goes to new_connection_log for the SIEM (a backfill never: history is not sent, spec §7)."""
    stamp = db_time(now)
    inserted = refreshed = paired = unchanged = 0
    days: set[str] = set()
    tuples: set[tuple[str, str, int | None, int]] = set()
    written: set[str] = set()
    before_last: dict[str, str | None] = {}
    ports: list[tuple[str, int | None, int, str]] = []
    spans: dict[tuple[str, str, int], tuple[str, str]] = {}
    with transaction(conn):
        for r in records:
            key = record_key(r)
            old = conn.execute(_STORED, (key,)).fetchone()
            if old is not None and r.ingest and not old["ingest"]:  # an ingested record under a VEN's key: the
                unchanged += 1                                        # VEN's stays as it came
                continue
            if old is not None and _adds_nothing(old, r, origin):
                unchanged += 1
                continue
            written.add(key)
            before_last[key] = str(old["last_detected"]) if old is not None else None
            if old is not None and old["counted_connections"] is None:
                _settle_untracked(conn, str(old["conn_key"]))
            if old is not None:
                days.add(str(old["last_detected"])[:10])
                if old["ingest"] and not r.ingest:
                    _overwrite(conn, int(old["id"]), r, origin, stamp)
                else:
                    _refresh(conn, int(old["id"]), r, origin, stamp)
                refreshed += 1
            else:
                _insert(conn, r, key, key, origin, stamp)
                inserted += 1
            tuples.add((r.src_ip, r.dst_ip, r.port, r.proto))
            ports.append((r.dst_ip, r.port, r.proto, db_day(r.last_detected)))
            pair = (min(r.src_ip, r.dst_ip), max(r.src_ip, r.dst_ip), r.proto)
            lo, hi = spans.get(pair, (db_time(r.first_detected), db_time(r.last_detected)))
            spans[pair] = (min(lo, db_time(r.first_detected)), max(hi, db_time(r.last_detected)))
        keys: set[str] = set()
        for tup in sorted(tuples, key=str):
            tup_keys, tup_pairs = _repair_tuple(conn, tup, written)
            keys |= tup_keys
            paired += tup_pairs
        echo_store.note_ports(conn, ports)
        # A record written can be an echo, or the record an echo stored earlier mirrors: the pair is judged again
        # from MIRROR_WINDOW before what was written (domain/echo.py).
        judged = echo_store.judge(conn, {k: (db_time(datetime.fromisoformat(lo) - MIRROR_WINDOW), hi)
                                         for k, (lo, hi) in spans.items()})
        keys |= _apply_echoes(conn, judged)
        ordered = sorted(keys)
        activity: Activity = {}
        dest: DestActivity = {}
        hour = db_time(now.astimezone(UTC).replace(minute=0, second=0, microsecond=0))
        for conn_key in ordered:
            _merge_connection(conn, conn_key)
            primary = _update_baselines(conn, conn_key, log_new=log_new_connections, stamp=stamp)
            grew = _record_growth(conn, conn_key, before_last=before_last, increments=increments, stamp=stamp)
            if increments == "cycle" and primary is not None:
                _add_activity(activity, dest, primary, hour, grew)
        _write_activity(conn, activity, dest)
        _forget_echoes(conn, [j.id for j in judged if j.echo])
        for i in range(0, len(ordered), 500):  # every row of a changed connection may have changed
            chunk = ordered[i:i + 500]
            days |= {d for (d,) in conn.execute(
                f"SELECT DISTINCT substr(last_detected, 1, 10) FROM flows WHERE conn_key IN ({','.join('?' * len(chunk))})",
                chunk)}
        if increments != "none":
            conn.execute("DELETE FROM flow_increments WHERE observed_at < ?", (db_time(now - INCREMENT_KEEP),))
        if increments == "cycle":
            conn.execute("DELETE FROM source_activity_hourly WHERE hour < ?", (db_time(now - ACTIVITY_KEEP),))
            conn.execute("DELETE FROM destination_activity_hourly WHERE hour < ?", (db_time(now - ACTIVITY_KEEP),))
            conn.execute("INSERT OR IGNORE INTO live_activity_hours (hour) VALUES (?)", (hour,))
            conn.execute("DELETE FROM live_activity_hours WHERE hour < ?", (db_time(now - ACTIVITY_KEEP),))
        archive.mark_stale(conn, "flows", days)
        conn.executemany("INSERT INTO rollup_state (day, dirty) VALUES (?, 1) "
                         "ON CONFLICT(day) DO UPDATE SET dirty = 1", [(d,) for d in sorted(days)])
    return UpsertStats(inserted=inserted, refreshed=refreshed, paired=paired, days_touched=frozenset(days),
                       unchanged=unchanged)


ROLLUP_INSERT = (
    "INSERT INTO flow_rollup_daily (day, src_key, dst_key, port, proto, policy_decision, initiator_user, "
    "initiator_process, connections, flow_records, bytes_in, bytes_out, bytes_known_records) "
    "SELECT ?, src_key, dst_key, COALESCE(port, ?), proto, policy_decision, COALESCE(initiator_user, ''), "
    "COALESCE(initiator_process, ''), SUM(num_connections), COUNT(*), COALESCE(SUM(bytes_in), 0), "
    "COALESCE(SUM(bytes_out), 0), COUNT(bytes_in) FROM flows "
    "WHERE is_primary = 1 AND last_detected >= ? AND last_detected < ? "
    "GROUP BY src_key, dst_key, COALESCE(port, ?), proto, policy_decision, COALESCE(initiator_user, ''), "
    "COALESCE(initiator_process, '')")


def rebuild_rollup(conn: sqlite3.Connection, day: str, *, at: datetime | None = None) -> int:
    """Recompute one UTC day from the primary rows whose last_detected falls in it."""
    start = datetime.fromisoformat(f"{day}T00:00:00+00:00")
    lo, hi = db_time(start), db_time(start + timedelta(days=1))
    with transaction(conn):
        conn.execute("DELETE FROM flow_rollup_daily WHERE day = ?", (day,))
        cur = conn.execute(ROLLUP_INSERT, (day, NO_PORT, lo, hi, NO_PORT))
        conn.execute("INSERT INTO rollup_state (day, dirty, built_at) VALUES (?, 0, ?) "
                     "ON CONFLICT(day) DO UPDATE SET dirty = 0, built_at = excluded.built_at",
                     (day, db_time(at or datetime.now(UTC))))
        return cur.rowcount


TODAY_ROLLUP_EVERY = timedelta(hours=1)
# How long one collection may spend on days stored before echoes were judged (6.18.0's upgrade: lab's 35 days took
# about a minute); the rest waits for the next.
# The backlog runs after a traffic cycle has committed, holding the write lock (the other collectors wait for it, as
# for a cycle) for at most about ECHO_BACKLOG_SECONDS. It works in parts, each its own transaction and resumed where
# the last call stopped: a quarter of a day's ports, or address pairs until ECHO_PART_RECORDS records changed (lab
# .106: 200 pairs of a busy day changed 33 600 records; the longest part took 2 s). The 37 days of the .106 store
# took 215 s of judging: 6 cycles at this budget.
ECHO_BACKLOG_SECONDS = 30.0
ECHO_PART_PAIRS = 200
ECHO_PART_RECORDS = 4000


def judge_echo_backlog(conn: sqlite3.Connection, *, seconds: float | None = ECHO_BACKLOG_SECONDS) -> list[str]:
    """Judge the records of the days in echo_backlog: first count every such day's ports (oldest first), then judge
    each day's records (newest first, what reports read most), a part at a time and resumed where the last call
    stopped. seconds=None: all of it. Returns the days whose records changed; their rollups are marked to be rebuilt
    and their archives stale."""
    deadline = None if seconds is None else time.monotonic() + seconds
    changed: set[str] = set()

    def spent() -> bool:
        return deadline is not None and time.monotonic() >= deadline

    for day in echo_store.backlog(conn, 1, newest_first=False):
        for part in range(echo_store.parts_noted(conn, day), echo_store.DAY_SLICES + 1):
            if spent():
                return sorted(changed)
            with transaction(conn):
                echo_store.note_day(conn, day, part)
                if part < echo_store.DAY_SLICES:
                    echo_store.part_noted(conn, day, part)
                else:
                    echo_store.ports_noted(conn, day)
    for day in echo_store.backlog(conn, 2, newest_first=True):
        start = datetime.fromisoformat(f"{day}T00:00:00+00:00")
        span = (db_time(start), db_time(start + timedelta(days=1) - timedelta(microseconds=1)))
        left = echo_store.pairs_left(conn, day)
        while left:
            if spent():
                return sorted(changed)
            with transaction(conn):
                judged: list[echo_store.Judged] = []
                moved: set[str] = set()
                done = 0
                while (done < len(left) and done < ECHO_PART_PAIRS
                       and len(judged) + len(moved) < ECHO_PART_RECORDS):
                    moved |= _repair_pair(conn, left[done], span)
                    judged += echo_store.judge(conn, {left[done]: span})
                    done += 1
                changed |= _apply_judged(conn, judged, moved)
                echo_store.judged_pairs(conn, day, left[done - 1])
            left = left[done:]
        if spent():
            break
        with transaction(conn):
            echo_store.judged_day(conn, day)
    if not spent():
        with transaction(conn):
            echo_store.settle(conn, datetime.now(UTC))
    return sorted(changed)


def _repair_pair(conn: sqlite3.Connection, pair: tuple[str, str, int], span: tuple[str, str]) -> set[str]:
    """Pair anew the tuples between two addresses that have an ingested record last seen within `span` (a store
    kept before 6.18.0 counted an ingested copy of a VEN's connection as a connection of its own): the connections
    that changed."""
    a, b, proto = pair
    tuples = conn.execute("SELECT DISTINCT src_ip, dst_ip, port, proto FROM flows WHERE src_ip IN (?, ?) "
                          "AND dst_ip IN (?, ?) AND proto = ? AND ingest = 1 AND last_detected >= ? "
                          "AND last_detected <= ?", (a, b, a, b, proto, *span)).fetchall()
    keys: set[str] = set()
    for t in sorted((tuple(t) for t in tuples), key=str):
        keys |= _repair_tuple(conn, (t[0], t[1], t[2], t[3]), set())[0]
    return keys


def _apply_judged(conn: sqlite3.Connection, judged: list[echo_store.Judged],
                  moved: set[str] | frozenset[str] = frozenset()) -> set[str]:
    """Apply what judging changed and the connections pairing moved records between; the days whose records
    changed."""
    keys = sorted(_apply_echoes(conn, judged) | moved)
    for conn_key in keys:
        _merge_connection(conn, conn_key)
    for conn_key in sorted({j.conn_key for j in judged if not j.echo} | moved):  # a record no longer an echo is
        _update_baselines(conn, conn_key)                                        # a connection again, so is one moved
    _forget_echoes(conn, [j.id for j in judged if j.echo])
    days: set[str] = set()
    for i in range(0, len(keys), 500):
        chunk = keys[i:i + 500]
        days |= {d for (d,) in conn.execute(
            f"SELECT DISTINCT substr(last_detected, 1, 10) FROM flows WHERE conn_key IN "
            f"({','.join('?' * len(chunk))})", chunk)}
    archive.mark_stale(conn, "flows", days)
    mark_rollup_days(conn, sorted(days))
    return days


def refresh_rollups(conn: sqlite3.Connection, at: datetime, *, today_every: timedelta = TODAY_ROLLUP_EVERY,
                    frozen_through: str | None = None) -> list[str]:
    """Rebuild the rollups that changed: a past day at once (a backfill, a late record, or the day that
    just closed), today only if its last rebuild is at least today_every old. Returns the days rebuilt.
    A day up to frozen_through (the raw-flow retention cutoff's day) that was built before is left as
    it is: retention may have dropped some of its rows, so they no longer add up to its rollup."""
    today = db_day(at)
    due, frozen = [], []
    for day, built_at in conn.execute("SELECT day, built_at FROM rollup_state WHERE dirty = 1 ORDER BY day"):
        if frozen_through is not None and day <= frozen_through and built_at is not None:
            frozen.append((day,))
        elif day < today or built_at is None or at - datetime.fromisoformat(built_at) >= today_every:
            due.append(day)
    if frozen:
        with transaction(conn):
            conn.executemany("UPDATE rollup_state SET dirty = 0 WHERE day = ?", frozen)
    for day in due:
        rebuild_rollup(conn, day, at=at)
    return due



def expired_page(conn: sqlite3.Connection, cutoff: datetime, after: tuple[str, int], limit: int) -> list[sqlite3.Row]:
    """The next `limit` rows last seen before cutoff, in (last_detected, id) order after `after`;
    ix_flows_last serves it, so a page costs its own rows, not a pass over the table."""
    return conn.execute(
        "SELECT last_detected, id, conn_key FROM flows WHERE last_detected < ? AND (last_detected, id) > (?, ?) "
        "ORDER BY last_detected, id LIMIT ?", (db_time(cutoff), after[0], after[1], limit)).fetchall()


def delete_connections_before(conn: sqlite3.Connection, cutoff: datetime, *, conn_keys: Sequence[str],
                              archived_days: set[str] | None) -> int:
    """Of these connections, delete those whose newest record is older than cutoff; with
    archived_days, only those every row of which lies on an archived day (the two halves of a
    pair can fall on different days). Returns the connections deleted."""
    rows: dict[str, list[tuple[int, str]]] = {}
    for i in range(0, len(conn_keys), 500):
        chunk = list(conn_keys[i:i + 500])
        for rid, key, last in conn.execute(
                f"SELECT id, conn_key, last_detected FROM flows WHERE conn_key IN ({','.join('?' * len(chunk))})",
                chunk):
            rows.setdefault(key, []).append((rid, last))
    c = db_time(cutoff)
    doomed = [found for found in rows.values()
              if max(last for _, last in found) < c
              and (archived_days is None or {last[:10] for _, last in found} <= archived_days)]
    with transaction(conn):
        # in table order: rows of one day sit together, so this walks the table instead of jumping
        conn.executemany("DELETE FROM flows WHERE id = ?", sorted((rid,) for found in doomed for rid, _ in found))
    return len(doomed)


def delete_rollups_before(conn: sqlite3.Connection, day: str) -> int:
    with transaction(conn):
        conn.execute("DELETE FROM rollup_state WHERE day < ?", (day,))
        return conn.execute("DELETE FROM flow_rollup_daily WHERE day < ?", (day,)).rowcount


def count_new_connection_log_before(conn: sqlite3.Connection, cutoff: datetime, *, after_id: int,
                                    decisions: Sequence[str] = (), internal_only: bool = False) -> int:
    """decisions: those a destination takes (none: all; unknown includes a connection with no decision);
    internal_only: it takes no connection with a public end."""
    sql, args = "SELECT COUNT(*) FROM new_connection_log WHERE id > ? AND recorded_at < ?", [after_id, db_time(cutoff)]
    if internal_only:
        sql += " AND (public IS NULL OR public = 0)"
    if decisions:
        marks = ",".join("?" * len(decisions))
        sql += f" AND (decision IN ({marks}){' OR decision IS NULL' if 'unknown' in decisions else ''})"
        args += list(decisions)
    return int(conn.execute(sql, args).fetchone()[0])


def delete_new_connection_log_before(conn: sqlite3.Connection, cutoff: datetime) -> int:
    with transaction(conn):
        return conn.execute("DELETE FROM new_connection_log WHERE recorded_at < ?", (db_time(cutoff),)).rowcount


def delete_baselines_before(conn: sqlite3.Connection, cutoff: datetime) -> int:
    """A connection not seen within the baseline window is 'new' again when it reappears."""
    with transaction(conn):
        stamp = (db_time(cutoff),)
        return sum(conn.execute(sql, stamp).rowcount for sql in (
            "DELETE FROM connection_baseline WHERE last_seen < ?", "DELETE FROM user_baseline WHERE last_seen < ?",
            "DELETE FROM account_source_baseline WHERE last_seen < ?",
            "DELETE FROM process_baseline WHERE last_seen < ?"))


ROLLUP_RANKED = ("dst_key", "initiator_process", "initiator_user")


def rollup_top(conn: sqlite3.Connection, src_key: str, *, since_day: str, column: str,
               limit: int) -> list[tuple[str, int]]:
    """A source's most-used values of one column (a destination, an initiating process, an account) by connections
    in the daily rollups since `since_day`; unknown ('') values are left out — the host page's usual behaviour."""
    if column not in ROLLUP_RANKED:
        raise ValueError(column)
    return [(r[0], int(r[1])) for r in conn.execute(
        # day by day: the table is keyed by (day, src_key, …), and a range of days reads every host's rows of them
        "WITH RECURSIVE days(day) AS (SELECT MIN(day) FROM flow_rollup_daily WHERE day >= ? UNION ALL "
        "SELECT (SELECT MIN(r.day) FROM flow_rollup_daily r WHERE r.day > days.day) FROM days WHERE days.day IS NOT NULL) "
        f"SELECT {column}, SUM(connections) AS n FROM flow_rollup_daily WHERE src_key = ? "
        "AND day IN (SELECT day FROM days) "
        f"AND {column} != '' GROUP BY {column} ORDER BY n DESC, {column} LIMIT ?", (since_day, src_key, limit))]


def rollup_first_day(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("SELECT MIN(day) FROM flow_rollup_daily").fetchone()
    return str(row[0]) if row and row[0] else None


# ── a throwaway store filled for a period (services/archive_read.py) ─────────────────────────────────────────────

def flows_columns(conn: sqlite3.Connection) -> list[str]:
    """The table's columns but its row id (a copied or archived row gets a new one)."""
    return [r[1] for r in conn.execute("PRAGMA table_info(flows)") if r[1] != "id"]


def copy_flows_from(conn: sqlite3.Connection, schema: str, start: datetime, end: datetime) -> None:
    """The attached store's rows of [start, end) by last_detected; a row already here (same identity) is kept."""
    cols = ", ".join(flows_columns(conn))
    conn.execute(f"INSERT OR IGNORE INTO flows ({cols}) SELECT {cols} FROM {schema}.flows "
                 "WHERE last_detected >= ? AND last_detected < ?", (db_time(start), db_time(end)))


def insert_archived_flows(conn: sqlite3.Connection, keys: Sequence[str], rows: Sequence[Sequence[object]]) -> int:
    """Archived rows with these columns (an older line has fewer); a row already here is kept. Returns how many the
    table refused (a NOT NULL column an older line lacks): the others go in."""
    allowed = set(flows_columns(conn))
    if any(k not in allowed for k in keys):
        raise ValueError("unknown column")
    sql = f"INSERT OR IGNORE INTO flows ({', '.join(keys)}) VALUES ({', '.join('?' * len(keys))})"
    try:
        with transaction(conn):
            conn.executemany(sql, rows)
        return 0
    except sqlite3.IntegrityError:
        refused = 0
        for r in rows:
            try:
                conn.execute(sql, r)
            except sqlite3.IntegrityError:
                refused += 1
        return refused


def mark_rollup_days(conn: sqlite3.Connection, days: Sequence[str]) -> None:
    """These days' rollups are to be built (rows were loaded into them without upsert_flows)."""
    conn.executemany("INSERT INTO rollup_state (day, dirty) VALUES (?, 1) ON CONFLICT(day) DO UPDATE SET dirty = 1",
                     [(d,) for d in days])


def mark_loaded_days(conn: sqlite3.Connection, days: Sequence[str]) -> None:
    """Rows were loaded into these days without upsert_flows (an archive read back, a copied store): their echoes are
    to be judged and their rollups built. A row archived before 6.18.0 has no client_type: told by its look."""
    for d in sorted(set(days)):
        start = datetime.fromisoformat(f"{d}T00:00:00+00:00")
        conn.execute(f"UPDATE flows SET ingest = {INGEST_SQL} WHERE client_type IS NULL AND last_detected >= ? "
                     "AND last_detected < ?", (db_time(start), db_time(start + timedelta(days=1))))
        # archived before 6.22.0: an open connection's added-up bytes (flow db 0025)
        conn.execute("UPDATE flows SET bytes_in = NULL, bytes_out = NULL, own_bytes_in = NULL, own_bytes_out = NULL "
                     "WHERE state = 'snapshot' AND last_detected >= ? AND last_detected < ?",
                     (db_time(start), db_time(start + timedelta(days=1))))
    echo_store.enqueue(conn, days)
    mark_rollup_days(conn, days)


def merge_loaded(conn: sqlite3.Connection, days: Sequence[str]) -> None:
    """The connections of these loaded days combined as upsert_flows would have (archived before 6.22.0: one end's
    decision, a snapshot's bytes). Once every day is loaded: the two ends' records can lie on two days, and one combined
    without the other would make each of them a primary row. A record whose primary is not here is left alone, as its
    connection belongs to the primary's day."""
    if not days:
        return
    first = datetime.fromisoformat(f"{min(days)}T00:00:00+00:00")
    after = datetime.fromisoformat(f"{max(days)}T00:00:00+00:00") + timedelta(days=2)  # the other end, a day later
    for (key,) in conn.execute(
            "SELECT DISTINCT f.conn_key FROM flows f WHERE f.is_primary = 0 AND f.ingest = 0 AND f.own_decision IS NULL "
            "AND f.last_detected >= ? AND f.last_detected < ? AND EXISTS (SELECT 1 FROM flows p "
            "WHERE p.conn_key = f.conn_key AND +p.is_primary = 1)", (db_time(first), db_time(after))).fetchall():
        _merge_connection(conn, key)
