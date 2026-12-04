"""PCE health probes. Order and stop rules ported from 5.x src/analyzer.py (health cycle).

noop (authenticated, every deployment) -> on-prem only: /health must be 200 with
a body status that is known and not bad -> /node_available must be 200 or 202.
The first failing probe ends the run. A /health of `warning` passes: see _PASSING.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from illumio_ops.domain.values import DeploymentType, ProbeName
from illumio_ops.pce.client import PceClient, PceTransportError

_HEALTH_BAD_ORDER = ("critical", "error", "degraded", "warning")
# A PCE at `warning` only because a node's CPU, memory or disk is busy below RESOURCE_ALERT_PERCENT (lab 2026-12-04:
# one node at 80-82% memory for hours, an hourly HIGH alert) still answers the API and collects: the probe passes as
# `resource_warning`, so it ends no run and starts no failing streak, and System › PCE connection shows it with the
# reading. Every other `warning` fails as before: a reading at or above the limit, and any other cause (a PCE
# notification, an unreachable node, replication lag, a degraded service, an application metric, no cause found).
RESOURCE_ALERT_PERCENT = 90
_RESOURCES = ("cpu", "memory")
_PASSING = frozenset({"ok", "resource_warning"})
# What a bad /health says about itself (its notifications, else its nodes' non-normal readings), kept for the
# alert and the GUI: a few, each cut to a bound.
MAX_NOTES = 5
NOTE_CHARS = 300

# i18n keys for every category a probe can end in (literal strings: the dictionary gate reads them).
DETAIL_KEYS: dict[str, str] = {
    "ok": "probe_ok",
    "auth_failed": "probe_auth_failed",
    "authorization_failed": "probe_authorization_failed",
    "rate_limited": "probe_rate_limited",
    "server_error": "probe_server_error",
    "http_error": "probe_http_error",
    "transport_error": "probe_transport_other",
    "dns": "probe_transport_dns",
    "refused": "probe_transport_refused",
    "timeout": "probe_transport_timeout",
    "tls": "probe_transport_tls",
    "ca_bundle": "probe_transport_ca_bundle",
    "other": "probe_transport_other",
    "health_unknown": "probe_health_unknown",
    "resource_warning": "probe_health_resource_warning",
    "warning": "probe_health_bad",
    "degraded": "probe_health_bad",
    "error": "probe_health_bad",
    "critical": "probe_health_bad",
}


@dataclass(frozen=True)
class ProbeResult:
    name: ProbeName
    ok: bool
    status: int | None
    category: str
    detail_key: str
    notes: tuple[str, ...] = ()  # a bad /health's notifications, in the PCE's words


def pce_probe_category(status: int) -> str:
    if 200 <= status < 300:
        return "ok"
    return {0: "transport_error", 401: "auth_failed", 403: "authorization_failed", 429: "rate_limited"}.get(
        status, "server_error" if 500 <= status < 600 else "http_error")


def _endpoint_category(status: int, accepted: tuple[int, ...]) -> str:
    """An endpoint-invalid 2xx (e.g. 204 from /health) is not success."""
    cat = pce_probe_category(status)
    return "http_error" if cat == "ok" and status not in accepted else cat


def health_status_from_body(text: str) -> str:
    """Status string from a /api/v2/health body; '' when unparseable (unknown, never healthy)."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return ""
    if isinstance(data, dict):
        return str(data.get("status") or "").strip().lower()
    if isinstance(data, list):
        statuses = [str(n.get("status") or "").strip().lower() for n in data if isinstance(n, dict)]
        statuses = [s for s in statuses if s]
        for bad in _HEALTH_BAD_ORDER:
            if bad in statuses:
                return bad
        return statuses[0] if statuses else ""
    return ""


def _bad(status: object) -> str:
    s = str(status or "").strip().lower()
    return s if s in _HEALTH_BAD_ORDER else ""


def _pct(reading: dict[str, Any]) -> str:
    return f" {reading['percent']}%" if isinstance(reading.get("percent"), int | float) else ""


def _metric_findings(metrics: object, host: str) -> list[str]:
    out: list[str] = []
    for m in metrics if isinstance(metrics, list) else []:
        for e in (m.get("entries") or []) if isinstance(m, dict) else []:
            for v in (e.get("values") or []) if isinstance(e, dict) else []:
                if isinstance(v, dict) and (st := _bad(v.get("status"))):
                    unit = f" {v['unit']}" if v.get("unit") else ""
                    out.append(f"{m.get('metric')}: {v.get('name')} {st} ({v.get('value')}{unit})")
    return [f"{host} {f}" if host else f for f in out]


def _node_findings(node: dict[str, Any]) -> list[str]:
    """One node's non-normal readings, in the PCE's own field names (the lab's warning came with no notification:
    only `memory: warning 82%` said why)."""
    host = str(node.get("hostname") or node.get("ip_address") or "").strip()
    out: list[str] = []
    for part in ("cpu", "memory"):
        reading = node.get(part)
        if isinstance(reading, dict) and (st := _bad(reading.get("status"))):
            out.append(f"{part} {st}{_pct(reading)}")
    disks = node.get("disk")
    for d in disks if isinstance(disks, list) else []:
        value = d.get("value") if isinstance(d, dict) else None
        if isinstance(value, dict) and (st := _bad(value.get("status"))):
            out.append(f"disk {d.get('location') or ''} {st}{_pct(value)}".replace("  ", " "))
    services = node.get("services")
    if isinstance(services, dict):
        for key in ("not_running", "not running", "partial"):
            names = services.get(key)
            if isinstance(names, list) and names:
                out.append(f"services {key}: {', '.join(map(str, names))}")
    return [f"{host} {f}" if host else f for f in out] + _metric_findings(node.get("metrics"), host)


