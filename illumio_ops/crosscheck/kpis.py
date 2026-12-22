"""Report KPIs recomputed from raw PCE data, written here from the definitions in the spec's appendix A — not by calling
the report builders. Pure functions over parsed PCE records and events; reports.py does the reading.

Every KPI of appendix A is listed in KPI_KEYS. The ones this version recomputes are RECOMPUTED; every other one has
its one-line reason in REASONS and is reported as unchecked, never left out.
"""
from __future__ import annotations

import ipaddress
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

# ── appendix A: every KPI, and why the ones not recomputed are not ───────────

KPI_KEYS: dict[str, tuple[str, ...]] = {
    "weekly_overview": ("critical_high_findings", "new_alerts", "vens_not_online", "pb_connections",
                        "critical_high_alerts", "new_connections", "provisions"),
    "lateral_posture": ("assets_reachable", "pivots", "cross_env", "new_detections", "high_critical_detections",
                        "detection_alerts", "failed_deliveries", "known_alerts"),
    "new_connections": ("new", "admin", "critical", "unmanaged_source", "unm_total", "unm_private",
                        "unm_admin_sources", "unm_public"),
    "traffic": ("critical_high_findings", "flows", "connections", "pb_connections", "sources", "destinations",
                "managed_hosts", "hosts_missing_labels", "apps", "cross_env_connections"),
    "security_risk": ("maturity", "enforced_hosts_pct", "allowed_pct", "pb_connections", "blocked_connections",
                      "unmanaged_connections", "admin_open_connections", "critical_high_findings",
                      "ransomware_protected_pct", "rw_rated_hosts", "rw_priority", "rw_safe_to_block",
                      "rw_suspicious", "rw_contradictions", "rw_unprotected"),
    "app_summary": ("inbound_connections", "outbound_connections", "intra_connections", "allowed_pct", "pb_connections",
                    "hosts", "enforced_hosts_pct"),
    "ven_status": ("managed", "online", "not_online", "lost_24h", "lost_48h", "long_offline", "status_unknown", "sync_problems",
                   "unexplained_tamper"),
    "audit": ("total", "high_risk", "auth_failed", "authz_denied", "policy_provisions", "draft_changes",
              "agent_security", "actors", "source_ips"),
    "policy_usage": ("rules", "used", "unused", "disabled", "deny_hit", "no_rule", "rhc_hit", "rhc_zero",
                     "rhc_no_record"),
    "policy_diff": ("total", "high", "rule_sets", "rules", "objects", "other_pending"),
    "readiness": ("apps", "ready", "near", "partly", "held_back", "overall", "predicted_blocked"),
    "custom": (),
}

RECOMPUTED: dict[str, frozenset[str]] = {
    "audit": frozenset({"total", "high_risk", "auth_failed", "authz_denied", "policy_provisions", "draft_changes",
                        "agent_security", "actors"}),
    "traffic": frozenset({"sources", "destinations"}),
    "new_connections": frozenset({"unm_total", "unm_private", "unm_public"}),
    "weekly_overview": frozenset({"provisions"}),
    "policy_usage": frozenset({"used", "unused", "deny_hit", "no_rule"}),
    "readiness": frozenset({"predicted_blocked"}),
}

_NO = "not recomputable: "
_LATER = "partly recomputable, not in this version: "
_OWN = _NO + "this system's own analysis or score, not PCE data"
_ALERTS = _NO + "this system's own alert records (event-rule alerts are checked in the alerts area)"
_NOW = _LATER + "inventory state; only today's PCE state could be compared"
_PAIR = _LATER + "needs this system's pairing of flow records reimplemented and checked first"
_ADMIN = _LATER + "needs the management-port list (built-in, PCE admin services and settings)"
_POLICY_NOW = _LATER + "the policy as it was when the report ran; only today's policy could be compared"
_RHC = _NO + "the PCE's Rule Hit Count report needs POST /reports, a write this tool may not make"

