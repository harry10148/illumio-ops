"""Inventory collector: managed workloads (mode, visibility level, labels, VEN) and the PCE's
ransomware-protection judgement, with one snapshot per day.

An incomplete workload list (more than 500 and the async path failed) keeps the previous
inventory: a partial list would make missing hosts look like hosts that left.
"""
from __future__ import annotations

import ipaddress
import json
import sqlite3
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from loguru import logger

from illumio_ops.domain.policy_objects import label_group_values, service_port_entries
from illumio_ops.domain.policy_resolver import ip_list_networks
from illumio_ops.domain.values import (
    CapabilityState,
    IngestSource,
    visibility_sees_allowed,
)
from illumio_ops.pce.capabilities import detect_from_status, detect_from_workloads
from illumio_ops.pce.client import PceClient, PceNotConfigured
from illumio_ops.pce.collections import PceCollectionIncomplete, get_all
from illumio_ops.pce.policy import fetch_objects
from illumio_ops.services.collect import CycleResult, drops_stale
from illumio_ops.services.collect.guard import BindingMismatch, ensure_binding
from illumio_ops.services.collect.mode import collects
from illumio_ops.services.collect.traffic import PCE_FAILURES
from illumio_ops.services.context import AppContext
from illumio_ops.settings.schema import PceSettings
from illumio_ops.store.flowdb import (
    capabilities,
    ingest_state,
    ip_lists,
    policy_objects,
    ransomware,
    ven_compat,
    workloads,
)
from illumio_ops.store.flowdb.db import (
    FlowDb,
    StaleGeneration,
    db_day,
    db_time,
    transaction,
)
from illumio_ops.store.flowdb.labels import label_set_id

SOURCE = IngestSource.INVENTORY
RISK_SOURCE = IngestSource.RANSOMWARE
DEADLINE_SECONDS = 900
COMPAT_EVERY = timedelta(hours=24)  # how often a VEN's compatibility report is read again
COMPAT_PER_RUN = 200                # reports read per inventory run, oldest first: a large fleet spreads over runs


def _ransomware(w: Mapping[str, Any]) -> Mapping[str, Any] | None:
    rs = w.get("risk_summary")
    rw = rs.get("ransomware") if isinstance(rs, Mapping) else None
    return rw if isinstance(rw, Mapping) else None


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}



def _addresses(w: Mapping[str, Any]) -> list[str]:
    """The addresses of a workload's interfaces, once each, in the PCE's order."""
    seen: dict[str, None] = {}
    for i in w.get("interfaces") or []:
        address = i.get("address") if isinstance(i, dict) else None
        if isinstance(address, str) and address:
            seen.setdefault(address)
    return list(seen)


def _networks(w: Mapping[str, Any]) -> list[str]:
    """The interfaces' address/prefix pairs, once each, in the PCE's order."""
    seen: dict[str, None] = {}
    for i in w.get("interfaces") or []:
        if not isinstance(i, Mapping):
            continue
        address, prefix = i.get("address"), i.get("cidr_block")
        if not isinstance(address, str) or not address or not isinstance(prefix, int) or isinstance(prefix, bool):
            continue
        try:
            parsed = ipaddress.ip_address(address)
        except ValueError:
            continue
        if 0 <= prefix <= (32 if parsed.version == 4 else 128):
            seen.setdefault(f"{address}/{prefix}")
    return list(seen)


def _row(conn: Any, w: Mapping[str, Any], fetched_at: str) -> workloads.WorkloadRow:
    ven = _map(w.get("ven"))
    status = _map(_map(w.get("agent")).get("status"))
    labels = tuple(sorted({(str(lb["key"]), str(lb["value"])) for lb in w.get("labels") or []
                           if isinstance(lb, Mapping) and lb.get("key") is not None and lb.get("value") is not None}))
    rw = _map(_ransomware(w))
    pct = rw.get("ransomware_protection_percent")
    return workloads.WorkloadRow(
        href=str(w["href"]), hostname=w.get("hostname"), name=w.get("name"), managed=int(bool(w.get("managed"))),
        enforcement_mode=w.get("enforcement_mode"), visibility_level=w.get("visibility_level"), os_id=w.get("os_id"),
        ven_version=ven.get("version") or status.get("agent_version"), ven_href=ven.get("href"),
        label_set=label_set_id(conn, labels), online=None if w.get("online") is None else int(bool(w["online"])),
        risk_exposure=rw.get("workload_exposure_severity"),
        risk_percent=float(pct) if isinstance(pct, (int, float)) and not isinstance(pct, bool) else None,
        risk_updated_at=rw.get("last_updated_at"), fetched_at=fetched_at,
        agent_status=status.get("status"), last_heartbeat_at=_stamp(status.get("last_heartbeat_on")),
        policy_sync_state=status.get("security_policy_sync_state"),
        policy_received_at=_stamp(status.get("security_policy_received_at") or status.get("security_policy_refresh_at")),
        policy_applied_at=_stamp(status.get("security_policy_applied_at")),
        managed_since=_stamp(status.get("managed_since")),
        fw_config_current=None if status.get("fw_config_current") is None else int(bool(status["fw_config_current"])),
        agent_health_json=json.dumps(status["agent_health"]) if isinstance(status.get("agent_health"), list) else None,
        addresses_json=json.dumps(_addresses(w)),
        networks_json=json.dumps(_networks(w)),
    )


