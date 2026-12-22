"""Turn one PCE traffic-flow record into a FlowRecord, and decide when two records are the
same connection reported by both ends.

Field mapping measured on LAB-PCE 26.2.20 (spec §6.6). process_name / user_name belong to the
reporting side (F10): outbound = the initiator, inbound = the serving process.
"""
from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, TypeVar

from illumio_ops.domain.identity import normalize_process
from illumio_ops.domain.values import FlowDirection

# Two records of one connection: same 4-tuple, opposite direction, and time ranges that overlap
# or sit at most this far apart (F11: 150 of 154 pairs overlapped; first_detected rarely matches).
PAIRING_MAX_GAP_SECONDS = 600

# Who reported a record: the PCE's client_type (lab 26.2.20, SaaS 26.30; its documentation names no values). A VEN
# ("server", "endpoint") knows the direction of what it reports. Flow ingest ("flowlink": NetFlow, IPFIX or sFlow an
# exporter sends) does not: it has a record for each direction of a connection (domain/echo.py), and a copy of what a
# VEN at either end reported. Any other value is taken as reported, as a VEN's is.
INGEST_CLIENT = "flowlink"
# The PCE's boundary_decision values that say a Deny Rule (or an Override Deny) is why the flow is not allowed
# (REST API 25.2/26.1: traffic query boundary_decisions). A flow not allowed without the field: no allow rule matched it.
# blocked_non_illumio_rule (a firewall rule Illumio did not write) and any value not known here are no Deny Rule of
# the policy: a report counts them among the reasons it cannot name (services/flowsource.py: UNSURE_REASON_SQL).
DENY_REASONS = ("blocked", "override_deny_rule")


class FlowShapeError(ValueError):
    """A record without the fields every flow has; it is skipped and counted, never guessed."""


@dataclass(frozen=True)
class FlowRecord:
    direction: FlowDirection
    src_ip: str
    dst_ip: str
    src_href: str | None
    dst_href: str | None
    src_hostname: str | None
    dst_hostname: str | None
    src_managed: bool
    dst_managed: bool
    src_mode: str | None
    dst_mode: str | None
    src_labels: tuple[tuple[str, str], ...]
    dst_labels: tuple[tuple[str, str], ...]
    port: int | None
    proto: int
    own_process: str | None
    own_user: str | None
    windows_service: str | None
    policy_decision: str
    first_detected: datetime
    last_detected: datetime
    num_connections: int
    bytes_in: int | None
    bytes_out: int | None
    state: str | None
    transmission: str | None
    network_href: str | None
    client_type: str | None = None  # None: the PCE did not say (a record stored before 6.18.0 has none)
    # The PCE's boundary_decision: '' when it gave none (no allow rule matched); None: not recorded (a record stored
    # before 6.19.8 has none), which is not "no Deny Rule".
    boundary_decision: str | None = None

    @property
    def ingest(self) -> bool:
        return ingested(self.client_type, state=self.state, decision=self.policy_decision,
                        own_process=self.own_process)


def ingested(client_type: str | None, *, state: str | None, decision: str, own_process: str | None) -> bool:
    """Whether flow ingest reported the record. Without client_type (stored before 6.18.0, or a PCE that leaves it out)
    by what ingested records look like: a snapshot without a decision or a process of its own end (lab .106,
    2026-12-09: 577 of 582 such records were flowlink's, the other 5 an idle VEN's; every flowlink record was one)."""
    if client_type is not None:
        return client_type == INGEST_CLIENT
    return state == "snapshot" and decision == "unknown" and not own_process


def parse_time(value: Any) -> datetime:
    """PCE timestamps are ISO 8601 with Z; the result is always aware UTC."""
    if not isinstance(value, str) or not value:
        raise FlowShapeError("missing timestamp")
    try:
        dt = datetime.fromisoformat(value)  # 3.11+ reads the trailing Z
    except ValueError:
        raise FlowShapeError("unreadable timestamp") from None
    if dt.tzinfo is None:
        raise FlowShapeError("timestamp without a time zone")
    return dt.astimezone(UTC)


def _side(raw: Mapping[str, Any], name: str) -> tuple[str, Mapping[str, Any]]:
    side = raw.get(name)
    if not isinstance(side, Mapping) or not isinstance(side.get("ip"), str) or not side["ip"]:
        raise FlowShapeError(f"missing {name}.ip")
    wl = side.get("workload")
    empty: Mapping[str, Any] = {}
    return side["ip"], wl if isinstance(wl, Mapping) else empty


