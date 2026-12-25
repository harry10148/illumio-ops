"""What the Alerts pages show: the current PCE's alerts with their sentence and delivery state, one alert's
detail, its evidence (the analysis segment run now), its notes, and the policy that applies to an evidence row."""
from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, AwareDatetime, BaseModel, BeforeValidator, Field

from illumio_ops.domain.alert_devices import Device, Role, is_host_key
from illumio_ops.domain.alertcategory import AlertCategory, category, category_filter
from illumio_ops.domain.beyond_vendor import beyond_vendor
from illumio_ops.domain.echo import MIRROR_WINDOW
from illumio_ops.domain.event_catalog import EVENT_DESC_KEYS
from illumio_ops.domain.filter import FilterSpec, PortProto
from illumio_ops.domain.segment import EventSegment, FlowSegment
from illumio_ops.domain.values import AlertRuleType, DetectorKind, Language, Severity
from illumio_ops.i18n import translate
from illumio_ops.services.alerts.known import KnownState, known_state
from illumio_ops.services.alerts.messages import (
    alert_view,
    caveats,
    console_url,
    display_zone,
    next_steps,
    recovery_of,
    recovery_text,
    rule_title,
    rule_words,
    summary,
)
from illumio_ops.services.analysis.explain import (
    Endpoint,
    PolicyExplanation,
    explain_flow,
)
from illumio_ops.services.collect.guard import BindingMismatch, require_same_pce
from illumio_ops.services.collect.traffic import OVERLAP
from illumio_ops.services.context import AppContext
from illumio_ops.services.coverage import Coverage
from illumio_ops.services.eventsource import event_detail
from illumio_ops.services.flowsource import FlowQuery, query_flows
from illumio_ops.services.hosts import HOST_HREF, QuarantineEligibility, display_names
from illumio_ops.services.reports.common import DETECTOR_NAME_KEYS
from illumio_ops.store import alerts as store
from illumio_ops.store.flowdb import analysis as detection_store
from illumio_ops.store.flowdb import events as event_store
from illumio_ops.store.flowdb import labels as label_store
from illumio_ops.store.flowdb import workloads

PAGE = 50
EVIDENCE_LIMIT = 200
TIMELINE_BEFORE = timedelta(hours=24)  # how far before the alert's first sight the timeline reaches


class DeliveryView(BaseModel):
    channel: str
    status: str
    attempts: int
    last_error: str | None
    sent_at: datetime | None
    # recovery: the word that what the alert reported is over; pause: the summary of a maintenance window (on the last it held)
    about: Literal["alert", "recovery", "pause"]


class AlertDevice(BaseModel):
    key: str        # a workload href or ip:<address>: what the host page opens
    name: str
    role: Role
    managed: bool   # a workload (an address is not)


class AlertGroupMember(BaseModel):
    id: int
    fired_at: datetime
    summary: str


class AlertItem(BaseModel):
    id: int
    fired_at: datetime
    severity: Severity
    rule_id: str
    rule_type: AlertRuleType
    rule_name: str
    subject_key: str
    summary: str
    caveats: list[str]
    late: bool
    grouped: bool
    withdrawn: bool  # its connections turned out to be the reply halves of others (services/analysis/settle.py)
    ongoing: bool          # a system alert whose state goes on (the PCE does not answer, a collection fails)
    recovered_at: datetime | None  # when that was over
    recovered: str | None  # from when to when, how long, and whether that time's data is whole, in words
    deliveries: list[DeliveryView]
    category: AlertCategory
    src: str | None  # the source and destination the alert's parameters name (none for rule-wide alerts)
    dst: str | None
    pack_key: str | None
    devices: list[AlertDevice]  # the hosts the alert is about; none for an alert stored before they were kept
    devices_more: int           # how many more there were than are listed
    is_new: bool                # fired after the time the request named (new_after); false when it named none
    # Where on the host page this alert's hosts should land (purpose-led UI spec §6.3): "status" for a VEN gone
    # quiet or suspended, "tamper" for tampering, "connections" for a detection or a traffic rule; None: the top.
    host_section: Literal["status", "tamper", "connections"] | None
    detection_id: int | None    # the detection it was raised on (a detection rule's alert)
    group_size: int
    group_ids: list[int]
    group_ids_truncated: bool
    group_members: list[AlertGroupMember]


class AlertCounts(BaseModel):
    """The period's alerts per severity and how many were marked as known, before the page's filters. withdrawn: how
    many more there were that were withdrawn since; no other number holds them."""
    critical: int
    high: int
    medium: int
    low: int
    grouped: int
    withdrawn: int


class AlertList(BaseModel):
    items: list[AlertItem]
    total: int  # rows: groups when grouped (what the pages count), else alerts
    alerts_total: int  # alerts matching the filters, before grouping (what the page says it lists)
    page: int
    page_size: int
    counts: AlertCounts
    new: int  # in the period, fired after the time the request named (new_after); 0 when it named none
    # Asked for one host's alerts: the earliest alert whose hosts were recorded, when that is within the period —
    # the count before it cannot be complete. None otherwise.
    hosts_recorded_since: datetime | None = None
    new_matching: int = 0           # of `new`, those the request's filters match (the count beside "only new")
    device_name: str | None = None  # asked for one host's alerts (device or main_host): how that host is shown