REASONS: dict[tuple[str, str], str] = {
    ("weekly_overview", "new_alerts"): _ALERTS,
    ("weekly_overview", "critical_high_alerts"): _ALERTS,
    ("weekly_overview", "vens_not_online"): _NOW,
    ("weekly_overview", "pb_connections"): _PAIR,
    ("weekly_overview", "new_connections"): _LATER + "the connection baseline's first sightings since install",
    **{("lateral_posture", k): _NO + "this system's exposure graph and detectors"
       for k in KPI_KEYS["lateral_posture"]},
    ("new_connections", "new"): _LATER + "the connection baseline's first sightings since install",
    ("new_connections", "admin"): _LATER + "the connection baseline, and the management-port list",
    ("new_connections", "critical"): _LATER + "the connection baseline, and the critical-asset selector",
    ("new_connections", "unmanaged_source"): _LATER + "the connection baseline's first sightings since install",
    ("new_connections", "unm_admin_sources"): _ADMIN,
    ("traffic", "flows"): _LATER + "the store's record count after re-pulls and merges (appendix A.17 item 3)",
    ("traffic", "connections"): _PAIR,
    ("traffic", "pb_connections"): _PAIR,
    ("traffic", "critical_high_findings"): _NO + "this system's rule engine",
    ("security_risk", "maturity"): _OWN,
    ("security_risk", "critical_high_findings"): _NO + "this system's rule engine",
    ("weekly_overview", "critical_high_findings"): _NO + "this system's rule engine",
    ("security_risk", "enforced_hosts_pct"): _NOW,
    ("security_risk", "ransomware_protected_pct"): _NOW,
    ("security_risk", "allowed_pct"): _PAIR,
    ("security_risk", "pb_connections"): _PAIR,
    ("security_risk", "blocked_connections"): _PAIR,
    ("security_risk", "unmanaged_connections"): _PAIR,
    ("security_risk", "admin_open_connections"): _ADMIN,
    ("security_risk", "rw_rated_hosts"): _NOW,
    **{("security_risk", k): _NO + "this system's ransomware classification"
       for k in ("rw_priority", "rw_safe_to_block", "rw_suspicious", "rw_contradictions", "rw_unprotected")},
    ("traffic", "managed_hosts"): _NOW,
    ("traffic", "hosts_missing_labels"): _NOW,
    ("traffic", "apps"): _PAIR,
    ("traffic", "cross_env_connections"): _PAIR,
    **{("app_summary", k): _PAIR for k in ("inbound_connections", "outbound_connections", "intra_connections",
                                            "allowed_pct", "pb_connections")},
    ("app_summary", "hosts"): _NOW,
    ("app_summary", "enforced_hosts_pct"): _NOW,
    **{("ven_status", k): _NOW for k in KPI_KEYS["ven_status"] if k != "unexplained_tamper"},
    ("ven_status", "unexplained_tamper"): _NO + "this system's tamper analysis",
    ("audit", "source_ips"): _LATER + "the source address paths are this system's heuristic",
    ("policy_usage", "rules"): _POLICY_NOW,
    ("policy_usage", "disabled"): _POLICY_NOW,
    ("policy_usage", "rhc_hit"): _RHC,
    ("policy_usage", "rhc_zero"): _RHC,
    ("policy_usage", "rhc_no_record"): _RHC,
    ("policy_diff", "high"): _NO + "this system's risk rules",
    **{("policy_diff", k): _POLICY_NOW for k in ("total", "rule_sets", "rules", "objects", "other_pending")},
    ("readiness", "apps"): _PAIR,
    **{("readiness", k): _NO + "this system's readiness score" for k in ("ready", "near", "partly", "held_back", "overall")},
}


def reason(report_type: str, key: str) -> str | None:
    """None when this version recomputes the KPI; otherwise why not."""
    if key in RECOMPUTED.get(report_type, frozenset()):
        return None
    return REASONS.get((report_type, key), "not in the spec's appendix A: not checked")


# ── flow records ─────────────────────────────────────────────────────────────

PAIRING_GAP = timedelta(seconds=600)
LONG_RECORD = timedelta(days=2)  # a record longer than this is a weekly one: older traffic the PCE keeps by the week