def _labels(wl: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    out = {(str(lb["key"]), str(lb["value"])) for lb in wl.get("labels") or []
           if isinstance(lb, Mapping) and lb.get("key") is not None and lb.get("value") is not None}
    return tuple(sorted(out))


# A decision's weight, the stricter the higher: a connection's is the stricter of its two VENs' (flow db 0025).
STRICTNESS = {"unknown": 0, "allowed": 1, "potentially_blocked": 2, "blocked": 3}


def strictest(decisions: Iterable[tuple[str, str | None]]) -> tuple[str, str | None]:
    """The (policy decision, boundary decision) of a connection from those its records carry; the first of equals."""
    return max(decisions, key=lambda d: STRICTNESS.get(d[0], 0))


def _bytes(raw: Mapping[str, Any]) -> tuple[int | None, int | None]:
    # An open connection's snapshots each carry the bytes since it opened, added up: no amount (flow db 0025).
    if raw.get("state") == "snapshot":
        return None, None
    bi, bo = raw.get("dst_bi"), raw.get("dst_bo")
    bi = bi if isinstance(bi, int) and not isinstance(bi, bool) else None
    bo = bo if isinstance(bo, int) and not isinstance(bo, bool) else None
    # The PCE reports 0/0 on records that carry no byte data (the other end of the same
    # connection shows the real numbers); a connection that happened moved some bytes.
    if not bi and not bo:
        return None, None
    return bi, bo


def normalize_flow(raw: Mapping[str, Any]) -> FlowRecord:
    src_ip, src_wl = _side(raw, "src")
    dst_ip, dst_wl = _side(raw, "dst")
    try:
        direction = FlowDirection(raw["flow_direction"])
    except (KeyError, ValueError):
        raise FlowShapeError("missing or unknown flow_direction") from None
    decision = raw.get("policy_decision")
    if not isinstance(decision, str) or not decision:
        raise FlowShapeError("missing policy_decision")
    tr = raw.get("timestamp_range")
    if not isinstance(tr, Mapping):
        raise FlowShapeError("missing timestamp_range")
    first, last = parse_time(tr.get("first_detected")), parse_time(tr.get("last_detected"))
    svc_raw = raw.get("service")
    svc: Mapping[str, Any] = svc_raw if isinstance(svc_raw, Mapping) else {}
    proto = svc.get("proto")
    if not isinstance(proto, int) or isinstance(proto, bool):
        raise FlowShapeError("missing service.proto")
    port = svc.get("port")
    bytes_in, bytes_out = _bytes(raw)
    conns = raw.get("num_connections")
    net_raw = raw.get("network")
    network: Mapping[str, Any] = net_raw if isinstance(net_raw, Mapping) else {}
    return FlowRecord(
        direction=direction,
        src_ip=src_ip, dst_ip=dst_ip,
        src_href=src_wl.get("href") or None, dst_href=dst_wl.get("href") or None,
        # a Kubernetes Workload comes with hostname null and its name (lab 2026-10-31)
        src_hostname=src_wl.get("hostname") or src_wl.get("name") or None,
        dst_hostname=dst_wl.get("hostname") or dst_wl.get("name") or None,
        src_managed=bool(src_wl.get("managed")), dst_managed=bool(dst_wl.get("managed")),
        src_mode=src_wl.get("enforcement_mode") or None, dst_mode=dst_wl.get("enforcement_mode") or None,
        src_labels=_labels(src_wl), dst_labels=_labels(dst_wl),
        port=port if isinstance(port, int) and not isinstance(port, bool) else None,
        proto=proto,
        own_process=normalize_process(svc.get("process_name")),
        own_user=svc.get("user_name") or None,
        windows_service=svc.get("windows_service_name") or None,
        policy_decision=decision.strip().lower(),
        first_detected=first, last_detected=last,
        num_connections=conns if isinstance(conns, int) and conns >= 0 else 0,
        bytes_in=bytes_in, bytes_out=bytes_out,
        state=raw.get("state") or None,
        transmission=raw.get("transmission") or None,
        network_href=network.get("href") or None,
        client_type=_client_type(raw),
        boundary_decision=_boundary_decision(raw),
    )


def _client_type(raw: Mapping[str, Any]) -> str | None:
    value = raw.get("client_type")
    return value.strip().lower() or None if isinstance(value, str) else None


def _boundary_decision(raw: Mapping[str, Any]) -> str | None:
    """'' when the record carries none (the PCE leaves the field out when no Deny Rule decided: lab and NFR,
    2026-12-10); a value of another type is not read as one, and stays not recorded."""
    value = raw.get("boundary_decision")
    if value is None:
        return ""
    return value.strip().lower() if isinstance(value, str) else None


def record_key(r: FlowRecord) -> str:
    """Identity of one PCE record: the same record re-pulled later maps to the same key."""
    parts = [r.direction.value, r.src_ip, r.dst_ip, str(r.port), str(r.proto),
             r.first_detected.isoformat()]
    # 128 bits: no collision in any realistic store, half the index size of a full sha256 hex.
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:32]


