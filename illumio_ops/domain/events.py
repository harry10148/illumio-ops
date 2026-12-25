"""Turn one PCE audit event into an EventRecord."""
from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from ipaddress import IPv6Address, ip_address
from typing import Any

from illumio_ops.domain.flows import FlowShapeError, parse_time
from illumio_ops.domain.values import PrecursorKind, TamperClassification

# created_by carries one of these; for agent events the PCE sends both agent and ven,
# and the VEN href is the one that leads to a workload.
_CREATOR_ORDER = ("ven", "agent", "user", "service_account", "system")


class EventShapeError(ValueError):
    pass


@dataclass(frozen=True)
class EventRecord:
    href: str
    event_type: str
    severity: str | None
    status: str | None
    timestamp: datetime
    created_by_kind: str | None
    created_by_name: str | None
    created_by_href: str | None
    workload_href: str | None
    tamper_classification: str | None  # TamperClassification value, or the PCE's text if new
    raw_json: str


def _classification(raw: Mapping[str, Any]) -> str | None:
    for n in raw.get("notifications") or []:
        info = n.get("info") if isinstance(n, Mapping) else None
        value = info.get("event_classification") if isinstance(info, Mapping) else None
        if isinstance(value, str) and value:
            try:
                return TamperClassification(value)
            except ValueError:
                return value
    return None


def normalize_event(raw: Mapping[str, Any]) -> EventRecord:
    href, event_type = raw.get("href"), raw.get("event_type")
    if not isinstance(href, str) or not href or not isinstance(event_type, str) or not event_type:
        raise EventShapeError("missing href or event_type")
    try:
        ts = parse_time(raw.get("timestamp"))
    except FlowShapeError as exc:
        raise EventShapeError(str(exc)) from None
    kind = name = creator_href = None
    created_by = raw.get("created_by")
    if isinstance(created_by, Mapping):
        for k in _CREATOR_ORDER:
            v = created_by.get(k)
            if isinstance(v, Mapping):
                kind = k
                name = v.get("hostname") or v.get("username") or v.get("name")
                creator_href = v.get("href")
                break
    return EventRecord(
        href=href, event_type=event_type,
        severity=raw.get("severity"), status=raw.get("status"), timestamp=ts,
        created_by_kind=kind, created_by_name=name, created_by_href=creator_href,
        workload_href=None,
        tamper_classification=_classification(raw) if event_type == "agent.tampering" else None,
        raw_json=json.dumps(raw, separators=(",", ":"), ensure_ascii=False),
    )


@dataclass(frozen=True)
class Caller:
    """Who made the request behind an event, as far as the PCE says. A refused one names nobody (created_by is the
    system): the address it came from, and the key or the user name it was tried with, are all there is to find its
    maker by (.135, 2026-12-25: 432 refused calls a day, and an alert that said only how many)."""
    address: str | None = None
    account: str | None = None  # the user name a sign-in that failed was tried with, as it was typed
    api_key: str | None = None  # the key's id, never its secret
    call: str | None = None     # "GET /workloads"


_ORG_PATH = re.compile(r"^/api/v\d+(?:/orgs/\d+)?(?=/|$)")
_TYPED_CHARS = 80


def _typed(value: object) -> str | None:
    """A value whoever made the request may have chosen, as one short line of printable text."""
    if not isinstance(value, str):
        return None
    text = "".join(c for c in " ".join(value.split()) if c.isprintable())
    return (text if len(text) <= _TYPED_CHARS else f"{text[:_TYPED_CHARS - 1]}…") or None


def event_caller(raw: Mapping[str, Any]) -> Caller:
    """The PCE keeps these under action, action.info or notifications[].info, by the kind of event (lab and NFR,
    2026-12-25)."""
    def part(node: Any, key: str) -> Mapping[str, Any]:
        found = node.get(key) if isinstance(node, Mapping) else None
        return found if isinstance(found, Mapping) else {}

    action, notes = part(raw, "action"), raw.get("notifications")
    infos = [part(n, "info") for n in notes] if isinstance(notes, list) else []
    places = (action, part(action, "info"), *infos)

    def first(key: str) -> str | None:
        return next((v for p in places if (v := _typed(p.get(key)))), None)

    def address() -> str | None:
        """An address, whatever else the PCE may write in its place ("FILTERED" for its own). Without an IPv6 zone
        ("fe80::1%eth0"): what follows the % can be any text."""
        for p in places:
            try:
                found = ip_address(str(p.get("src_ip")))
            except ValueError:
                continue
            return str(IPv6Address(int(found)) if found.version == 6 else found)
        return None

    endpoint = first("api_endpoint")
    call = " ".join(x for x in (first("api_method"), _ORG_PATH.sub("", endpoint) or "/") if x) if endpoint else None
    account = next((u for i in infos if (u := _typed(part(i, "associated_user").get("supplied_username")))), None)
    return Caller(address=address(), account=account, api_key=first("api_key_id"), call=call)


CALLERS_SHOWN = 3  # addresses an alert names, and accounts, keys and calls of each