@dataclass(frozen=True)
class Draft:
    decision: str
    allow: tuple[str, ...]
    deny: tuple[str, ...]  # enforcement boundaries (Deny Rules)
    override: tuple[str, ...]


@dataclass(frozen=True)
class Flow:
    direction: str  # "outbound" | "inbound"
    src_ip: str
    dst_ip: str
    src_href: str | None
    dst_href: str | None
    src_managed: bool
    dst_managed: bool
    port: int | None
    proto: int
    decision: str
    first: datetime
    last: datetime
    connections: int
    draft: Draft | None
    state: str | None = None
    client_type: str | None = None  # who reported it; None: the PCE did not say
    process: bool = False  # the record names a process of its own end

    @property
    def ingest(self) -> bool:
        """Flow ingest reported it ("flowlink"); unsaid, a snapshot without a decision or a process."""
        if self.client_type is not None:
            return self.client_type == "flowlink"
        return self.state == "snapshot" and self.decision == "unknown" and not self.process

    @property
    def identity(self) -> tuple[str, str, str, int | None, int, datetime]:
        """One PCE record: the same record read again (a split window, a neighbouring day) is the same."""
        return (self.direction, self.src_ip, self.dst_ip, self.port, self.proto, self.first)

    @property
    def src_key(self) -> str:
        return self.src_href or f"ip:{self.src_ip}"

    @property
    def dst_key(self) -> str:
        return self.dst_href or f"ip:{self.dst_ip}"


def _time(v: Any) -> datetime | None:
    if not isinstance(v, str):
        return None
    try:
        t = datetime.fromisoformat(v)
    except ValueError:
        return None
    return t.astimezone(UTC) if t.tzinfo is not None else None


def _hrefs(items: Any) -> tuple[str, ...]:
    return tuple(str(i["href"]) for i in items or () if isinstance(i, Mapping) and i.get("href"))


def parse_flow(raw: Mapping[str, Any], *, draft: bool = False) -> Flow | None:
    """A traffic record from the PCE's JSON, or None without the fields every record has."""
    src, dst = raw.get("src"), raw.get("dst")
    svc, tr = raw.get("service"), raw.get("timestamp_range")
    if not (isinstance(src, Mapping) and isinstance(dst, Mapping) and isinstance(svc, Mapping)
            and isinstance(tr, Mapping)):
        return None
    sip, dip, proto = src.get("ip"), dst.get("ip"), svc.get("proto")
    direction, decision = raw.get("flow_direction"), raw.get("policy_decision")
    first, last = _time(tr.get("first_detected")), _time(tr.get("last_detected"))
    if (not isinstance(sip, str) or not sip or not isinstance(dip, str) or not dip or not isinstance(proto, int)
            or isinstance(proto, bool) or direction not in ("outbound", "inbound") or not isinstance(decision, str)
            or not decision or first is None or last is None):
        return None
    sw, dw = src.get("workload"), dst.get("workload")
    swl: Mapping[str, Any] = sw if isinstance(sw, Mapping) else {}
    dwl: Mapping[str, Any] = dw if isinstance(dw, Mapping) else {}
    port = svc.get("port")
    conns = raw.get("num_connections")
    d = None
    if draft:
        d = Draft(decision=str(raw.get("draft_policy_decision") or "unknown").strip().lower(),
                  allow=_hrefs(raw.get("rules")), deny=_hrefs(raw.get("enforcement_boundaries")),
                  override=_hrefs(raw.get("override_deny_rules")))
    return Flow(direction=direction, src_ip=sip, dst_ip=dip, src_href=swl.get("href") or None,
                dst_href=dwl.get("href") or None, src_managed=bool(swl.get("managed")),
                dst_managed=bool(dwl.get("managed")),
                port=port if isinstance(port, int) and not isinstance(port, bool) else None, proto=proto,
                decision=decision.strip().lower(), first=first, last=last,
                connections=conns if isinstance(conns, int) and not isinstance(conns, bool) and conns >= 0 else 0,
                draft=d, state=raw.get("state") if isinstance(raw.get("state"), str) else None,
                client_type=ct.strip().lower() or None if isinstance(ct := raw.get("client_type"), str) else None,
                process=bool(svc.get("process_name")))