class RuleCount(BaseModel):
    name: str
    count: int


class AlertHostRow(BaseModel):
    """The alerts filed under one host (its subject, else its source, else its destination), so
    every alert is counted once."""
    key: str | None  # none: the alerts about no host
    name: str
    severity: Severity  # the highest
    levels: dict[Severity, int]
    total: int
    new: int
    last_at: datetime
    rules: list[RuleCount]  # what fired, most often first
    rules_more: int         # how many more rules than are listed


class AlertHostList(BaseModel):
    items: list[AlertHostRow]
    total: int         # hosts
    alerts_total: int
    page: int
    page_size: int
    # as in AlertList
    counts: AlertCounts
    new: int
    new_matching: int
    hosts_recorded_since: datetime | None


class SeenBefore(BaseModel):
    previous: datetime  # when the alerts page was opened before this time


class TimelineEntry(BaseModel):
    """What happened once, or the same thing several times over: one line, with how often and until when."""
    at: datetime  # the first time
    kind: Literal["alert", "detection", "event"]
    text: str
    count: int = 1
    until: datetime | None = None  # the last time, when there was more than one
    detail: str | None = None  # what a PCE event of this type means: its name alone is a code


class NoteView(BaseModel):
    id: int
    body: str
    created_by: str
    created_at: datetime


class DeviceFacts(BaseModel):
    in_inventory: bool            # a workload the inventory holds now (an address has no entry here at all)
    environment: str | None       # its environment label's value (the label key the lateral settings name)
    enforcement_mode: str | None


class AlertDetail(AlertItem):
    params: dict[str, Any]
    facts: dict[str, Any]
    confidence: dict[str, Any]
    first_seen: datetime
    last_seen: datetime
    evidence_kind: Literal["flow", "event"] | None
    console_link: str | None
    notes: list[NoteView]
    timeline: list[TimelineEntry]
    beyond_vendor: list[str]
    quarantine: QuarantineEligibility
    next_steps: list[str]  # what to do next (domain.guidance); empty when there is nothing specific to say
    device_facts: dict[str, DeviceFacts]  # per workload among `devices`, what the inventory holds about it now
    known: KnownState | None = None  # a lateral alert's: the marks that cover it now (services/alerts/known.py)


# Why the rows are not the ones the alert was raised on: "reply" — those were a reply half, the rows are the same
# hosts' connections the other way at that time; "nearby" — the time they were seen at has been corrected since, the rows are the same hosts' within
# NEARBY of it; "expired" — older than what is kept; "missing" — none of these.
EvidenceNote = Literal["reply", "nearby", "expired", "missing"]


class AlertEvidence(BaseModel):
    note: EvidenceNote | None = None
    kind: Literal["flow", "event"] | None
    rows: list[dict[str, Any]]
    limit_hit: bool
    coverage: Coverage | None


def _split_levels(value: object) -> object:
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return value


class AlertQuery(BaseModel):
    days: int = Field(default=7, ge=1, le=3650)
    type: AlertRuleType | None = None
    category: AlertCategory | None = None
    unprocessed: bool = False
    # one or more levels ("critical,high" in the address): an alert of any of them
    severity: Annotated[list[Severity], BeforeValidator(_split_levels)] = Field(default_factory=list)
    rule: str | None = Field(default=None, max_length=64)
    device: str | None = Field(default=None, max_length=256)  # only the alerts about this host (its key)
    # What is new is measured against the time the page was opened BEFORE this visit (alerts.mark_seen answers it):
    # the page keeps that time while it is open, so its own opening does not age the alerts it is showing.
    new_after: Annotated[AwareDatetime, AfterValidator(lambda at: at.astimezone(UTC))] | None = None  # compared as stored
    only_new: bool = False
    # only the alerts filed under this host in the by-host list (store.NO_HOST: those about none)
    main_host: str | None = Field(default=None, max_length=256)
    withdrawn: bool = False  # the withdrawn alerts instead of those that stand
    text: Annotated[str, AfterValidator(str.strip)] = Field(default="", max_length=200)  # what the row must say
    group: bool = False
    page: int = Field(default=1, ge=1, le=100000)


def _levels(q: AlertQuery) -> list[str] | None:
    return [s.value for s in q.severity] or None


class ExplainRequest(BaseModel):
    src_href: str | None
    src_ip: str = Field(min_length=1, max_length=64)
    dst_href: str | None
    dst_ip: str = Field(min_length=1, max_length=64)
    port: int = Field(ge=0, le=65535)
    proto: int = Field(ge=0, le=255)


class NotFlowAlert(Exception):
    """Only an alert whose evidence is flows has a policy to explain."""