def _stamp(value: Any) -> str | None:
    """A PCE timestamp in the stored format; None when missing or unreadable."""
    if not isinstance(value, str) or not value:
        return None
    try:
        return db_time(datetime.fromisoformat(value).astimezone(UTC))
    except ValueError:
        return None


def visibility_summary(conn: Any) -> dict[str, int]:
    out = {"sees_allowed": 0, "blocked_only": 0, "off": 0, "unknown": 0}
    for level, n in conn.execute("SELECT visibility_level, count(*) FROM workloads GROUP BY 1"):
        sees = visibility_sees_allowed(level)
        key = ("unknown" if sees is None else "sees_allowed" if sees else "off" if level == "flow_off"
               else "blocked_only")
        out[key] += n
    return out


def _deadline() -> float:
    return time.monotonic() + DEADLINE_SECONDS


def _ip_lists(client: PceClient, fdb: FlowDb, gen: int, at: datetime) -> None:
    """The active IP lists an alert rule can leave out (user 2026-10-31). A failed read never fails the inventory; it
    keeps the names for the editor and drops the networks, so a rule naming a list matches nothing until the next read
    (final review: networks the PCE may have changed must not go on silencing alerts)."""
    try:
        rows = fetch_objects(client, "active", "ip_lists", deadline=_deadline())
    except (*PCE_FAILURES, PceCollectionIncomplete, ValueError) as exc:
        logger.warning("IP lists could not be read; until the next read they leave nothing out: {}", exc)
        with fdb.writing(gen) as conn, transaction(conn):
            ip_lists.forget_networks(conn)
        return
    lists = [ip_lists.IpListRow(str(r["href"]), str(r.get("name") or ""), ip_list_networks(r))
             for r in rows if isinstance(r, Mapping) and r.get("href")]
    with fdb.writing(gen) as conn, transaction(conn):
        ip_lists.replace_all(conn, lists, at=at)


def _policy_objects(client: PceClient, fdb: FlowDb, gen: int, at: datetime) -> None:
    """The active services and label groups flow conditions name (5.x parity 2026-11-06), read like the IP lists:
    a failed read never fails the inventory; it keeps the names and drops the ports / members, so a condition naming
    one matches nothing until the next read."""
    try:
        services = fetch_objects(client, "active", "services", deadline=_deadline())
    except (*PCE_FAILURES, PceCollectionIncomplete, ValueError) as exc:
        logger.warning("services could not be read; until the next read a condition naming one matches nothing: {}",
                       exc)
        with fdb.writing(gen) as conn, transaction(conn):
            policy_objects.forget_service_ports(conn)
    else:
        rows = [policy_objects.ServiceRow(str(r["href"]), str(r.get("name") or ""), service_port_entries(r))
                for r in services if isinstance(r, Mapping) and r.get("href")]
        with fdb.writing(gen) as conn, transaction(conn):
            policy_objects.replace_services(conn, rows, at=at)
    try:
        groups = [g for g in fetch_objects(client, "active", "label_groups", deadline=_deadline())
                  if isinstance(g, Mapping) and g.get("href") and g.get("key")]
        labels = {str(r["href"]): (str(r.get("key")), str(r.get("value")))
                  for r in get_all(client, "/labels", params={}, deadline=_deadline())
                  if isinstance(r, Mapping) and r.get("href")} if groups else {}
    except (*PCE_FAILURES, PceCollectionIncomplete, ValueError) as exc:
        logger.warning("label groups could not be read; until the next read a condition naming one matches nothing: {}",
                       exc)
        with fdb.writing(gen) as conn, transaction(conn):
            policy_objects.forget_label_group_members(conn)
        return
    by_href = {str(g["href"]): g for g in groups}
    group_rows = [policy_objects.LabelGroupRow(h, str(g.get("name") or ""), str(g["key"]),
                                               label_group_values(g, by_href, labels)) for h, g in by_href.items()]
    with fdb.writing(gen) as conn, transaction(conn):
        policy_objects.replace_label_groups(conn, group_rows, at=at)