ECHO_WINDOW = timedelta(minutes=10)


def without_echoes(flows: Iterable[Flow], recurrence: Callable[[str, int, int], int]) -> list[Flow]:
    """The records that are no echo, by the definition the store applies (its own code is not called: this is the
    check of it). Only a record flow ingest reported between two addresses, on TCP or UDP, can be one. It is not when
    a VEN reported its own 4-tuple within ten minutes of it (it is a copy: pair() leaves it out). It is when a VEN
    reported the opposite way between the two addresses within ten minutes, on another port, not blocked. With
    neither, it is when
    within ten minutes there is a record the opposite way on another port that is more its source's service than its
    own port is its destination's. recurrence: that score, from the store's days per destination port."""
    flows = list(flows)
    seen: dict[tuple[str, str, int, int], list[tuple[datetime, datetime]]] = {}
    by_ven: dict[tuple[str, str, int, int], list[tuple[datetime, datetime]]] = {}
    answered: dict[tuple[str, str, int, int], list[tuple[datetime, datetime]]] = {}
    for f in flows:
        if f.port is not None:
            seen.setdefault((f.src_ip, f.dst_ip, f.proto, f.port), []).append((f.first, f.last))
            if not f.ingest:
                by_ven.setdefault((f.src_ip, f.dst_ip, f.proto, f.port), []).append((f.first, f.last))
                if f.decision != "blocked":
                    answered.setdefault((f.src_ip, f.dst_ip, f.proto, f.port), []).append((f.first, f.last))
    ports: dict[tuple[str, str, int], list[int]] = {}
    for src, dst, proto, port in seen:
        ports.setdefault((src, dst, proto), []).append(port)

    def near(spans: list[tuple[datetime, datetime]], lo: datetime, hi: datetime) -> bool:
        return any(first <= hi and last >= lo for first, last in spans)

    out = []
    for f in flows:
        if f.ingest and f.port is not None and f.proto in (6, 17) and f.src_ip != f.dst_ip:
            lo, hi = f.first - ECHO_WINDOW, f.last + ECHO_WINDOW
            if not near(by_ven.get((f.src_ip, f.dst_ip, f.proto, f.port), []), lo, hi):
                back = [q for q in ports.get((f.dst_ip, f.src_ip, f.proto), ()) if q != f.port]
                if any(near(answered.get((f.dst_ip, f.src_ip, f.proto, q), []), lo, hi) for q in back):
                    continue
                own = recurrence(f.dst_ip, f.port, f.proto)
                if any(recurrence(f.src_ip, q, f.proto) > own and near(seen[(f.dst_ip, f.src_ip, f.proto, q)], lo, hi)
                       for q in back):
                    continue
        out.append(f)
    return out


def pair(flows: Iterable[Flow]) -> list[tuple[Flow, Flow | None]]:
    """(primary, partner) per connection: per 4-tuple, first the records a VEN reported: each outbound record (in
    first-seen order) takes the first unused inbound record whose time range overlaps or lies at most PAIRING_GAP away,
    the rest stand alone, the primary is the outbound record of a pair. A record flow ingest reported within
    PAIRING_GAP of a record of such a connection is its copy and no connection; the other ingested records pair the
    same way among themselves."""
    groups: dict[tuple[str, str, int | None, int], list[Flow]] = {}
    for f in flows:
        groups.setdefault((f.src_ip, f.dst_ip, f.port, f.proto), []).append(f)

    def close(a: Flow, b: Flow) -> bool:
        return max(a.first, b.first) - min(a.last, b.last) <= PAIRING_GAP

    def matched(group: list[Flow]) -> list[tuple[Flow, Flow | None]]:
        outs = [f for f in group if f.direction == "outbound"]
        ins = [f for f in group if f.direction == "inbound"]
        used: set[int] = set()
        res: list[tuple[Flow, Flow | None]] = []
        for o in outs:
            partner = None
            for i, f in enumerate(ins):
                if i not in used and close(o, f):
                    used.add(i)
                    partner = f
                    break
            res.append((o, partner))
        return res + [(f, None) for i, f in enumerate(ins) if i not in used]

    out: list[tuple[Flow, Flow | None]] = []
    for group in groups.values():
        group.sort(key=lambda f: (f.first, repr(f.identity)))
        ven = matched([f for f in group if not f.ingest])
        rest = [f for f in group if f.ingest and not any(close(f, m) for p in ven for m in p if m is not None)]
        out += ven + matched(rest)
    return out