def _pce(ctx: AppContext) -> tuple[str, str]:
    p = ctx.settings.current().pce
    return p.url, p.org_id


def _deliveries(rows: list[sqlite3.Row]) -> list[DeliveryView]:
    return [DeliveryView(channel=d["channel"], status=d["status"], attempts=d["attempts"], last_error=d["last_error"],
                         sent_at=datetime.fromisoformat(d["sent_at"]) if d["sent_at"] else None, about=d["about"])
            for d in rows]


def _named(value: Any) -> str | None:
    return None if value in (None, "", []) else str(value)


def ends(params: dict[str, Any]) -> tuple[str | None, str | None]:
    """The source and destination an alert's parameters name: a host or source name, else a count of sources; a
    target, else a count of targets. Nothing is guessed when the parameters name neither."""
    src = _named(params.get("host")) or _named(params.get("source")) or _named(params.get("sources"))
    dst = _named(params.get("target")) or _named(params.get("targets"))
    return src, dst


def _hrefs(rows: Sequence[sqlite3.Row]) -> set[str]:
    return {v for r in rows for v in json.loads(r["params_json"]).values() if isinstance(v, str) and HOST_HREF.match(v)}


def _named_params(params: dict[str, Any], names: Mapping[str, str]) -> dict[str, Any]:
    """A host the evaluation had no name for was written into the alert as its href; it is shown by name (or in
    words) as every page shows hosts, never as an href."""
    return {k: names.get(v, v) if isinstance(v, str) else v for k, v in params.items()}


def _devices(found: Sequence[Device], names: Mapping[str, str]) -> list[AlertDevice]:
    return [AlertDevice(key=d.key, name=names.get(d.key) or d.key.removeprefix("ip:"), role=d.role,
                        managed=not d.key.startswith("ip:")) for d in found]


_STATUS_EVENTS = frozenset({"system_task.agent_offline_check", "system_task.agent_missed_heartbeats_check",
                            "agent.suspend"})


def _host_section(rule_type: AlertRuleType, pack_key: str | None,
                  params: Mapping[str, Any]) -> Literal["status", "tamper", "connections"] | None:
    if rule_type is AlertRuleType.SYSTEM:
        return None
    if rule_type is not AlertRuleType.EVENT:
        return "connections"
    types = {str(x) for x in params.get("event_types") or ()}
    if pack_key == "rule_agent_tampering" or "agent.tampering" in types:
        return "tamper"
    if pack_key in ("rule_agent_offline", "rule_agent_heartbeat", "rule_agent_suspend") or types & _STATUS_EVENTS:
        return "status"
    return None


def _item(ctx: AppContext, row: sqlite3.Row, deliveries: list[sqlite3.Row],
          names: Mapping[str, str] | None = None, found: Sequence[Device] = (),
          new_after: datetime | None = None) -> AlertItem:
    display = ctx.settings.current().display
    lang = display.language
    params = _named_params(json.loads(row["params_json"]), names or {})
    v = replace(alert_view(row), params=params)
    said = summary(v, lang, display_zone(display))
    rule_type = AlertRuleType(row["rule_type"])
    src, dst = ends(params) if rule_type is AlertRuleType.LATERAL else (None, None)
    over = recovery_of(row)
    return AlertItem(id=v.id, fired_at=v.fired_at, severity=v.severity, rule_id=row["rule_id"],
                     rule_type=rule_type, rule_name=rule_title(v, lang),
                     subject_key=v.subject_key, summary=said, caveats=caveats(v, lang), late=v.late,
                     grouped=row["grouped_annotation"] is not None,
                     withdrawn=row["withdrawn_at"] is not None, ongoing=bool(row["ongoing"]),
                     recovered_at=over.ended if over else None,
                     recovered=recovery_text(over, lang, display_zone(display)) if over else None,
                     deliveries=_deliveries(deliveries),
                     category=category(rule_type, params.get("detector")), src=src, dst=dst,
                     pack_key=row["pack_key"], devices=_devices(found, names or {}),
                     devices_more=int(row["devices_more"]),
                     is_new=new_after is not None and v.fired_at > new_after,
                     host_section=_host_section(rule_type, row["pack_key"], params),
                     detection_id=v.facts.get("detection_id"), group_size=1,
                     group_ids=[v.id], group_members=[AlertGroupMember(id=v.id, fired_at=v.fired_at,
                                                                         summary=said)],
                     group_ids_truncated=False)


def mark_seen(ctx: AppContext, *, now: datetime | None = None) -> SeenBefore:
    """The alerts page was opened: from now on only alerts fired after this are new. Answers the time before, which
    the page uses for as long as it stays open."""
    at = (now or datetime.now(UTC)).astimezone(UTC)
    with ctx.db() as conn:
        return SeenBefore(previous=store.mark_seen(conn, at))