def _group_findings(groups: object, names: dict[str, str]) -> list[str]:
    """The application metrics under `groups` (groups → components → contents → cluster → {node, metrics}), whose
    node is named by IP address: shown by the node's hostname when `nodes` gave one."""
    out: list[str] = []
    stack: list[object] = [groups]
    while stack:
        item = stack.pop(0)
        if isinstance(item, list):
            stack[:0] = item
        elif isinstance(item, dict):
            if isinstance(item.get("metrics"), list):
                node = str(item.get("node") or "").strip()
                out += _metric_findings(item["metrics"], names.get(node, node))
            else:
                stack[:0] = [v for v in item.values() if isinstance(v, list | dict)]
    return out


def _resource_readings(node: dict[str, Any]) -> list[object]:
    disks = node.get("disk")
    return [node.get(part) for part in _RESOURCES] + [
        d.get("value") for d in (disks if isinstance(disks, list) else []) if isinstance(d, dict)]


def _bad_dicts(item: object) -> list[dict[str, Any]]:
    """Every object under `item` that rates itself bad, at any depth (a group's own roll-up excluded: it repeats
    what is under it, or the readings of the nodes)."""
    out: list[dict[str, Any]] = []
    stack: list[object] = [item]
    while stack:
        x = stack.pop()
        if isinstance(x, list):
            stack += x
        elif isinstance(x, dict):
            if _bad(x.get("status")) and "group" not in x:
                out.append(x)
            stack += [v for v in x.values() if isinstance(v, list | dict)]
    return out


def is_resource_warning(text: str) -> bool:
    """A `warning` /health whose only causes are node CPU, memory or disk readings, each below RESOURCE_ALERT_PERCENT.
    Anything else that rates itself bad, a notification, or a node without its readings (unreachable) makes it not."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return False
    entries = data if isinstance(data, list) else [data]
    readings: list[int] = []
    for entry in entries:
        if not isinstance(entry, dict):
            return False
        if entry.get("notifications") or _bad(entry.get("status")) not in ("", "warning"):
            return False
        listed = entry.get("nodes")
        nodes = listed if isinstance(listed, list) else []
        resource_ids: set[int] = set()
        for node in nodes:
            if not isinstance(node, dict) or not all(isinstance(node.get(part), dict) for part in _RESOURCES):
                return False
            for reading in _resource_readings(node):
                if isinstance(reading, dict) and _bad(reading.get("status")):
                    percent = reading.get("percent")
                    if _bad(reading.get("status")) != "warning" or not isinstance(percent, int | float):
                        return False
                    readings.append(int(percent))
                    resource_ids.add(id(reading))
        rest = {k: v for k, v in entry.items() if k not in ("status", "notifications")}
        if any(id(d) not in resource_ids for d in _bad_dicts(rest)):
            return False
    return bool(readings) and max(readings) < RESOURCE_ALERT_PERCENT


def health_notes_from_body(text: str) -> tuple[str, ...]:
    """What a /api/v2/health body says is wrong: its notification messages (every entry's), then its nodes' and its
    application groups' non-normal readings; each once, each cut to NOTE_CHARS, at most MAX_NOTES."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return ()
    entries = [e for e in (data if isinstance(data, list) else [data]) if isinstance(e, dict)]
    found: list[str] = []
    for entry in entries:
        notes = entry.get("notifications")
        found += [str(n.get("message") or "") for n in (notes if isinstance(notes, list) else []) if isinstance(n, dict)]
    for entry in entries:
        nodes = [n for n in entry.get("nodes") or [] if isinstance(n, dict)] if isinstance(entry.get("nodes"), list) else []
        for node in nodes:
            found += _node_findings(node)
        names = {str(n.get("ip_address")): str(n.get("hostname")) for n in nodes if n.get("ip_address") and n.get("hostname")}
        found += _group_findings(entry.get("groups"), names)
    out: list[str] = []
    for raw in found:
        message = " ".join(raw.split())[:NOTE_CHARS]
        if message and message not in out:
            out.append(message)
    return tuple(out[:MAX_NOTES])


def _result(name: ProbeName, status: int | None, category: str, notes: tuple[str, ...] = ()) -> ProbeResult:
    return ProbeResult(name, category in _PASSING, status, category, DETAIL_KEYS[category], notes)


def probe_pce(client: PceClient, deployment: DeploymentType) -> list[ProbeResult]:
    out: list[ProbeResult] = []
    for name, path, accepted in (
        (ProbeName.NOOP, "/noop", None),
        (ProbeName.HEALTH, "/health", (200,)),
        (ProbeName.NODE_AVAILABLE, "/node_available", (200, 202)),
    ):
        try:
            r = client.request("GET", path, org_scoped=False, timeout=10)
        except PceTransportError as exc:
            out.append(_result(name, None, exc.kind))
            return out
        category = pce_probe_category(r.status) if accepted is None else _endpoint_category(r.status, accepted)
        notes: tuple[str, ...] = ()
        if category == "ok" and name is ProbeName.HEALTH:
            text = r.body.decode("utf-8", errors="replace")
            body = health_status_from_body(text)
            if body == "":
                category = "health_unknown"
            elif body in _HEALTH_BAD_ORDER:
                category = "resource_warning" if body == "warning" and is_resource_warning(text) else body
                notes = health_notes_from_body(text)
        out.append(_result(name, r.status, category, notes))
        if category not in _PASSING or deployment is DeploymentType.SAAS:
            return out
    return out
