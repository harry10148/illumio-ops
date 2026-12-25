"""The record sources a SIEM destination reads after its cursor (P7): PCE audit events (live ones only: a
backfilled event is history, spec §7), this product's alerts (those that notify, of the configured PCE: an alert the
rule only records is not sent anywhere, spec §7) and detections (and their rises in severity), and the new-connection log. Each read opens and closes
its own connection: the dispatcher sends with none open, so a PCE switch never waits for a slow SIEM."""
from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from illumio_ops.domain.focus import DETECTION_TITLE_KEYS
from illumio_ops.domain.values import (
    DetectorKind,
    Language,
    PolicyDecision,
    Severity,
    SiemSource,
)
from illumio_ops.i18n import translate
from illumio_ops.services.alerts.messages import (
    SEVERITY_KEYS,
    alert_view,
    caveats,
    display_zone,
    rule_title,
    summary,
)
from illumio_ops.services.analysis.settle import SETTLE
from illumio_ops.services.context import AppContext
from illumio_ops.services.eventsource import (
    live_events_after,
    live_events_after_count,
    newest_event_id,
)
from illumio_ops.services.hosts import display_names
from illumio_ops.services.operator_log import OUTCOME_KEYS, Change, action_key, entry_of
from illumio_ops.services.reports.common import (
    DECISION_IN_SENTENCE_KEYS,
    DETECTOR_NAME_KEYS,
    unnamed_host,
)
from illumio_ops.settings.schema import Settings, SiemDestination
from illumio_ops.siem.mask import (
    REDACTED,
    home_users,
    is_person,
    mask_event,
    mask_facts,
    mask_path,
    mask_text,
    people_in,
)
from illumio_ops.siem.records import Endpoint, SiemRecord
from illumio_ops.store import alerts as alert_store
from illumio_ops.store import operator_log as operator_store
from illumio_ops.store.flowdb.analysis import LIVE
from illumio_ops.store.flowdb.db import db_time
from illumio_ops.store.flowdb.labels import label_sets
from illumio_ops.store.siem import FLOW_SOURCES

AUDIT, ALERTS, DETECTIONS, NEW_CONNECTIONS = "audit", "alerts", "detections", "new_connections"
DETECTION_UPDATES, OPERATIONS = "detection_updates", "operations"
CURSOR_SOURCES: Mapping[SiemSource, tuple[str, ...]] = {
    SiemSource.AUDIT: (AUDIT,), SiemSource.FINDINGS: (ALERTS, DETECTIONS, DETECTION_UPDATES),
    SiemSource.NEW_CONNECTIONS: (NEW_CONNECTIONS,), SiemSource.OPERATIONS: (OPERATIONS,)}
_PROTO = {6: "TCP", 17: "UDP", 1: "ICMP"}


def cursor_sources(dest: SiemDestination) -> list[str]:
    return [c for s in dest.sources for c in CURSOR_SOURCES[s]]