STRICT = ("unknown", "allowed", "potentially_blocked", "blocked")


def decision_of(primary: Flow, partner: Flow | None) -> str:
    """The connection's reported decision: the stricter of its two VENs' (a network device's record says none)."""
    said = [f.decision for f in (primary, partner) if f is not None and (f is primary or not f.ingest)]
    return max(said, key=lambda d: STRICT.index(d) if d in STRICT else 0)


def asked_for(decisions: frozenset[str]) -> frozenset[str]:
    """The records to ask the PCE for to know the connections of these decisions: a stricter one at the other end
    makes a connection another decision's."""
    if not decisions:
        return decisions
    low = min(STRICT.index(d) for d in decisions if d in STRICT)
    return frozenset(STRICT[low:])


def long_records(flows: Iterable[Flow]) -> int:
    return sum(1 for f in flows if f.last - f.first > LONG_RECORD)


# ── traffic: distinct sources and destinations ───────────────────────────────

def traffic_values(pairs: Sequence[tuple[Flow, Flow | None]], start: datetime, end: datetime,
                   decisions: frozenset[str]) -> dict[str, int | None]:
    """Over the connections' primary records overlapping [start, end] (last seen at or after start, first seen at or before end)
    and, with a decision filter, of those decisions. None when there is no such record (the report gives none)."""
    rows = [f for f, q in pairs if f.last >= start and f.first <= end
            and (not decisions or decision_of(f, q) in decisions)]
    if not rows:
        return {"sources": None, "destinations": None}
    return {"sources": len({f.src_key for f in rows}), "destinations": len({f.dst_key for f in rows})}


# ── unmanaged endpoints ──────────────────────────────────────────────────────