def _text(ctx: AppContext, conn: sqlite3.Connection, q: AlertQuery) -> store.TextMatch | None:
    if not q.text:
        return None
    needle, lang = q.text.casefold(), ctx.settings.current().display.language
    keys = [r[0] for r in conn.execute("SELECT DISTINCT pack_key FROM alerts WHERE pack_key IS NOT NULL")]
    with ctx.flows().connect() as flows:
        hosts = [w.href for w in workloads.all_workloads(flows) if needle in (w.hostname or w.name or "").casefold()]
    return store.text_match(conn, q.text, pack_keys=[k for k in keys if needle in translate(lang, k).casefold()], hosts=hosts)


def _counts(conn: sqlite3.Connection, *, pce_url: str, org_id: str, since: datetime) -> AlertCounts:
    """The period's counts, whatever the filters."""
    counted = store.period_counts(conn, pce_url=pce_url, org_id=org_id, since=since)
    counted["withdrawn"] = store.count_alerts(conn, pce_url=pce_url, org_id=org_id, since=since, withdrawn=True)
    return AlertCounts(**{k: counted.get(k, 0) for k in ("critical", "high", "medium", "low", "grouped", "withdrawn")})


def list_alerts(ctx: AppContext, q: AlertQuery, *, now: datetime | None = None) -> AlertList:
    """List alerts, optionally grouped for the alerts home page.

    Grouping is opt-in and runs after days, category, severity, only-new, unprocessed and rule filters. The key is
    (rule_id, main host, display-zone clock hour); main host is the lowest subject key, falling back to the lowest
    source key. Alerts with neither host remain separate. Groups sort by newest member (fired_at DESC, id DESC) and
    page in PAGE-sized groups. A group carries the newest member's fields, highest member severity, and is_new when
    any member is new. group_ids and expanded member summaries contain at most the newest 100 ids, with
    group_ids_truncated reporting when more members exist. Counts remain period totals; group=False keeps alert
    paging and row behavior unchanged.
    """
    at = (now or datetime.now(UTC)).astimezone(UTC)
    url, org = _pce(ctx)
    since = at - timedelta(days=q.days)
    types, inside, outside = category_filter(q.category) if q.category else (None, None, None)
    with ctx.db() as conn:
        text = _text(ctx, conn, q)
        if q.group:
            # Filters run before grouping. Group by rule, selected main host, and the alert's own local clock hour;
            # unhosted alerts remain singletons. Order groups by their newest member and page by group, not alert.
            candidates = store.alert_group_candidates(
                conn, pce_url=url, org_id=org, since=since, rule_type=q.type.value if q.type else None,
                rule_types=types, detectors_in=inside, detectors_not_in=outside, ungrouped_only=q.unprocessed,
                severity=_levels(q), rule_id=q.rule, device=q.device,
                fired_after=q.new_after if q.only_new else None, withdrawn=q.withdrawn, main_host=q.main_host, text=text)
            candidates.sort(key=lambda candidate: (datetime.fromisoformat(candidate["fired_at"]), candidate["id"]),
                            reverse=True)
            zone, _ = display_zone(ctx.settings.current().display)
            severity_rank = {"low": 0, "medium": 1, "high": 2, "critical": 3}
            grouped: dict[tuple[str, str, int, int, int, int] | tuple[str, int], list[sqlite3.Row]] = {}
            for candidate in candidates:
                fired = datetime.fromisoformat(candidate["fired_at"])
                if candidate["main_host"] is None:
                    key: tuple[str, str, int, int, int, int] | tuple[str, int] = ("alert", int(candidate["id"]))
                else:
                    local = fired.astimezone(zone)
                    key = (str(candidate["rule_id"]), str(candidate["main_host"]), local.year, local.month,
                           local.day, local.hour)
                grouped.setdefault(key, []).append(candidate)
            groups = sorted(grouped.values(),
                            key=lambda members: (datetime.fromisoformat(members[0]["fired_at"]), members[0]["id"]),
                            reverse=True)
            total = len(groups)
            alerts_total = len(candidates)
            page = _last_page(q.page, total)
            page_groups = groups[(page - 1) * PAGE:page * PAGE]
            group_data = [(members, [int(m["id"]) for m in members][:100]) for members in page_groups]
            wanted_ids = list(dict.fromkeys(alert_id for _, ids in group_data for alert_id in ids))
            rows_by_id: dict[int, sqlite3.Row] = {}
            for start in range(0, len(wanted_ids), 500):
                batch = wanted_ids[start:start + 500]
                placeholders = ",".join("?" for _ in batch)
                for row in conn.execute(f"SELECT * FROM alerts WHERE id IN ({placeholders})", batch):
                    rows_by_id[int(row["id"])] = row
            rows = [rows_by_id[int(members[0]["id"])] for members, _ in group_data]
            member_rows = [rows_by_id[alert_id] for alert_id in wanted_ids]
            page_group_members = group_data
        else:
            page = q.page
            rows, total = store.list_alerts(conn, pce_url=url, org_id=org, since=since,
                                            rule_type=q.type.value if q.type else None, rule_types=types,
                                            detectors_in=inside, detectors_not_in=outside, ungrouped_only=q.unprocessed,
                                            severity=_levels(q), rule_id=q.rule,
                                            device=q.device, fired_after=q.new_after if q.only_new else None,
                                            withdrawn=q.withdrawn, main_host=q.main_host, text=text,
                                            limit=PAGE, offset=(q.page - 1) * PAGE)
            if not rows and total and _last_page(q.page, total) != q.page:  # past the end: the last page instead
                page = _last_page(q.page, total)
                rows, total = store.list_alerts(
                    conn, pce_url=url, org_id=org, since=since, rule_type=q.type.value if q.type else None,
                    rule_types=types, detectors_in=inside, detectors_not_in=outside, ungrouped_only=q.unprocessed,
                    severity=_levels(q), rule_id=q.rule, device=q.device,
                    fired_after=q.new_after if q.only_new else None, withdrawn=q.withdrawn, main_host=q.main_host,
                    text=text, limit=PAGE, offset=(page - 1) * PAGE)
            alerts_total = total
            member_rows = rows
            page_group_members = []
        new = (store.count_new(conn, pce_url=url, org_id=org, after=q.new_after, since=since)
               if q.new_after is not None else 0)
        recorded = store.devices_recorded_since(conn, pce_url=url, org_id=org) if q.device or q.main_host else None
        matching = (store.count_alerts(
            conn, pce_url=url, org_id=org, since=since, rule_types=types or ((q.type.value,) if q.type else None),
            detectors_in=inside, detectors_not_in=outside, ungrouped_only=q.unprocessed,
            severity=_levels(q), rule_id=q.rule, device=q.device,
            fired_after=q.new_after, withdrawn=q.withdrawn, main_host=q.main_host, text=text) if q.new_after is not None else 0)
        found = store.deliveries(conn, [r["id"] for r in rows])
        about = store.devices(conn, [r["id"] for r in member_rows])
        counts = _counts(conn, pce_url=url, org_id=org, since=since)
    by_alert: dict[int, list[sqlite3.Row]] = {}
    for d in found:
        by_alert.setdefault(d["alert_id"], []).append(d)
    names = display_names(ctx, _hrefs(member_rows) | {d.key for ds in about.values() for d in ds}
                          | {k for k in (q.device, q.main_host) if k and is_host_key(k)})
    items = [_item(ctx, r, by_alert.get(r["id"], []), names, about.get(r["id"], ()), q.new_after) for r in rows]
    if q.group:
        members_by_id = {int(r["id"]): _item(ctx, r, [], names, about.get(r["id"], ()), q.new_after)
                         for r in member_rows}
        for item, (members, ids) in zip(items, page_group_members, strict=True):
            loaded_members = [members_by_id[alert_id] for alert_id in ids]
            item.group_size = len(members)
            item.group_ids = ids
            item.group_ids_truncated = len(members) > len(ids)
            item.group_members = [AlertGroupMember(id=member.id, fired_at=member.fired_at, summary=member.summary)
                                  for member in loaded_members]
            item.severity = max((Severity(m["severity"]) for m in members), key=lambda s: severity_rank[s.value])
            item.is_new = any(q.new_after is not None and datetime.fromisoformat(m["fired_at"]) > q.new_after
                              for m in members)
    return AlertList(items=items, new=new,
                     hosts_recorded_since=recorded if recorded is not None and recorded > since else None,
                     new_matching=matching, device_name=names.get(q.device or q.main_host or ""),
                     total=total, alerts_total=alerts_total, page=page,
                     page_size=PAGE, counts=counts)