def callers_of(callers: Iterable[Caller]) -> tuple[list[dict[str, Any]], int]:
    """An alert's requests by the address they came from, the busiest first; and how many more addresses there were."""
    by: dict[str, list[Caller]] = {}
    for c in callers:
        if c.address:
            by.setdefault(c.address, []).append(c)

    def most(values: Iterable[str | None]) -> list[str]:
        return [v for v, _ in Counter(v for v in values if v).most_common(CALLERS_SHOWN)]

    ranked = sorted(by.items(), key=lambda x: (-len(x[1]), x[0]))
    return [{"address": address, "count": len(own), "accounts": most(c.account for c in own),
             "api_keys": most(c.api_key for c in own), "calls": most(c.call for c in own)}
            for address, own in ranked[:CALLERS_SHOWN]], max(0, len(ranked) - CALLERS_SHOWN)


HostRef = tuple[str | None, str | None, str | None]  # (VEN href, workload href, hostname) of one host


@dataclass(frozen=True)
class EventHosts:
    ven_hrefs: frozenset[str]
    workload_hrefs: frozenset[str]
    hostnames: frozenset[str]
    entities: tuple[HostRef, ...] = ()  # each host as the event names it, to be resolved on its own


def _hosts(cb: Mapping[str, Any], resource_changes: list[Any], *, online_lost_only: bool) -> EventHosts:
    vens, wls, names = set(), set(), set()
    entities: list[HostRef] = []
    sender: tuple[str | None, str | None] = (None, None)
    for kind in ("ven", "agent"):
        entry = cb.get(kind) if isinstance(cb.get(kind), Mapping) else None
        if entry:
            if kind == "ven" and entry.get("href"):
                vens.add(str(entry["href"]))
                sender = (str(entry["href"]), sender[1])
            if entry.get("hostname"):
                names.add(str(entry["hostname"]))
                sender = (sender[0], sender[1] or str(entry["hostname"]))
    if sender != (None, None):
        entities.append((sender[0], None, sender[1]))
    for change in resource_changes:
        if not isinstance(change, Mapping):
            continue
        wl = (change.get("resource") or {}).get("workload") if isinstance(change.get("resource"), Mapping) else None
        if not isinstance(wl, Mapping):
            continue
        online = ((change.get("changes") or {}).get("online") or {}) if isinstance(change.get("changes"), Mapping) else {}
        if online_lost_only and not (online.get("before") is True and online.get("after") is False):
            continue
        if wl.get("href"):
            wls.add(str(wl["href"]))
        if wl.get("hostname"):
            names.add(str(wl["hostname"]))
        if wl.get("href") or wl.get("hostname"):
            entities.append((None, str(wl["href"]) if wl.get("href") else None,
                             str(wl["hostname"]) if wl.get("hostname") else None))
    return EventHosts(frozenset(vens), frozenset(wls), frozenset(names), tuple(entities))


def event_hosts(raw: Mapping[str, Any]) -> EventHosts:
    """The hosts an event is about, in the shapes events carry them: created_by.ven / created_by.agent (VEN-sent
    events), resource_changes[].resource.workload (system tasks such as the offline check) and
    notifications[].info.ven (the missed-heartbeats check)."""
    cb = raw.get("created_by") if isinstance(raw.get("created_by"), Mapping) else {}
    changes = raw.get("resource_changes") if isinstance(raw.get("resource_changes"), list) else []
    found = _hosts(cb or {}, changes or [], online_lost_only=False)
    # The missed-heartbeats check names its VEN in neither: created_by is the system and resource_changes is empty;
    # the host is under notifications[].info.ven (lab, 2026-11-15 — its alert named no host).
    vens, names, entities = set(found.ven_hrefs), set(found.hostnames), list(found.entities)
    for note in raw.get("notifications") or []:
        info = note.get("info") if isinstance(note, Mapping) else None
        ven = info.get("ven") if isinstance(info, Mapping) else None
        if not isinstance(ven, Mapping) or not (ven.get("href") or ven.get("hostname")):
            continue
        href = str(ven["href"]) if ven.get("href") else None
        name = str(ven["hostname"]) if ven.get("hostname") else None
        if href:
            vens.add(href)
        if name:
            names.add(name)
        if (href, None, name) not in entities:
            entities.append((href, None, name))
    return EventHosts(frozenset(vens), found.workload_hrefs, frozenset(names), tuple(entities))


PRECURSOR_EVENT_TYPES: Mapping[str, PrecursorKind] = {
    "agent.tampering": PrecursorKind.TAMPER,
    "agent.suspend": PrecursorKind.SUSPEND,
    "system_task.agent_offline_check": PrecursorKind.OFFLINE,
}


def precursor_of(raw: Mapping[str, Any]) -> tuple[PrecursorKind, EventHosts, bool] | None:
    """(kind, hosts, signal-type) when the event is a lateral-movement precursor (spec §6.5.1 前兆): an offline
    check counts only for the workloads it took offline."""
    kind = PRECURSOR_EVENT_TYPES.get(str(raw.get("event_type")))
    if kind is None:
        return None
    cb = raw.get("created_by") if isinstance(raw.get("created_by"), Mapping) else {}
    changes = raw.get("resource_changes") if isinstance(raw.get("resource_changes"), list) else []
    hosts = _hosts(cb or {}, changes or [], online_lost_only=kind is PrecursorKind.OFFLINE)
    if kind is PrecursorKind.OFFLINE and not hosts.workload_hrefs:
        return None
    return kind, hosts, _classification(raw) == TamperClassification.SIGNAL