def _is_public(ip: str) -> bool:
    """The report's rule, kept here on its own: globally routed and not a multicast group (which Python calls
    global)."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return addr.is_global and not addr.is_multicast


def unmanaged_addresses(primaries: Sequence[Flow], first_day: str, last_day: str) -> set[str]:
    """Addresses without a workload that talk with a workload, over the primary records last seen on the UTC days
    first_day..last_day (the daily rollups' days)."""
    found: set[str] = set()
    for f in primaries:
        day = f.last.strftime("%Y-%m-%d")
        if not first_day <= day <= last_day:
            continue
        if f.src_href is None and f.dst_href is not None:
            found.add(f.src_ip)
        elif f.dst_href is None and f.src_href is not None:
            found.add(f.dst_ip)
    return found


def unmanaged_values(primaries: Sequence[Flow], first_day: str, last_day: str) -> dict[str, int | None]:
    found = unmanaged_addresses(primaries, first_day, last_day)
    public = sum(1 for ip in found if _is_public(ip))
    return {"total": len(found), "private": len(found) - public, "public": public}


# ── draft recompute: rule usage and predicted blocks ─────────────────────────

ALLOWED = frozenset({"allowed", "allowed_across_boundary"})
BY_DENY = frozenset({"blocked_by_boundary", "potentially_blocked_by_boundary"})
BY_OVERRIDE = frozenset({"blocked_by_override_deny", "potentially_blocked_by_override_deny"})
NO_RULE = frozenset({"potentially_blocked", "blocked"})
KNOWN_DRAFT = ALLOWED | BY_DENY | BY_OVERRIDE | NO_RULE | {"unknown"}


@dataclass(frozen=True)
class RuleHits:
    hit: frozenset[str]  # rule hrefs that took effect for at least one connection
    no_rule_connections: int


def let_through(primary: Flow, partner: Flow | None) -> bool:
    """Every end with a VEN reported the connection allowed; one that said nothing is no evidence."""
    said = {f.direction for f in (primary, partner) if f is not None and f.decision == "allowed"}
    return (not primary.src_managed or "outbound" in said) and (not primary.dst_managed or "inbound" in said)


def rule_hits(pairs: Iterable[tuple[Flow, Flow | None]]) -> RuleHits:
    """An allow rule takes effect when its end's draft decision allows the connection; a Deny Rule (or an override
    deny) when it blocks it, or would once enforced. A connection with neither, whose decisions are all a default
    block, counts its connections as 'no rule' — unless neither end has a VEN (no rule can act) or every VEN reported it
    allowed (they let it through by themselves)."""
    hit: set[str] = set()
    no_rule = 0
    for primary, partner in pairs:
        ends = [e.draft for e in (primary, partner) if e is not None and e.draft is not None]
        named = {h for v in ends if v.decision in ALLOWED for h in v.allow}
        named |= {h for v in ends for h in (v.deny if v.decision in BY_DENY
                                            else v.override if v.decision in BY_OVERRIDE else ())}
        hit |= named
        if not named and ends and {v.decision for v in ends} <= NO_RULE \
                and (primary.src_managed or primary.dst_managed) and not let_through(primary, partner):
            no_rule += primary.connections
    return RuleHits(frozenset(hit), no_rule)


def policy_usage_values(rule_sets: Sequence[Mapping[str, Any]], hits: RuleHits) -> dict[str, int | None]:
    """used: allow rules of the draft that took effect; unused: allow rules in effect (enabled, in
    an enabled ruleset) that did not; deny_hit: Deny and
    override-deny rules that took effect; no_rule: connections no rule allowed or denied."""
    allow = {str(r["href"]): bool(r.get("enabled", True) and rs.get("enabled", True)) for rs in rule_sets for r in rs.get("rules") or ()
             if isinstance(r, Mapping) and r.get("href")}
    deny = {str(r["href"]) for rs in rule_sets for r in rs.get("deny_rules") or ()
            if isinstance(r, Mapping) and r.get("href")}
    allow = {h: e for h, e in allow.items() if h not in deny}  # one href listed as both: it is a Deny Rule
    return {"used": sum(1 for h in allow if h in hits.hit),
            "unused": sum(1 for h, enabled in allow.items() if enabled and h not in hits.hit),
            "deny_hit": sum(1 for h in deny if h in hits.hit), "no_rule": hits.no_rule_connections}


@dataclass(frozen=True)
class Predicted:
    blocked_flows: int
    blocked_connections: int
    undetermined_flows: int

    def value(self) -> int | None:
        """As the readiness report gives it: no number when nothing was found blocked while some connections had
        no draft decision (zero is then not a confirmed answer)."""
        return self.blocked_connections if self.blocked_flows > 0 or not self.undetermined_flows else None


def predicted(pairs: Iterable[tuple[Flow, Flow | None]]) -> Predicted:
    """Connections to a workload, with a VEN at one end, the draft would block: a connection's decision is the first of its ends that
    is a block, else the primary's; a decision the PCE did not give (or one not known) is undetermined."""
    flows = conns = undetermined = 0
    for primary, partner in pairs:
        if primary.dst_href is None or not (primary.dst_managed or primary.src_managed):
            continue
        ends = [e.draft for e in (primary, partner) if e is not None and e.draft is not None]
        if not ends:
            continue
        decision = next((v.decision for v in ends if v.decision.startswith("blocked")), ends[0].decision)
        if decision not in KNOWN_DRAFT - {"unknown"}:
            undetermined += 1
            continue
        if decision.startswith("blocked"):
            flows += 1
            conns += primary.connections
    return Predicted(flows, conns, undetermined)


# ── events: the audit numbers ────────────────────────────────────────────────

CREATOR_KINDS = ("ven", "agent", "user", "service_account", "system")
PEOPLE = ("user", "service_account")
HIGH_RISK = frozenset({"agent.tampering", "agent.clone_detected", "agent.suspend", "workloads.unpair",
                       "agents.unpair", "request.authorization_failed"})
AGENT_SECURITY = frozenset({"agent.tampering", "agent.clone_detected", "agent.suspend", "workloads.unpair",
                            "agents.unpair"})
PROVISION = "sec_policy.create"


@dataclass(frozen=True)
class AuditEvent:
    event_type: str
    timestamp: datetime
    creator_kind: str | None
    creator_name: str | None


def parse_audit_event(raw: Mapping[str, Any]) -> AuditEvent | None:
    """None without an href, an event_type or a readable timestamp (the system does not store those)."""
    href, et, ts = raw.get("href"), raw.get("event_type"), _time(raw.get("timestamp"))
    if not isinstance(href, str) or not href or not isinstance(et, str) or not et or ts is None:
        return None
    kind = name = None
    by = raw.get("created_by")
    if isinstance(by, Mapping):
        for k in CREATOR_KINDS:
            v = by.get(k)
            if isinstance(v, Mapping):
                kind = k
                n = v.get("hostname") or v.get("username") or v.get("name")
                name = n if isinstance(n, str) else None
                break
    return AuditEvent(et, ts, kind, name)


def audit_values(evs: Sequence[AuditEvent]) -> dict[str, int | None]:
    """The audit report's numbers over the events given (already in the period); None for every one when there are
    none (the report gives no count then)."""
    keys = ("total", "high_risk", "auth_failed", "authz_denied", "policy_provisions", "draft_changes",
            "agent_security", "actors")
    if not evs:
        return dict.fromkeys(keys)
    return {
        "total": len(evs),
        "high_risk": sum(1 for e in evs if e.event_type in HIGH_RISK),
        "auth_failed": sum(1 for e in evs if e.event_type == "request.authentication_failed"),
        "authz_denied": sum(1 for e in evs if e.event_type == "request.authorization_failed"),
        "policy_provisions": sum(1 for e in evs if e.event_type == PROVISION),
        "draft_changes": sum(1 for e in evs if e.event_type.startswith(("rule_set.", "sec_rule."))),
        "agent_security": sum(1 for e in evs if e.event_type in AGENT_SECURITY),
        "actors": len({e.creator_name for e in evs if e.creator_kind in PEOPLE and e.creator_name
                       and e.creator_name.strip()}),
    }


# What changes the draft's answer: its rules and the objects they name, and the workloads (labels, enforcement). A
# provision (sec_policy.create) makes the draft active and leaves it as it is.
DRAFT_RESOURCES = frozenset({"rule_set", "rule_sets", "sec_rule", "sec_rules", "deny_rule", "deny_rules",
                             "enforcement_boundary", "enforcement_boundaries", "ip_list", "ip_lists", "service",
                             "services", "label_group", "label_groups"})
WORKLOAD_RESOURCES = frozenset({"workload", "workloads"})
# the event catalog's workload changes: labels and enforcement among them (a VEN's own status events are not)
WORKLOAD_CHANGES = frozenset({"create", "update", "delete", "unpair", "bulk_create", "bulk_update", "bulk_delete",
                              "set_labels", "remove_labels", "apply_policy"})
DRAFT_REVERTS = frozenset({"sec_policy.delete", "sec_policy.restore"})


def draft_changes(evs: Iterable[AuditEvent]) -> dict[str, int]:
    """The event types among `evs` that change what a draft recompute answers, with how many of each."""
    out: dict[str, int] = {}
    for e in evs:
        resource, _, action = e.event_type.partition(".")
        if (resource in DRAFT_RESOURCES or e.event_type in DRAFT_REVERTS
                or (resource in WORKLOAD_RESOURCES and action in WORKLOAD_CHANGES)):
            out[e.event_type] = out.get(e.event_type, 0) + 1
    return out


def provisions_value(evs: Sequence[AuditEvent]) -> int | None:
    """The weekly overview's provisions: None when the period has no event at all."""
    return sum(1 for e in evs if e.event_type == PROVISION) if evs else None