def _last_page(page: int, total: int) -> int:
    """A page past the end (the list got shorter since the address was written) is the last one there is."""
    return min(page, max(1, -(-total // PAGE)))


HOST_RULES = 3
_RANK = {Severity.LOW: 0, Severity.MEDIUM: 1, Severity.HIGH: 2, Severity.CRITICAL: 3}


def list_hosts(ctx: AppContext, q: AlertQuery, *, now: datetime | None = None) -> AlertHostList:
    """The same alerts as list_alerts, one row per host: the highest severity first, then how many of that severity,
    then the latest."""
    at = (now or datetime.now(UTC)).astimezone(UTC)
    url, org = _pce(ctx)
    since = at - timedelta(days=q.days)
    types, inside, outside = category_filter(q.category) if q.category else (None, None, None)
    with ctx.db() as conn:
        text = _text(ctx, conn, q)
        matching = store.alert_group_candidates(
            conn, pce_url=url, org_id=org, since=since, rule_type=q.type.value if q.type else None,
            rule_types=types, detectors_in=inside, detectors_not_in=outside, ungrouped_only=q.unprocessed,
            severity=_levels(q), rule_id=q.rule, device=q.device,
            withdrawn=q.withdrawn, main_host=q.main_host, text=text)
        new = (store.count_new(conn, pce_url=url, org_id=org, after=q.new_after, since=since)
               if q.new_after is not None else 0)
        counts = _counts(conn, pce_url=url, org_id=org, since=since)
        recorded = store.devices_recorded_since(conn, pce_url=url, org_id=org)

    def is_new(row: sqlite3.Row) -> bool:
        return q.new_after is not None and datetime.fromisoformat(row["fired_at"]) > q.new_after

    fresh = [r for r in matching if is_new(r)]
    found = fresh if q.only_new and q.new_after is not None else matching
    by_host: dict[str | None, list[sqlite3.Row]] = {}
    for r in found:
        by_host.setdefault(r["filed_host"], []).append(r)
    lang = ctx.settings.current().display.language
    rows = []
    for key, members in by_host.items():
        levels = Counter(Severity(m["severity"]) for m in members)
        rules = Counter(m["rule_id"] for m in members)
        titles = {m["rule_id"]: rule_words(m["rule_name"], m["pack_key"], m["message_key"], lang)
                  for m in reversed(members)}  # the newest one's words: a rule may have been renamed
        rows.append(AlertHostRow(
            key=key, name="" if key is None else key.removeprefix("ip:"),
            severity=max(levels, key=_RANK.__getitem__), levels=dict(levels), total=len(members),
            new=sum(1 for m in members if is_new(m)),
            last_at=max(datetime.fromisoformat(m["fired_at"]) for m in members),
            rules=[RuleCount(name=titles[rid], count=n) for rid, n in rules.most_common(HOST_RULES)],
            rules_more=max(0, len(rules) - HOST_RULES)))
    rows.sort(key=lambda r: (_RANK[r.severity], r.levels[r.severity], r.last_at), reverse=True)
    page = _last_page(q.page, len(rows))
    shown = rows[(page - 1) * PAGE:page * PAGE]
    # only the page's: the name of a workload the inventory no longer has is looked up in the flows, one by one
    names = display_names(ctx, {r.key for r in shown if r.key is not None and is_host_key(r.key)})
    for host in shown:
        host.name = names.get(host.key or "") or host.name
    return AlertHostList(items=shown, total=len(rows), alerts_total=len(found),
                         page=page, page_size=PAGE, counts=counts, new=new, new_matching=len(fresh),
                         hosts_recorded_since=recorded if recorded is not None and recorded > since else None)


def _link(ctx: AppContext, row: sqlite3.Row) -> str:
    """The PCE console's front page. A deep link to the workload (#/workloads/<uuid>) is not documented by Illumio
    and could not be confirmed on lab without a console sign-in (P4 acceptance), so none is made."""
    return console_url(ctx.settings.current().pce)


def _detection(ctx: AppContext, facts: dict[str, Any], subject: str) -> sqlite3.Row | None:
    """The detection a lateral alert was raised for, when it is still stored: the same id and the alert's subject (its
    fingerprint) — a flow store rebuilt after a PCE switch gives ids again to other detections."""
    det_id = facts.get("detection_id")
    if not isinstance(det_id, int):
        return None
    try:
        with ctx.flows().connect() as conn:
            require_same_pce(conn, ctx.settings.current().pce)
            row = detection_store.detection_by_id(conn, det_id)
    except BindingMismatch:
        return None
    return row if row is not None and row["fingerprint"] == subject else None


def _timeline(ctx: AppContext, row: sqlite3.Row, rule: str, detection: sqlite3.Row | None,
              lang: Language) -> list[TimelineEntry]:
    """The alert, and around it the same host's detections and PCE events from a day before it was first seen."""
    fired = datetime.fromisoformat(row["fired_at"])
    out = [TimelineEntry(at=fired, kind="alert", text=translate(lang, "timeline_alert", {"rule": rule}))]
    if detection is None:
        return out
    # when the alert's own connections started and when the last of them was, not "detected": the start alone read as
    # an alert that came an hour late (6.30.0)
    first, last = (datetime.fromisoformat(row[k]) for k in ("first_seen", "last_seen"))
    out += [TimelineEntry(at=at, kind="detection", text=translate(lang, key)) for at, key, there in (
        (first, "timeline_first_connection", True),
        (last, "timeline_last_connection", first < last <= fired)) if there]
    host = detection["subject_key"]
    start = datetime.fromisoformat(row["first_seen"]) - TIMELINE_BEFORE
    end = max(fired, datetime.fromisoformat(row["last_seen"]))
    try:
        with ctx.flows().connect() as conn:
            require_same_pce(conn, ctx.settings.current().pce)
            dets = detection_store.detection_counts_of_subject(conn, host, start=start, end=end, but=int(detection["id"]))
            evs = event_store.event_counts_for_workload(conn, host, start=start, end=end)
    except BindingMismatch:
        return out
    # one line for the same thing said again: a host that repeats itself (sixteen of one detection, five interface
    # updates on .106) filled the timeline and pushed the rest out of sight
    for d in dets:
        name_key = DETECTOR_NAME_KEYS.get(DetectorKind(d["detector"]))
        out.append(_repeated(d, "detection", translate(
            lang, "timeline_detection", {"detector": translate(lang, name_key) if name_key else d["detector"],
                                         "severity": translate(lang, SEVERITY_WORDS[d["severity"]])})))
    for e in evs:
        cls = f" ({e['tamper_classification']})" if e["tamper_classification"] else ""
        meaning = EVENT_DESC_KEYS.get(e["event_type"])
        out.append(_repeated(e, "event", f"{e['event_type']}{cls}", translate(lang, meaning) if meaning else None))
    return sorted(out, key=lambda e: (e.at, e.kind != "detection"))


def _repeated(r: sqlite3.Row, kind: Literal["detection", "event"], text: str, detail: str | None = None) -> TimelineEntry:
    return TimelineEntry(at=datetime.fromisoformat(r["first"]), kind=kind, text=text, count=r["n"], detail=detail,
                         until=datetime.fromisoformat(r["last"]) if r["n"] > 1 else None)


SEVERITY_WORDS = {"low": "severity_low", "medium": "severity_medium", "high": "severity_high",
                  "critical": "severity_critical"}


def _beyond(ctx: AppContext, params: dict[str, Any], lang: Language) -> list[str]:
    tz, label = display_zone(ctx.settings.current().display)
    out = []
    for f in beyond_vendor(params):
        values = dict(f.params)
        if "at" in values:
            try:
                local = datetime.fromisoformat(values["at"]).astimezone(tz)
                values["at"] = f"{local.strftime('%Y-%m-%d %H:%M')} {label or local.strftime('%Z')}".rstrip()
            except ValueError:
                pass
        out.append(translate(lang, f.text_key, values))
    return out


def _quarantine(ctx: AppContext, detection: sqlite3.Row | None) -> QuarantineEligibility:
    from illumio_ops.services import (
        quarantine,  # the quarantine service reads the alert views' neighbours
    )

    none = QuarantineEligibility(eligible=False, reason="no_subject", no_enforcement=False, key=None, name=None)
    if detection is None:
        return none
    try:
        target = quarantine.eligibility(ctx, detection["subject_key"])
    except BindingMismatch:
        return none
    if target is None:
        return none
    return QuarantineEligibility(eligible=target.ok, reason=target.reason, no_enforcement=target.no_enforcement,
                                 key=target.key, name=target.name)


def alert_detail(ctx: AppContext, alert_id: int) -> AlertDetail | None:
    url, org = _pce(ctx)
    with ctx.db() as conn:
        row = store.get_alert(conn, alert_id, pce_url=url, org_id=org)
        if row is None:
            return None
        deliveries = store.deliveries(conn, [alert_id])
        notes = store.notes(conn, alert_id)
        about = store.devices(conn, [alert_id]).get(alert_id, [])
    item = _item(ctx, row, deliveries, display_names(ctx, _hrefs([row]) | {d.key for d in about}), about)
    evidence = json.loads(row["evidence_json"]) if row["evidence_json"] else None
    lang = ctx.settings.current().display.language
    params = json.loads(row["params_json"])
    facts = json.loads(row["facts_json"])
    detection = _detection(ctx, facts, row["subject_key"]) if item.rule_type is AlertRuleType.LATERAL else None
    return AlertDetail(
        **item.model_dump(), params=params, facts=facts,
        confidence=json.loads(row["confidence_json"]), first_seen=datetime.fromisoformat(row["first_seen"]),
        last_seen=datetime.fromisoformat(row["last_seen"]), evidence_kind=evidence["kind"] if evidence else None,
        console_link=_link(ctx, row),
        notes=[NoteView(id=n["id"], body=n["body"], created_by=n["created_by"],
                        created_at=datetime.fromisoformat(n["created_at"])) for n in notes],
        timeline=_timeline(ctx, row, item.rule_name, detection, lang),
        beyond_vendor=_beyond(ctx, params, lang) if item.rule_type is AlertRuleType.LATERAL else [],
        quarantine=_quarantine(ctx, detection), next_steps=next_steps(alert_view(row), lang, on_page=True),
        device_facts=_device_facts(ctx, [d.key for d in about]), known=known_state(ctx, row))


def _device_facts(ctx: AppContext, keys: Sequence[str]) -> dict[str, DeviceFacts]:
    """What the inventory holds now about each host an alert names: read from the store, the PCE is not asked. A
    store that is another PCE's (a switch not yet cleared) says nothing about these hosts."""
    hrefs = {k for k in keys if not k.startswith("ip:")}
    if not hrefs:
        return {}
    none = {k: DeviceFacts(in_inventory=False, environment=None, enforcement_mode=None) for k in hrefs}
    s = ctx.settings.current()
    try:
        with ctx.flows().connect() as conn:
            require_same_pce(conn, s.pce)
            found = {w.href: w for w in workloads.all_workloads(conn) if w.href in hrefs}
            sets = label_store.label_sets(conn, {w.label_set for w in found.values() if w.label_set is not None})
    except BindingMismatch:
        return {}  # nothing is known: not the same as "not in the inventory"
    env_key = s.lateral.environment_label_key
    for href, w in found.items():
        labels = sets.get(w.label_set, {}) if w.label_set is not None else {}
        none[href] = DeviceFacts(in_inventory=True, environment=labels.get(env_key),
                                 enforcement_mode=w.enforcement_mode)
    return none


# How far from the alert's own time its connection is looked for again: a connection's records arrive over the
# collector's overlap, and when the VEN's comes after a firewall's, the VEN's is the one kept — with its own time (lab
# .106, alert 1677: raised on 17:30:19, the connection then stood at 17:33:08, and the alert showed no evidence).
NEARBY = OVERLAP


def _flow_evidence(ctx: AppContext, row: sqlite3.Row, seg: FlowSegment, now: datetime,
                   ) -> tuple[FlowSegment, FlowQuery, EvidenceNote | None]:
    """The connections a flow alert was raised on, as the store has them now, and the segment that shows them."""
    def read(spec: FilterSpec) -> FlowQuery:
        return query_flows(ctx, spec, limit=EVIDENCE_LIMIT, order="last_detected_desc")

    f = seg.filter
    first = read(f)
    if first.rows:
        return seg, first, None
    if row["withdrawn_at"] is not None:  # what it was the reply of: the same two hosts the other way, same protocol,
        protocols = {p.proto for p in f.ports}  # as near in time as the store pairs them (domain/echo.py)
        spec = f.model_copy(update={"src": f.dst, "dst": f.src, "start": f.start - MIRROR_WINDOW,
                                    "end": f.end + MIRROR_WINDOW,
                                    "ports": tuple(PortProto(port=None, proto=p) for p in sorted(protocols, key=str))})
        note: EvidenceNote = "reply"
    else:
        spec = f.model_copy(update={"start": f.start - NEARBY, "end": f.end + NEARBY})
        note = "nearby"
    found = read(spec)
    if found.rows:
        return seg.model_copy(update={"filter": spec}), found, note
    kept_from = ctx.traffic_floor(ctx.settings.current().collection.retention.flow_days, now)
    return seg, first, "expired" if f.end < kept_from else "missing"


def _evidence_row(ctx: AppContext, alert_id: int) -> sqlite3.Row | None:
    url, org = _pce(ctx)
    with ctx.db() as conn:
        return store.get_alert(conn, alert_id, pce_url=url, org_id=org)


def evidence_segment(ctx: AppContext, alert_id: int) -> tuple[str | None, dict[str, Any] | None] | None:
    """What the Investigate page opens for an alert: the segment its evidence is read with."""
    row = _evidence_row(ctx, alert_id)
    if row is None:
        return None
    if not row["evidence_json"]:
        return None, None
    evidence = json.loads(row["evidence_json"])
    if evidence["kind"] != "flow":
        return evidence["kind"], evidence["segment"]
    seg, _, _ = _flow_evidence(ctx, row, FlowSegment.model_validate(evidence["segment"]), datetime.now(UTC))
    return "flow", seg.model_dump(mode="json")


def alert_evidence(ctx: AppContext, alert_id: int, *, now: datetime | None = None) -> AlertEvidence | None:
    row = _evidence_row(ctx, alert_id)
    if row is None:
        return None
    evidence = json.loads(row["evidence_json"]) if row["evidence_json"] else {"kind": None, "segment": None}
    kind, segment = evidence["kind"], evidence["segment"]
    if kind == "flow" and segment is not None:
        _, q, note = _flow_evidence(ctx, row, FlowSegment.model_validate(segment),
                                    (now or datetime.now(UTC)).astimezone(UTC))
        return AlertEvidence(kind="flow", rows=[r.model_dump(mode="json") for r in q.rows], limit_hit=q.limit_hit,
                             coverage=q.coverage, note=note)
    if kind == "event" and segment is not None:
        eseg = EventSegment.model_validate(segment).model_copy(update={"limit": EVIDENCE_LIMIT})
        e = event_detail(ctx, eseg)
        return AlertEvidence(kind="event", rows=[r.model_dump(mode="json", exclude={"raw"}) for r in e.rows],
                             limit_hit=e.limit_hit, coverage=e.coverage)
    return AlertEvidence(kind=None, rows=[], limit_hit=False, coverage=None)


def add_note(ctx: AppContext, alert_id: int, *, body: str, by: str) -> AlertDetail | None:
    if alert_detail(ctx, alert_id) is None:
        return None
    with ctx.db() as conn:
        store.add_note_once(conn, alert_id, body=body, created_by=by, at=datetime.now(UTC))
    return alert_detail(ctx, alert_id)


def explain(ctx: AppContext, alert_id: int, req: ExplainRequest) -> PolicyExplanation | None:
    row = _evidence_row(ctx, alert_id)
    if row is None:
        return None
    if not row["evidence_json"] or json.loads(row["evidence_json"])["kind"] != "flow":
        raise NotFlowAlert
    return explain_flow(ctx, Endpoint(href=req.src_href, ip=req.src_ip), Endpoint(href=req.dst_href, ip=req.dst_ip),
                        req.port, req.proto)