def _org_summary(client: PceClient, fdb: FlowDb, gen: int, day: str, at: datetime) -> str | None:
    """Read and store the organisation summary; returns what went wrong, if anything. A PCE
    without the endpoint (404) is a missing capability, not a failure."""
    resp = client.request("GET", "/reports/risk_summary", timeout=60, deadline=_deadline())
    state = detect_from_status(resp.status)
    summary = resp.json() if resp.status == 200 else None  # unreadable JSON raises to the risk stage
    with fdb.writing(gen) as conn:
        capabilities.record(conn, "ransomware_org_summary", state, None if resp.status == 200 else f"HTTP {resp.status}", at)
        if summary is not None:
            ransomware.write_org_summary(conn, day, summary)
    if resp.status == 200 or state is CapabilityState.UNSUPPORTED:
        return None
    return f"organisation summary: HTTP {resp.status}"


def _risk_details(client: PceClient, fdb: FlowDb, gen: int, rows: list[dict[str, Any]],
                  at: datetime) -> tuple[int, int, int]:
    """Fetch details only for workloads whose PCE summary changed: (wanted, fetched, failed)."""
    with fdb.connect() as conn:
        held = ransomware.source_updated(conn)
    todo = [(str(w["href"]), (_ransomware(w) or {}).get("last_updated_at")) for w in rows if _ransomware(w)]
    todo = [(href, updated) for href, updated in todo if href not in held or held[href] != updated]
    fetched = failed = 0
    for href, updated in todo:
        try:
            resp = client.request("GET", f"{href}/risk_details", org_scoped=False, timeout=60, deadline=_deadline())
        except PCE_FAILURES as exc:
            failed += 1
            logger.warning("risk details for a workload could not be read: {}", exc)
            continue
        if resp.status != 200:
            failed += 1
            continue
        try:
            body = resp.json()
        except ValueError:
            failed += 1
            continue
        rd = body.get("risk_details") if isinstance(body, Mapping) else None
        rw = rd.get("ransomware") if isinstance(rd, Mapping) else None
        details = rw.get("details") if isinstance(rw, Mapping) else None
        with fdb.writing(gen) as conn:
            ransomware.upsert_services(conn, href, details if isinstance(details, list) else [],
                                       source_updated_at=updated, at=at)
        fetched += 1
    return len(todo), fetched, failed


def _compat_report(body: Any) -> tuple[str | None, tuple[str, ...], str | None]:
    """(qualify status, the checks not green, when the PCE wrote it) from a compatibility report: each item of
    results.qualify_tests names its check by its one key besides status (lab PCE 26.2.20)."""
    if not isinstance(body, Mapping):
        raise TypeError("compatibility report is not an object")
    status = str(body.get("qualify_status") or "").strip().lower() or None
    tests = _map(body.get("results")).get("qualify_tests")
    issues: list[str] = []
    for item in tests if isinstance(tests, list) else ():
        if isinstance(item, Mapping) and str(item.get("status") or "green").strip().lower() != "green":
            issues.extend(str(k) for k in item if k != "status")
    return status, tuple(issues), _stamp(body.get("last_updated_at"))


def _ven_compat(client: PceClient, fdb: FlowDb, gen: int, rows: list[dict[str, Any]],
                at: datetime) -> tuple[int, int]:
    """Read the compatibility report of each VEN in Idle whose report was last read COMPAT_EVERY ago or never, at most
    COMPAT_PER_RUN, oldest first: (read, failed). The PCE writes the report while a VEN is in Idle, so out of Idle it
    is a leftover and is not asked about. A VEN the PCE has no report for (404) is recorded as such; a failed read is
    asked again on the next run."""
    with fdb.connect() as conn:
        held = ven_compat.fetched(conn)
    due = db_time(at - COMPAT_EVERY)
    vens = {str(v) for w in rows if w.get("enforcement_mode") == "idle" and (v := _map(w.get("ven")).get("href"))}
    todo = sorted((v for v in vens if held.get(v, "") <= due), key=lambda v: (held.get(v, ""), v))[:COMPAT_PER_RUN]
    read = failed = 0
    for href in todo:
        try:
            resp = client.request("GET", f"{href}/compatibility_report", org_scoped=False, timeout=60,
                                  deadline=_deadline())
            if resp.status == 404:
                report: tuple[str | None, tuple[str, ...], str | None] = (None, (), None)
            elif resp.status == 200:
                report = _compat_report(resp.json())
            else:
                failed += 1
                continue
        except (*PCE_FAILURES, ValueError, TypeError) as exc:  # ValueError, TypeError: an unreadable body
            failed += 1
            logger.warning("compatibility report of a VEN could not be read: {}", exc)
            continue
        with fdb.writing(gen) as conn:
            ven_compat.record(conn, href, qualify_status=report[0], issues=report[1], report_at=report[2], at=at)
        read += 1
    return read, failed