def ranges_within(a_first: datetime, a_last: datetime, b_first: datetime, b_last: datetime,
                  max_gap_seconds: int = PAIRING_MAX_GAP_SECONDS) -> bool:
    """True when two [first, last] ranges overlap or lie at most max_gap_seconds apart."""
    gap = max(a_first, b_first) - min(a_last, b_last)
    return gap.total_seconds() <= max_gap_seconds


def same_connection(a: FlowRecord, b: FlowRecord, *, max_gap_seconds: int = PAIRING_MAX_GAP_SECONDS) -> bool:
    if a.direction == b.direction:
        return False
    if (a.src_ip, a.dst_ip, a.port, a.proto) != (b.src_ip, b.dst_ip, b.port, b.proto):
        return False
    return ranges_within(a.first_detected, a.last_detected, b.first_detected, b.last_detected, max_gap_seconds)


def _larger(a: int | None, b: int | None) -> int | None:
    known = [v for v in (a, b) if v is not None]
    return max(known) if known else None


def merge_sightings(a: FlowRecord, b: FlowRecord) -> FlowRecord:
    """Two copies of one PCE record (same record_key, e.g. from both halves of a split window):
    counters only grow, a known byte count is never replaced by none, the later copy wins the rest. A VEN's record
    and an ingested one can share a key (lab .106, one day: 90 of 27 799 keys, first seen in the same second): that
    is no copy but the connection reported twice, and the VEN's record is kept as it came (connections())."""
    if a.ingest != b.ingest:
        return b if a.ingest else a
    later, earlier = (b, a) if b.last_detected >= a.last_detected else (a, b)
    return replace(
        later,
        num_connections=max(a.num_connections, b.num_connections),
        bytes_in=_larger(a.bytes_in, b.bytes_in),
        bytes_out=_larger(a.bytes_out, b.bytes_out),
        own_process=later.own_process or earlier.own_process,
        own_user=later.own_user or earlier.own_user,
    )


T = TypeVar("T")


def connections(records: Sequence[T], *, outbound: Callable[[T], bool], span: Callable[[T], tuple[datetime, datetime]],
                ingest: Callable[[T], bool]) -> list[tuple[T, T | None, list[T]]]:
    """The connections among one 4-tuple's records, given in (first_detected, record_key) order, as (primary, partner,
    copies). The records a VEN reported pair first: every outbound record takes the first unmatched inbound record
    within the pairing gap, the rest stand alone, and the primary is the outbound record of a pair. An ingested record
    within the pairing gap of a record a VEN reported is that connection's copy (an exporter saw what the VEN
    reported): it joins the first such connection and is never its primary, so the connection counts once, as the VEN
    reported it. The ingested records left pair among themselves the same way (lab .106: every flowlink record with a
    VEN's of its tuple overlapped it in time)."""
    def pair(items: list[T]) -> list[tuple[T, T | None, list[T]]]:
        outs = [x for x in items if outbound(x)]
        ins = [x for x in items if not outbound(x)]
        used: set[int] = set()
        res: list[tuple[T, T | None, list[T]]] = []
        for o in outs:
            partner = None
            for idx, i in enumerate(ins):
                if idx not in used and ranges_within(*span(o), *span(i)):
                    used.add(idx)
                    partner = i
                    break
            res.append((o, partner, []))
        res.extend((i, None, []) for idx, i in enumerate(ins) if idx not in used)
        return res

    out = pair([r for r in records if not ingest(r)])
    rest: list[T] = []
    for r in records:
        if not ingest(r):
            continue
        home = next((c for c in out if any(ranges_within(*span(r), *span(m)) for m in (c[0], c[1]) if m is not None)),
                    None)
        if home is None:
            rest.append(r)
        else:
            home[2].append(r)
    return out + pair(rest)


def group_pairs(records: list[FlowRecord]) -> list[tuple[FlowRecord, FlowRecord | None]]:
    """(primary, partner) per connection, decided like the flow store does it (connections()). An ingested copy of a
    connection a VEN reported is no connection of its own: it is left out."""
    by_tuple: dict[tuple[str, str, int | None, int], list[FlowRecord]] = {}
    for r in records:
        by_tuple.setdefault((r.src_ip, r.dst_ip, r.port, r.proto), []).append(r)
    out: list[tuple[FlowRecord, FlowRecord | None]] = []
    for group in by_tuple.values():
        group.sort(key=lambda r: (r.first_detected, record_key(r)))
        out.extend((p, q) for p, q, _ in connections(group, outbound=lambda r: r.direction is FlowDirection.OUTBOUND,
                                                     span=lambda r: (r.first_detected, r.last_detected),
                                                     ingest=lambda r: r.ingest))
    return out