def _t(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _lang(s: Settings) -> Language:
    return s.display.language


def _pce_fqdn(s: Settings) -> str:
    return urlsplit(s.pce.url).hostname or ""


def _endpoint(key: str, names: Mapping[str, str], **extra: Any) -> Endpoint:
    if key.startswith("ip:"):
        return Endpoint(ip=key[3:], **extra)
    if key.startswith("/orgs/"):
        return Endpoint(href=key, host=names.get(key), **extra)
    return Endpoint(host=key, **extra)


NAMES_SECONDS, NAMES_KEPT = 3600.0, 20_000
_NAMES: dict[tuple[str, int, str], tuple[float, str | None]] = {}


def _names(ctx: AppContext, lang: Language, keys: set[str]) -> dict[str, str]:
    """The hosts' names. One nobody knows has none: the pages say so in words, which a SIEM would take for its name."""
    # A host the inventory does not hold is looked for in the flows, a scan of them each: once an hour is enough.
    db, gen, now = str(ctx.paths.flows_db), ctx.flows().generation, time.monotonic()
    known = {k: hit[1] for k in keys if (hit := _NAMES.get((db, gen, k))) and hit[0] > now}
    for k, n in display_names(ctx, keys - known.keys(), lang=lang).items():
        known[k] = None if n in {unnamed_host(k, lang, managed=m) for m in (None, True, False)} else n
        if len(_NAMES) > NAMES_KEPT:
            _NAMES.clear()
        _NAMES[(db, gen, k)] = (now + NAMES_SECONDS, known[k])
    return {k: n for k, n in known.items() if n}


def _text(value: Any) -> str:
    if isinstance(value, list | tuple):
        return ", ".join(_text(x) for x in value)
    return "" if value is None else str(value)


ENDS_SHOWN = 50  # addresses a line lists; how many there were is said with them


@dataclass(frozen=True)
class _Ends:
    """A finding's hosts: the source and the target when there is exactly one of each, and else their addresses."""
    src: Endpoint | None = None
    dst: Endpoint | None = None
    facts: Mapping[str, Any] = field(default_factory=dict)


def _hosts(ends: Sequence[tuple[str, str, str | None]], role: str) -> dict[str, str | None]:
    """key -> address of the hosts of a role. An address that is also a Workload's is that Workload."""
    found: dict[str, str | None] = {}
    for r, key, ip in ends:
        if r == role:
            found[key] = found.get(key) or ip
    held = {ip for key, ip in found.items() if not key.startswith("ip:")}
    return {k: ip for k, ip in found.items() if not (k.startswith("ip:") and k[3:] in held)}


def _ends(ends: Sequence[tuple[str, str, str | None]], names: Mapping[str, str], *, subject: str,
          target: str | None) -> _Ends:
    """subject: the finding's own host, the source when several are recorded. target: what its summary calls the host
    it reached (a pivot chain records the one in the middle too)."""
    sources, targets = _hosts(ends, "s"), _hosts(ends, "t")

    def end(hosts: Mapping[str, str | None], key: str) -> Endpoint:
        e = _endpoint(key, names)
        return Endpoint(ip=e.ip or hosts[key], host=e.host, href=e.href)

    src = subject if subject in sources else next(iter(sources)) if len(sources) == 1 else None
    called = [k for k, ip in targets.items() if target and target in (names.get(k), ip)]
    dst = next(iter(targets)) if len(targets) == 1 else called[0] if len(called) == 1 else None
    facts: dict[str, Any] = {}
    for label, hosts in (("source", sources), ("target", targets)):
        if len(hosts) > 1:
            facts |= {f"{label}_ips": [ip for ip in list(hosts.values())[:ENDS_SHOWN] if ip], f"{label}_count": len(hosts)}
    return _Ends(end(sources, src) if src else None, end(targets, dst) if dst else None, facts)


def _one(value: Any) -> str | None:
    """The value when it is one name (an event can have several actors: the facts list them)."""
    if isinstance(value, list | tuple):
        value = value[0] if len(value) == 1 else None
    return str(value) if value else None


def _program(found: Mapping[str, Any], dest: SiemDestination) -> str | None:
    name = _one(found.get("process"))
    return mask_text(mask_path(name), []) if name and dest.mask_pii else name


def _link(s: Settings, path: str) -> str | None:
    base = s.reports.gui_external_url
    return f"{base.rstrip('/')}{path}" if base else None


# ── audit ────────────────────────────────────────────────────────────────────

def _audit(ctx: AppContext, s: Settings, after: int, limit: int, dest: SiemDestination) -> list[SiemRecord]:
    return [SiemRecord(kind="audit", record_id=e.id, time=e.timestamp, event=mask_event(e.event, mask_pii=dest.mask_pii))
            for e in live_events_after(ctx, after, limit)]


# ── alerts ───────────────────────────────────────────────────────────────────

def _alerts(ctx: AppContext, s: Settings, after: int, limit: int, dest: SiemDestination) -> list[SiemRecord]:
    pce = s.pce
    with ctx.db() as conn:
        rows = conn.execute("SELECT * FROM alerts WHERE id > ? AND notify = 1 AND withdrawn_at IS NULL "
                            "AND pce_url = ? AND org_id = ? ORDER BY id LIMIT ?", (after, pce.url, pce.org_id, limit)).fetchall()
        devices = alert_store.devices(conn, [int(r["id"]) for r in rows])
    if not rows:
        return []
    lang = _lang(s)
    views = [alert_view(r) for r in rows]
    found = _detection_ends(ctx, {int(v.facts["detection_id"]) for v in views if v.facts.get("detection_id")})
    ends = {}
    for v in views:
        ends[v.id] = found.get(int(v.facts.get("detection_id") or 0)) or [
            ("t" if d.role == "destination" else "s", d.key, d.key[3:] if d.key.startswith("ip:") else None)
            for d in devices.get(v.id, [])]
    names = _names(ctx, lang, {key for e in ends.values() for _, key, _ in e if key.startswith("/orgs/")})
    fqdn = _pce_fqdn(s)
    out = []
    for r, v in zip(rows, views, strict=True):
        p = v.params
        if dest.mask_pii and p.get("callers"):
            # An administrator's address is taken out of the events too (siem.mask). Left out before the sentence is
            # written, not looked for in it: a name somebody typed as "a" would blank every a of it.
            p = {k: x for k, x in p.items() if k not in ("callers", "callers_more")}
            v = replace(v, params=p)
        text = " ".join([summary(v, lang, display_zone(s.display)), *caveats(v, lang)])
        subject = str(p.get("account") or v.subject_key)
        user = _one(p.get("user") or p.get("actors")) or (subject if p.get("detector") and is_person(subject) else None)
        hosts = _ends(ends[v.id], names, subject=subject, target=_one(p.get("target")))
        callers = [c for c in p.get("callers") or [] if c.get("address")]
        if callers and hosts.src is None:  # an event alert about no host: where its requests came from
            if len(callers) == 1 and not p.get("callers_more"):
                hosts = replace(hosts, src=Endpoint(ip=str(callers[0]["address"])))
            else:
                hosts = replace(hosts, facts={"source_ips": [c["address"] for c in callers],
                                              "source_count": len(callers) + int(p.get("callers_more") or 0)})
        facts: dict[str, Any] = {"rule_id": r["rule_id"], "rule_key": r["pack_key"], "subject": v.subject_key,
                                 "late": v.late, **dict(v.facts), **_said(p), **hosts.facts}
        if dest.mask_pii:
            people = [*people_in(dict(p)), *people_in(dict(v.facts)), *home_users(dict(p)), *([user] if user else [])]
            text, facts = mask_text(text, people), mask_facts(facts)
            facts["subject"] = mask_text(v.subject_key, people)
            user = REDACTED if user else None
        out.append(SiemRecord(
            kind="alert", record_id=v.id, time=v.fired_at, signature=f"alert.{r['rule_type']}",
            name=rule_title(v, lang), severity=v.severity, summary=text, src=hosts.src, dst=hosts.dst,
            port=_int(p.get("port")), proto=_int(p.get("proto")), decision=_one(p.get("decision")), user=user,
            process=_program(p, dest), link=_link(s, f"/alerts/{v.id}"),
            first_seen=_t(r["first_seen"]), last_seen=_t(r["last_seen"]), facts=facts, pce_fqdn=fqdn))
    return out


# An alert's parameters that are the same under another name, or only words for the page.
_NOT_FACTS = frozenset({"host", "account", "minutes", "known_reason"})


def _said(params: Mapping[str, Any]) -> dict[str, Any]:
    """The alert's parameters as facts: what its sentence says, for a rule to read (the sentence is in the display
    language)."""
    return {k: v for k, v in params.items() if k not in _NOT_FACTS and v not in (None, "", [], {})}


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _detection_ends(ctx: AppContext, ids: set[int]) -> dict[int, list[tuple[str, str, str | None]]]:
    if not ids:
        return {}
    with ctx.flows().connect() as conn:
        rows = conn.execute(f"SELECT id, ends_json FROM detections WHERE id IN ({','.join('?' * len(ids))}) "
                            "AND ends_json IS NOT NULL", sorted(ids)).fetchall()
    return {int(r["id"]): [(e[0], e[1], e[2]) for e in json.loads(r["ends_json"])] for r in rows}


# ── detections ───────────────────────────────────────────────────────────────

def _detection_records(ctx: AppContext, s: Settings, rows: Sequence[sqlite3.Row],
                       dest: SiemDestination) -> list[SiemRecord]:
    """rows: of detections, each with its rise's id, severity_from, severity_to and time when it is one of those."""
    if not rows:
        return []
    lang = _lang(s)
    ends = [[(e[0], e[1], e[2]) for e in json.loads(r["ends_json"] or "[]")] for r in rows]
    keys = {key for e in ends for _, key, _ in e} | {str(r["subject_key"]) for r in rows}
    names = _names(ctx, lang, {k for k in keys if k.startswith("/orgs/")})
    fqdn = _pce_fqdn(s)
    out = []
    for r, e in zip(rows, ends, strict=True):
        kind = DetectorKind(r["detector"])
        rise = r["rise_id"] is not None
        found = json.loads(r["summary_json"] or "{}")
        subject = str(r["subject_key"])
        values = {k: _text(x) for k, x in found.items()}
        values.update(host=names.get(subject, subject), account=subject, minutes=_text(found.get("window_minutes")))
        text = translate(lang, DETECTION_TITLE_KEYS[kind], values)
        if rise:
            text = translate(lang, "siem_detection_rose", {
                "from": translate(lang, SEVERITY_KEYS[Severity(r["severity_from"])]),
                "to": translate(lang, SEVERITY_KEYS[Severity(r["severity_to"])]), "detection": text})
        hosts = _ends(e, names, subject=subject, target=_one(found.get("target")))
        src = hosts.src or (_endpoint(subject, names) if not is_person(subject) else None)
        user = _one(found.get("user")) or (subject if is_person(subject) else None)
        facts = {"detector": kind.value, "detection": f"detection:{int(r['id'])}", "occurrences": int(r["occurrences"]),
                 "critical_asset": bool(r["critical_asset"]), "late": bool(r["late"]), **found, **hosts.facts,
                 **({"severity_from": r["severity_from"]} if rise else {})}
        if dest.mask_pii:
            people = [*people_in(found), *home_users(found), *([user] if user else []), *([subject] if is_person(subject) else [])]
            text, facts = mask_text(text, people), mask_facts(facts)
            user = REDACTED if user else None
        out.append(SiemRecord(
            kind="detection_update" if rise else "detection", record_id=int(r["rise_id"] if rise else r["id"]),
            time=_t(r["rise_at"] if rise else r["last_seen"]) or datetime.now(UTC),
            signature=f"{'detection_update' if rise else 'detection'}.{kind.value}",
            name=translate(lang, DETECTOR_NAME_KEYS[kind]), severity=Severity(r["severity_to"] if rise else r["severity"]),
            summary=text, src=src, dst=hosts.dst, port=_int(found.get("port")), proto=_int(found.get("proto")),
            decision=found.get("decision") if isinstance(found.get("decision"), str) else None, user=user,
            process=_program(found, dest), link=_link(s, "/detect"),
            first_seen=_t(r["first_seen"]), last_seen=_t(r["last_seen"]), facts=facts, pce_fqdn=fqdn))
    return out


def _detections(ctx: AppContext, s: Settings, after: int, limit: int, dest: SiemDestination) -> list[SiemRecord]:
    with ctx.flows().connect() as conn:
        # In id order, up to the first one still waiting to be let through (services/analysis/settle.py): the cursor
        # must not pass it. One withdrawn is not sent.
        rows = conn.execute(
            "SELECT *, NULL AS rise_id, NULL AS rise_at, NULL AS severity_from, NULL AS severity_to FROM detections "
            f"WHERE id > ? AND {LIVE} AND id < COALESCE((SELECT MIN(id) FROM detections "
            "WHERE settled = 0 AND available_at IS NULL), 9223372036854775807) ORDER BY id LIMIT ?",
            (after, limit)).fetchall()
    return _detection_records(ctx, s, rows, dest)


def _detection_updates(ctx: AppContext, s: Settings, after: int, limit: int, dest: SiemDestination) -> list[SiemRecord]:
    """A detection sent before that rose in severity: a line of its own, so a count of detections stays one."""
    with ctx.flows().connect() as conn:
        rows = conn.execute(
            "SELECT d.*, r.id AS rise_id, r.at AS rise_at, r.severity_from, r.severity_to FROM detection_rises r "
            f"JOIN detections d ON d.id = r.detection_id WHERE r.id > ? AND {LIVE} ORDER BY r.id LIMIT ?",
            (after, limit)).fetchall()
    return _detection_records(ctx, s, rows, dest)


# ── new connections ──────────────────────────────────────────────────────────

def decision_clause(dest: SiemDestination) -> tuple[str, list[Any]]:
    """What of the new-connection log a destination takes: its decisions, and no public end when it says so."""
    public = " AND (public IS NULL OR public = 0)" if dest.new_connection_internal_only else ""
    decisions = [d.value for d in dest.new_connection_decisions]
    if not decisions:
        return public, []
    if PolicyDecision.UNKNOWN.value in decisions:  # a decision the flow did not carry reads as unknown
        return (f" AND (decision IN ({','.join('?' * len(decisions))}) OR decision IS NULL){public}", decisions)
    return f" AND decision IN ({','.join('?' * len(decisions))}){public}", decisions


_BEFORE_WAITING = ("id < COALESCE((SELECT MIN(id) FROM new_connection_log WHERE id > ? AND recorded_at > ?), "
                   "9223372036854775807)")


def _judged() -> str:
    """A flow device reports a connection's replies as connections of their own; which half is which is known when the
    other one is stored, a collection or two later, and the log's line goes then. Read at once, one in five that .106
    sent its SIEM in two weeks was a reply, its ends the wrong way round (6.28.0)."""
    return db_time(datetime.now(UTC) - SETTLE)


def _new_connections(ctx: AppContext, s: Settings, after: int, limit: int, dest: SiemDestination) -> list[SiemRecord]:
    clause, args = decision_clause(dest)
    with ctx.flows().connect() as conn:
        # Up to the first one still waiting: a line is marked with the time its collection began, so one written later
        # can be older (the nightly re-read), and the cursor must not pass the one before it.
        rows = conn.execute(f"SELECT * FROM new_connection_log WHERE id > ? AND {_BEFORE_WAITING}{clause} ORDER BY id LIMIT ?",
                            (after, after, _judged(), *args, limit)).fetchall()
        sets = label_sets(conn, {s for r in rows for s in (r["src_label_set"], r["dst_label_set"]) if s is not None})
    if not rows:
        return []
    lang = _lang(s)
    fqdn = _pce_fqdn(s)
    out = []
    for r in rows:
        decision = r["decision"] or PolicyDecision.UNKNOWN.value
        src = _endpoint(r["src_key"], {r["src_key"]: r["src_hostname"]} if r["src_hostname"] else {},
                        labels=sets.get(r["src_label_set"], {}) if r["src_label_set"] is not None else {})
        dst = _endpoint(r["dst_key"], {r["dst_key"]: r["dst_hostname"]} if r["dst_hostname"] else {},
                        labels=sets.get(r["dst_label_set"], {}) if r["dst_label_set"] is not None else {})
        src = Endpoint(ip=src.ip or r["src_ip"], host=src.host, href=src.href, labels=src.labels)
        dst = Endpoint(ip=dst.ip or r["dst_ip"], host=dst.host, href=dst.href, labels=dst.labels)
        out.append(SiemRecord(
            kind="new_connection", record_id=int(r["id"]), time=_t(r["first_seen"]) or datetime.now(UTC),
            signature=f"new_connection.{decision}", name=translate(lang, "siem_new_connection_name"),
            summary=translate(lang, "siem_new_connection_summary", {
                "src": src.host or src.ip or "", "dst": dst.host or dst.ip or "",
                "port": f"{r['port']}/{_PROTO.get(int(r['proto']), str(r['proto']))}",
                "decision": translate(lang, DECISION_IN_SENTENCE_KEYS.get(decision, "decision_unknown"))}),
            src=src, dst=dst, port=int(r["port"]), proto=int(r["proto"]), decision=decision,
            first_seen=_t(r["first_seen"]), pce_fqdn=fqdn))
    return out


# ── operations on this product ───────────────────────────────────────────────

_OUTCOME_SEVERITY = {"done": Severity.LOW, "refused": Severity.MEDIUM, "failed": Severity.MEDIUM}


def _unnamed(path: str) -> str:
    """Without the names of a list's items: from the first bracket to the last, or to the end when that one is missing."""
    head, opened, rest = path.partition("[")
    return head if not opened else f"{head}[]{rest.rpartition(']')[2] if ']' in rest else ''}"


def _masked(c: Change) -> dict[str, Any]:
    def value(v: Any) -> Any:
        return v if v is None or isinstance(v, bool | int | float) else REDACTED
    # A list's item is named by its name, which can be a person's, and can hold brackets: all of it goes
    return {"field": _unnamed(c.field), "before": value(c.before), "after": value(c.after)}


def _operations(ctx: AppContext, s: Settings, after: int, limit: int, dest: SiemDestination) -> list[SiemRecord]:
    with ctx.db() as conn:
        rows = operator_store.after(conn, after, limit)
    lang, fqdn = _lang(s), _pce_fqdn(s)
    out = []
    for e in map(entry_of, rows):
        name = translate(lang, action_key(e.action))
        facts: dict[str, Any] = {"action": e.action, "channel": e.channel, "target": e.target, "reason": e.reason,
                                 "changes": [c.model_dump(mode="json") for c in e.changes]}
        facts = {k: v for k, v in facts.items() if v not in (None, [], "")}
        text = translate(lang, "siem_operation_summary", {
            "actor": e.actor, "action": name, "outcome": translate(lang, OUTCOME_KEYS[e.outcome])})
        user, ip = e.actor, e.source_ip
        if dest.mask_pii:  # which setting changed is said, never the values: names, addresses and notes are in them
            text = mask_text(text, [e.actor])
            facts = mask_facts({**facts, **({"target": mask_text(e.target, [e.actor])} if e.target else {}),
                                **({"changes": [_masked(c) for c in e.changes]} if e.changes else {})})
            user, ip = REDACTED, None
        out.append(SiemRecord(
            kind="operation", record_id=e.id, time=e.at, signature=f"operation.{e.action}", name=name,
            severity=_OUTCOME_SEVERITY[e.outcome], summary=text, src=Endpoint(ip=ip) if ip else None, decision=e.outcome,
            user=user, facts=facts, pce_fqdn=fqdn))
    return out


# ── the registry ─────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Source:
    name: str
    read: Callable[[AppContext, Settings, int, int, SiemDestination], list[SiemRecord]]
    max_sql: str           # the newest id (a new cursor starts there); "" for audit (EventSource reads events)
    pending_sql: str       # records a cursor at ? has not sent yet (without a destination's decision filter)
    in_flow_store: bool
    pce_bound: bool = True   # its records are one PCE's; the operator log goes on through a PCE switch


SOURCES: Mapping[str, Source] = {
    AUDIT: Source(AUDIT, _audit, "", "", True),
    ALERTS: Source(ALERTS, _alerts, "SELECT COALESCE(MAX(id), 0) FROM alerts",
                   "SELECT COUNT(*) FROM alerts WHERE id > ? AND notify = 1 AND withdrawn_at IS NULL AND pce_url = ? "
                   "AND org_id = ?", False),
    DETECTIONS: Source(DETECTIONS, _detections, "SELECT COALESCE(MAX(id), 0) FROM detections",
                       f"SELECT COUNT(*) FROM detections WHERE id > ? AND {LIVE}", True),
    DETECTION_UPDATES: Source(DETECTION_UPDATES, _detection_updates, "SELECT COALESCE(MAX(id), 0) FROM detection_rises",
                              "SELECT COUNT(*) FROM detection_rises r JOIN detections d ON d.id = r.detection_id "
                              f"WHERE r.id > ? AND {LIVE}", True),
    OPERATIONS: Source(OPERATIONS, _operations, "SELECT COALESCE(MAX(id), 0) FROM operator_log",
                       "SELECT COUNT(*) FROM operator_log WHERE id > ?", False, pce_bound=False),
    NEW_CONNECTIONS: Source(NEW_CONNECTIONS, _new_connections, "SELECT COALESCE(MAX(id), 0) FROM new_connection_log",
                            f"SELECT COUNT(*) FROM new_connection_log WHERE id > ? AND {_BEFORE_WAITING}", True),
}
assert {s for s in SOURCES if SOURCES[s].in_flow_store} == set(FLOW_SOURCES)


def _scalar(ctx: AppContext, source: Source, sql: str, args: tuple[Any, ...] = ()) -> int:
    conn: sqlite3.Connection
    with (ctx.flows().connect() if source.in_flow_store else ctx.db()) as conn:
        return int(conn.execute(sql, args).fetchone()[0])


def newest_id(ctx: AppContext, name: str) -> int:
    if name == AUDIT:
        return newest_event_id(ctx)
    return _scalar(ctx, SOURCES[name], SOURCES[name].max_sql)


def pending(ctx: AppContext, name: str, after: int, dest: SiemDestination) -> int:
    """Records a cursor at `after` has still to send — what the destination would receive (its decision filter)."""
    if name == AUDIT:
        return live_events_after_count(ctx, after)
    pce = ctx.settings.current().pce
    if name == NEW_CONNECTIONS:
        clause, extra = decision_clause(dest)
        return _scalar(ctx, SOURCES[name], SOURCES[name].pending_sql + clause, (after, after, _judged(), *extra))
    args: tuple[Any, ...] = (after, pce.url, pce.org_id) if name == ALERTS else (after,)
    return _scalar(ctx, SOURCES[name], SOURCES[name].pending_sql, args)