@drops_stale
def run_inventory_cycle(ctx: AppContext, *, now: datetime | None = None) -> CycleResult:
    gen = ctx.flows().generation  # noted before the settings it goes with (FlowDb.generation)
    settings = ctx.settings.current()
    if not collects(settings, IngestSource.INVENTORY):
        return CycleResult(0, 0, 0)
    try:
        client = ctx.pce_client(settings.pce)
    except PceNotConfigured:
        return CycleResult(0, 0, 0)
    at = (now or datetime.now(UTC)).astimezone(UTC).replace(microsecond=0)
    day = db_day(at)
    fdb = ctx.flows()
    with fdb.writing(gen) as conn:
        ingest_state.mark_started(conn, SOURCE, at)
    try:
        return _inventory(ctx, client, settings.pce, fdb, gen, at, day)
    except StaleGeneration:
        raise
    except Exception as exc:
        with fdb.writing(gen) as conn:
            ingest_state.mark_failed(conn, SOURCE, at, f"{type(exc).__name__}: {exc}")
        raise


def _inventory(ctx: AppContext, client: PceClient, pce: PceSettings, fdb: FlowDb, gen: int, at: datetime,
               day: str) -> CycleResult:
    with client:
        try:
            rows = get_all(client, "/workloads", params={"managed": "true"}, deadline=_deadline())
        except PceCollectionIncomplete as exc:
            with fdb.writing(gen) as conn:
                ingest_state.mark_failed(conn, SOURCE, at, f"incomplete: {exc.reason}")
            logger.warning("workload inventory incomplete, keeping the previous one: {}", exc)
            return CycleResult(0, 1, 1)
        except PCE_FAILURES as exc:
            with fdb.writing(gen) as conn:
                ingest_state.mark_failed(conn, SOURCE, at, str(exc))
            return CycleResult(0, 0, 1)
        with fdb.writing(gen) as conn:
            try:
                ensure_binding(conn, pce, at)
            except BindingMismatch as exc:
                ingest_state.mark_failed(conn, SOURCE, at, f"binding: {exc}")
                return CycleResult(0, 1, 0)
            stamp = db_time(at)
            with transaction(conn):
                workloads.replace_inventory(conn, [_row(conn, w, stamp) for w in rows])
                ransomware.prune_missing(conn, (str(w["href"]) for w in rows))
                ven_compat.prune_missing(conn, (str(v) for w in rows if (v := _map(w.get("ven")).get("href"))))
                for name, state in detect_from_workloads(rows).items():
                    capabilities.record(conn, name, state, None, at)
                ingest_state.mark_ok(conn, SOURCE, at, watermark=None, rows=len(rows))
        _ip_lists(client, fdb, gen, at)
        _policy_objects(client, fdb, gen, at)
        # The ransomware stage reports on its own source and never fails the inventory before it.
        try:
            summary_error = _org_summary(client, fdb, gen, day, at)
            wanted, fetched, failed = _risk_details(client, fdb, gen, rows, at)
        except (*PCE_FAILURES, ValueError, sqlite3.Error) as exc:  # ValueError: an unreadable body
            logger.warning("ransomware protection could not be read: {}", exc)
            with fdb.writing(gen) as conn:
                ingest_state.mark_failed(conn, RISK_SOURCE, at, f"{type(exc).__name__}: {exc}")
        else:
            problems = [p for p in (summary_error, f"{failed} of {wanted} workloads failed" if failed else None) if p]
            with fdb.writing(gen) as conn:
                if problems:
                    ingest_state.mark_failed(conn, RISK_SOURCE, at, "; ".join(problems))
                else:
                    ingest_state.mark_ok(conn, RISK_SOURCE, at, watermark=None, rows=fetched)
        try:
            read, failed = _ven_compat(client, fdb, gen, rows, at)
        except sqlite3.Error as exc:
            logger.warning("VEN compatibility could not be stored: {}", exc)
        else:
            if failed:
                logger.warning("compatibility reports: {} read, {} failed (asked again on the next run)", read, failed)
    with fdb.writing(gen) as conn:
        workloads.snapshot_day(conn, day)
        ransomware.snapshot_day(conn, day)
    return CycleResult(len(rows), 1, 0)

