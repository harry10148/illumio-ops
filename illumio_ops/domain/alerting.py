"""Alert evaluation: pure functions from rules and facts to triggers, and the cooldown / throttle gate.

The service layer reads the facts (new events, flow increments, detections, the collection's own health),
calls these, and stores what they return. A trigger carries a message key and parameters, never text, and
the analysis segment that reproduces its evidence (spec §6.5.2).
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from illumio_ops.domain.alert_devices import (
    Device,
    capped,
    devices_of_detection,
    devices_of_events,
    is_host_key,
)
from illumio_ops.domain.alertrules import (
    BandwidthRule,
    EventRule,
    LateralRule,
    RuleBase,
    SystemRule,
    TrafficRule,
    VolumeRule,
    event_matches,
)
from illumio_ops.domain.filter import (
    EndpointFilter,
    IpLists,
    LabelGroups,
    endpoint_matches,
)
from illumio_ops.domain.focus import DETECTION_TITLE_KEYS
from illumio_ops.domain.segment import EventFilter, EventSegment, FlowSegment
from illumio_ops.domain.values import (
    SEVERITY_ORDER,
    AlertRuleType,
    DetectorKind,
    IngestSource,
    SegmentView,
    Severity,
    SystemCheck,
    ThresholdType,
    alert_severity_of_event,
)

Gap = tuple[datetime, datetime, str]
EVIDENCE_ROWS = 200
# An event this much older than the evaluation came in late (the daily re-read, a VEN that was offline).
LATE_AFTER = timedelta(hours=2)
# A source or job failing this many times in a row is reported (5.x's watchdog threshold).
FAILURES_TO_REPORT = 3
# The PCE health probe (every 5 minutes) failing this many times in a row is reported: a PCE reporting itself
# unhealthy for a minute or two (lab 2026-11-08: a service restarting) is not.
PROBE_FAILURES_TO_REPORT = 2
# A run that takes this long is not coming back: its job is skipped every time from then on, without a failure. The
# jobs that can take hours by themselves (a backfill, a report over weeks, a clean-up of a large store) are given a day.
STUCK_MINUTES, LONG_STUCK_MINUTES = 120, 24 * 60
LONG_JOBS = frozenset({"collect_backfill", "collect_backfill_manual", "collect_archive", "collect_retention", "collect_traffic", "reports_run",
                       "reports_run_pce"})
# Once the PCE passes its checks again, its alert waits for a second good one, as it waited for a second bad one, and up
# to CATCH_UP for the collections: it then also says whether the data of that time is whole.
PASSING_AGAIN = timedelta(minutes=5)
CATCH_UP = timedelta(minutes=15)
# Short of room until this much more than the warning level is free: not over, short and over again by turns.
DISK_ROOM = 1.1
# A SIEM destination that has taken nothing for this long is reported, however little waits for it: on .106 the backlog
# warning (50,000 records) is two months of its events.
SIEM_DOWN_MINUTES = 30
# Days left at which an expiring certificate is reported, each once more. Four weeks first: a certificate authority may
# take that long, and one that renews by itself is replaced at 30 days left, before this speaks.
CERTIFICATE_STAGES = (0, 3, 7, 14, 28)

EVENT_MESSAGE_KEYS: Mapping[ThresholdType, str] = {
    ThresholdType.IMMEDIATE: "alert_event_immediate", ThresholdType.COUNT: "alert_event_count",
}
# An immediate event alert about no host says who made the change instead, or neither.
EVENT_SUBJECT_KEYS: Mapping[str, str] = {"actor": "alert_event_immediate_actor", "none": "alert_event_immediate_none"}
FLOW_MESSAGE_KEYS: Mapping[AlertRuleType, str] = {
    AlertRuleType.TRAFFIC: "alert_traffic", AlertRuleType.VOLUME: "alert_volume",
    AlertRuleType.BANDWIDTH: "alert_bandwidth",
}
# A lateral alert reads like the focus-list item of its detection: the same sentence in both places.
LATERAL_MESSAGE_KEYS: Mapping[DetectorKind, str] = DETECTION_TITLE_KEYS
SYSTEM_MESSAGE_KEYS: Mapping[SystemCheck, str] = {
    SystemCheck.PCE_HEALTH: "alert_system_pce_health", SystemCheck.COLLECTION_FAILING: "alert_system_collection_failing",
    SystemCheck.DATA_LOSS: "alert_system_data_loss", SystemCheck.JOB_FAILING: "alert_system_job_failing",
    SystemCheck.DISK_LOW: "alert_system_disk_low", SystemCheck.SIEM_BACKLOG: "alert_system_siem_backlog",
    SystemCheck.REPORT_FAILING: "alert_system_report_failing",
    SystemCheck.CHANNEL_FAILING: "alert_system_channel_failing",
    SystemCheck.CERTIFICATE_EXPIRING: "alert_system_certificate_expiring",
}


# The checks that report a state, which ends: their alerts say so when it does. The others report something that
# happened (a gap that stays, a report not made) or that comes nearer (a certificate's end).
STATE_CHECKS = frozenset({SystemCheck.PCE_HEALTH, SystemCheck.COLLECTION_FAILING, SystemCheck.JOB_FAILING,
                          SystemCheck.DISK_LOW, SystemCheck.SIEM_BACKLOG, SystemCheck.CHANNEL_FAILING})
# The collections whose failures a PCE that does not answer explains, and whose data its alert speaks of when it is over.
PCE_SOURCES = (IngestSource.EVENTS.value, IngestSource.TRAFFIC.value)


@dataclass(frozen=True)
class Confidence:
    """What the reader needs to weigh an alert (anti-goal 8): data delay, the period looked at, how many of
    the records carry the field it depends on, and any collection gap inside it."""
    latency_seconds: int | None = None
    window: tuple[datetime, datetime] | None = None
    field: str | None = None
    covered: int | None = None
    total: int | None = None
    incomplete_gaps: tuple[Gap, ...] = ()


@dataclass(frozen=True)
class Trigger:
    rule_id: str
    rule_type: AlertRuleType
    subject_key: str
    severity: Severity
    first_seen: datetime
    last_seen: datetime
    late: bool
    message_key: str
    params: Mapping[str, Any]
    facts: Mapping[str, Any]
    evidence: FlowSegment | EventSegment | None
    confidence: Confidence
    grouped_annotation: int | None = None
    devices: tuple[Device, ...] = ()  # the hosts the alert is about (domain/alert_devices), at most MAX_DEVICES
    devices_more: int = 0             # how many more there were
    cooldown_key: str | None = None   # what the cooldown and throttle count by, when finer than the subject
    ongoing: bool = False             # it reports a state that will end (STATE_CHECKS)

    @property
    def gate_key(self) -> str:
        return self.cooldown_key or self.subject_key


@dataclass(frozen=True)
class RuleState:
    last_fired_at: datetime | None
    recent: tuple[datetime, ...]  # when the throttle let one through, within its period


@dataclass(frozen=True)
class GateResult:
    allowed: bool
    reason: Literal["ok", "cooldown", "throttle"]
    next_allowed_at: datetime | None
    state: RuleState


def gate(rule: RuleBase, state: RuleState | None, now: datetime) -> GateResult:
    """Cooldown first, then a sliding-window throttle whose whole period is honoured (5.x cut it at 24 h)."""
    state = state or RuleState(None, ())
    period = timedelta(minutes=rule.throttle.period_minutes) if rule.throttle else None
    recent = tuple(t for t in state.recent if period is not None and t > now - period)
    kept = RuleState(state.last_fired_at, recent)
    if rule.cooldown_minutes and state.last_fired_at is not None:
        until = state.last_fired_at + timedelta(minutes=rule.cooldown_minutes)
        if now < until:
            return GateResult(False, "cooldown", until, kept)
    if rule.throttle is not None and period is not None and len(recent) >= rule.throttle.count:
        return GateResult(False, "throttle", recent[0] + period, kept)
    return GateResult(True, "ok", None, RuleState(now, (*recent, now) if rule.throttle else ()))


# ── facts ────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class EventFact:
    href: str
    event_type: str
    status: str | None
    severity: str | None
    timestamp: datetime
    host_key: str | None
    hostname: str | None
    raw: Mapping[str, Any]
    actor: str | None = None  # who made the change, for events about no host (a user, a service account)
    hosts: tuple[str, ...] = ()  # every workload the event is about (one event of a system task can name several)


@dataclass(frozen=True)
class IncrementTopFact:
    src: str
    dst: str
    port: int | None
    proto: int
    connections: int
    mbps: float | None
    src_key: str | None = None  # the hosts' keys (the names above are for reading)
    dst_key: str | None = None


@dataclass(frozen=True)
class IncrementFacts:
    connections: int
    bytes: int | None
    bytes_rows: int
    rows: int
    new_rows: int
    max_mbps: float | None
    top: tuple[IncrementTopFact, ...] = ()
    gaps: tuple[Gap, ...] = ()
    latency_seconds: int | None = None


@dataclass(frozen=True)
class EndFact:
    """One host a detection is about: a source ("s") or a target ("t"), with its current labels."""
    role: Literal["s", "t"]
    href: str | None
    ip: str
    labels: Mapping[str, str]


@dataclass(frozen=True)
class DetectionFact:
    id: int
    detector: DetectorKind
    fingerprint: str
    subject_key: str
    subject_name: str      # the host's name (the key itself when the store has none)
    severity: Severity
    critical_asset: bool
    late: bool
    first_seen: datetime
    last_seen: datetime
    summary: Mapping[str, Any]
    segment: FlowSegment
    confidence: Mapping[str, Any]
    is_new: bool
    severity_rose: bool
    ends: tuple[EndFact, ...] | None = None  # None: stored before detections kept their ends


@dataclass(frozen=True)
class ProbeFact:
    checked_at: datetime
    failures: tuple[str, ...]  # the probes that did not pass
    consecutive: int = 1       # failed probes in a row, ending with this one
    # Why the failing probe failed: its category and i18n key (pce.health), the HTTP status, and the PCE's notes.
    category: str = ""
    detail_key: str = ""
    http_status: int | None = None
    notes: tuple[str, ...] = ()
    since: datetime | None = None  # the first check that went as this one did, failing or passing


@dataclass(frozen=True)
class SourceFact:
    source: str
    consecutive_failures: int
    last_error: str | None
    since: datetime | None


@dataclass(frozen=True)
class GapFact:
    id: int
    source: str
    kind: str
    start: datetime
    end: datetime


@dataclass(frozen=True)
class JobFact:
    job_id: str
    consecutive_failures: int
    last_error: str | None
    running_minutes: int = 0  # how long its current run has taken; 0: none is going on


@dataclass(frozen=True)
class SiemFact:
    destination_id: str
    destination: str
    pending: int        # records not sent yet, over the destination's sources
    warn: int           # the backlog the operator set as too far behind
    dlq_full: bool
    failing: bool       # its last send failed
    error: str | None
    down_minutes: int = 0  # how long a source has got nothing through, while it keeps trying


@dataclass(frozen=True)
class ChannelFact:
    """An enabled notification channel whose sends fail in a row."""
    channel: str
    consecutive_failures: int
    error: str | None
    since: datetime | None  # when it last took a message


@dataclass(frozen=True)
class CertificateFact:
    place: str           # web, pce, siem, smtp
    key: str             # the destination's id, or the place
    name: str            # the server's or the destination's name; empty for the web UI's own
    not_after: datetime
    renewed: bool = False  # web: a newer one is there, used after a restart


# What went wrong with a schedule's report -> the sentence saying so (services.alerts.messages.report_reading).
REPORT_PROBLEM_KEYS: Mapping[str, str] = {
    "not_made": "alert_report_not_made", "mail_failed": "alert_report_mail_failed",
    "mail_partial": "alert_report_mail_partial", "mail_no_smtp": "alert_report_mail_no_smtp",
    "mail_interrupted": "alert_report_mail_interrupted",
}


@dataclass(frozen=True)
class ReportFact:
    """One report of a schedule that is over and did not reach its reader (spec 2026-11-27 §1)."""
    report_id: int
    schedule_id: str
    schedule: str       # its name; the id when the schedule was deleted since
    report_type: str
    problem: str        # a REPORT_PROBLEM_KEYS key
    error_key: str = ""  # not_made: the report's own reason (an i18n key)
    detail: str = ""     # the report's error detail, or what the mail server said


@dataclass(frozen=True)
class SystemFacts:
    probe: ProbeFact | None
    sources: tuple[SourceFact, ...] = ()
    new_gaps: tuple[GapFact, ...] = ()
    jobs: tuple[JobFact, ...] = ()
    disk_free_bytes: int | None = None
    disk_warn_bytes: int | None = None
    siem: tuple[SiemFact, ...] = ()
    reports: tuple[ReportFact, ...] = ()  # the schedules' reports not looked at yet that went wrong
    channels: tuple[ChannelFact, ...] = ()
    certificates: tuple[CertificateFact, ...] = ()
    channels_on: tuple[str, ...] = ()        # the enabled ones, failing or not
    missing: tuple[GapFact, ...] = ()        # the data that is not here now, for whatever reason
    # an alert that the PCE fails its health checks still stands, on every channel the rule being evaluated would go to
    pce_told: bool = False


# ── events ───────────────────────────────────────────────────────────────────

def _highest(severities: Sequence[Severity]) -> Severity:
    return max(severities, key=SEVERITY_ORDER.index)


def _event_trigger(rule: EventRule, matched: Sequence[EventFact], subject: str, *, now: datetime,
                   facts: Mapping[str, Any], window: tuple[datetime, datetime], host: str | None,
                   cooldown_key: str | None = None) -> Trigger:
    severity = rule.severity or _highest([alert_severity_of_event(e.severity) for e in matched])
    types = tuple(sorted({e.event_type for e in matched}))
    evidence = EventSegment(filter=EventFilter(start=window[0], end=window[1], event_types=types,
                                               host_hrefs=(host,) if host else ()),
                            view=SegmentView.DETAIL, limit=EVIDENCE_ROWS)
    first, last = min(e.timestamp for e in matched), max(e.timestamp for e in matched)
    names = sorted({e.hostname for e in matched if e.hostname and e.host_key})
    actors = sorted({e.actor for e in matched if e.actor})
    key = EVENT_MESSAGE_KEYS[rule.threshold]
    if rule.threshold is ThresholdType.IMMEDIATE and not names:
        key = EVENT_SUBJECT_KEYS["actor" if actors else "none"]
    # the hosts of the events that fired the rule now (a count rule's earlier matches in its window are a number
    # only: they are not read again for their hosts)
    devices, more = capped(devices_of_events(h for e in matched for h in (e.hosts or (e.host_key,))))
    return Trigger(
        devices=devices, devices_more=more, cooldown_key=cooldown_key,
        rule_id=rule.id, rule_type=AlertRuleType.EVENT, subject_key=subject, severity=severity, first_seen=first,
        last_seen=last, late=all(e.timestamp < now - LATE_AFTER for e in matched),
        message_key=key, params={"event_types": list(types), "hosts": names[:10], "hosts_total": len(names),
                                 "actors": actors[:10]},
        facts=facts, evidence=evidence, confidence=Confidence(window=window))


Span = tuple[datetime, datetime]  # after the first, up to and with the second


def full_windows(times: Sequence[datetime], new: Sequence[datetime], width: timedelta,
                 threshold: int) -> tuple[int, list[Span]]:
    """The most matches any period of this width holds, among those with a new match in them; and every such period
    that holds the threshold, joined where they meet. The periods follow the events, not the evaluation: counted back
    from the evaluation, five failed sign-ins in nine minutes were split between two collections, and everything
    collected after an outage was too old. All of them, not the fullest: a burst of harmless failures must not hide
    another in the same batch."""
    fresh, ordered = sorted(new), sorted(times)
    most = 0
    full: list[Span] = []
    first = held = 0  # ordered[first:i + 1] is within width of ordered[i]; fresh[:held] ended before it
    for i, end in enumerate(ordered):
        while ordered[first] <= end - width:
            first += 1
        while held < len(fresh) and fresh[held] <= end - width:
            held += 1
        if held == len(fresh) or fresh[held] > end:
            continue
        n = i + 1 - first
        most = max(most, n)
        if n >= threshold:
            if full and end - width <= full[-1][1]:
                full[-1] = (full[-1][0], end)
            else:
                full.append((end - width, end))
    return most, full


def event_cooldown_key(rule: EventRule, e: EventFact) -> str:
    """What one alert of an immediate rule is about, for its cooldown: the host; without one, the event type and who
    did it — a second administrator's change within the hour is not the first one's again."""
    if e.host_key:
        return e.host_key
    return f"{e.event_type}|{e.actor}" if e.actor and rule.threshold_count == 1 else e.event_type


def evaluate_event_rule(rule: EventRule, new: Sequence[EventFact], window_matches: int, *,
                        now: datetime, spans: Sequence[Span] = ()) -> list[Trigger]:
    """immediate: this evaluation's new matches, per host (per event type and actor when the event names no host),
    each group with at least threshold_count. count: window_matches (the most matches a period of the rule's length
    holds) reaches threshold_count and at least one of them is new (5.x semantics); spans: the periods that do, found
    by the caller with full_windows. The alert is about the new matches in any of them."""
    matched = [e for e in new if event_matches(rule, e.raw)]
    if not matched:
        return []
    if rule.threshold is ThresholdType.COUNT:
        if window_matches < rule.threshold_count:
            return []
        window = (now - timedelta(minutes=rule.window_minutes), now)
        if spans:  # a batch can span days: a match in none of them has no part in the alert
            window = (spans[0][0], spans[-1][1])
            matched = [e for e in matched if any(a < e.timestamp <= b for a, b in spans)]
        return [_event_trigger(rule, matched, rule.id, now=now, window=window, host=None,
                               facts={"matches": window_matches, "new_matches": len(matched),
                                      "threshold": rule.threshold_count, "window_minutes": rule.window_minutes})]
    groups: dict[str, list[EventFact]] = {}
    for e in matched:
        groups.setdefault(event_cooldown_key(rule, e), []).append(e)
    out = []
    for key, events in groups.items():
        subject = events[0].host_key or events[0].event_type
        if len(events) < rule.threshold_count:
            continue
        first, last = min(e.timestamp for e in events), max(e.timestamp for e in events)
        host = events[0].host_key
        out.append(_event_trigger(rule, events, subject, now=now, host=host, cooldown_key=key,
                                  window=(first, last + timedelta(seconds=1)),
                                  facts={"matches": len(events), "threshold": rule.threshold_count}))
    return out


# ── flow rules ───────────────────────────────────────────────────────────────

def _flow_trigger(rule: TrafficRule | BandwidthRule | VolumeRule, facts: IncrementFacts, *, window: tuple[datetime, datetime],
                  values: Mapping[str, Any], params: Mapping[str, Any] | None = None,
                  bytes_field: bool) -> Trigger:
    assert rule.severity is not None  # flow rules require one
    top = [{"src": t.src, "dst": t.dst, "port": t.port, "proto": t.proto, "connections": t.connections,
            "mbps": t.mbps} for t in facts.top]
    ends: list[Device] = []
    for t in facts.top:
        for key, role in ((t.src_key, "source"), (t.dst_key, "destination")):
            if key and is_host_key(key) and Device(key, role) not in ends:  # type: ignore[arg-type]
                ends.append(Device(key, role))  # type: ignore[arg-type]
    devices, more = capped(tuple(ends))
    return Trigger(
        devices=devices, devices_more=more,
        rule_id=rule.id, rule_type=AlertRuleType(rule.type), subject_key=rule.id, severity=rule.severity,
        first_seen=window[0], last_seen=window[1], late=False, message_key=FLOW_MESSAGE_KEYS[AlertRuleType(rule.type)],
        params={"window_minutes": rule.window_minutes, "top": top, **(params or {})},
        facts={**values, "rows": facts.rows},
        evidence=FlowSegment(filter=rule.condition.within(*window), view=SegmentView.DETAIL, limit=EVIDENCE_ROWS),
        confidence=Confidence(latency_seconds=facts.latency_seconds, window=window,
                              field="bytes" if bytes_field else None,
                              covered=facts.bytes_rows if bytes_field else None,
                              total=facts.rows if bytes_field else None, incomplete_gaps=facts.gaps))


def evaluate_traffic_rule(rule: TrafficRule, facts: IncrementFacts, *, now: datetime,
                          window: tuple[datetime, datetime]) -> Trigger | None:
    """Connections that grew within the window (spec §6.6 F12: the PCE's counts are daily totals)."""
    if facts.new_rows == 0 or facts.connections < rule.threshold_connections:
        return None
    return _flow_trigger(rule, facts, window=window, bytes_field=False,
                         values={"connections": facts.connections, "threshold": rule.threshold_connections})


def evaluate_volume_rule(rule: VolumeRule, facts: IncrementFacts, *, now: datetime,
                         window: tuple[datetime, datetime]) -> Trigger | None:
    """No byte data is not "below the threshold": the caller records the rule as no_data."""
    if facts.new_rows == 0 or facts.bytes is None or facts.bytes_rows == 0:
        return None
    mb = facts.bytes / 2**20
    if mb < rule.threshold_mb:
        return None
    return _flow_trigger(rule, facts, window=window, bytes_field=True,
                         values={"mb": round(mb, 3), "threshold": rule.threshold_mb})


def evaluate_bandwidth_rule(rule: BandwidthRule, facts: IncrementFacts, *, now: datetime,
                            window: tuple[datetime, datetime]) -> Trigger | None:
    """A rate is bytes over the flow time they span: a lower bound, as in 5.x calculate_mbps."""
    if facts.max_mbps is None or facts.bytes_rows == 0 or facts.max_mbps < rule.threshold_mbps:
        return None
    return _flow_trigger(rule, facts, window=window, bytes_field=True,
                         values={"mbps": round(facts.max_mbps, 3), "threshold": rule.threshold_mbps},
                         params={"lower_bound": True})


# ── lateral ──────────────────────────────────────────────────────────────────

def excluded(exclude: EndpointFilter | None, ends: Sequence[EndFact] | None, ip_lists: IpLists | None = None,
             label_groups: LabelGroups | None = None) -> bool:
    """A detection a rule's exclusion leaves out: every one of its sources matches, or every one of its targets does
    (an internet scan, a connection out, a scanner the operator expects). Every, not any: one stray source of an
    account's fan-out must not silence the rest (security review 2026-10-31). Ends unknown: never left out."""
    if exclude is None or exclude.is_empty() or not ends:
        return False
    hit = [(e.role, endpoint_matches(exclude, href=e.href, ip=e.ip, labels=e.labels, ip_lists=ip_lists,
                                     label_groups=label_groups)) for e in ends]
    return any(bool(side) and all(side) for side in ([h for role, h in hit if role == r] for r in ("s", "t")))


LateralMiss = Literal["other_detector", "below_severity", "not_critical", "excluded"]


def lateral_rule_reason(rule: LateralRule, d: DetectionFact, *, ip_lists: IpLists | None = None,
                        label_groups: LabelGroups | None = None) -> LateralMiss | None:
    """Why the rule does not take this detection (None: it does — new or risen, it alerts). The rule test on the
    alert rules page reads the same answer."""
    if d.detector not in rule.detectors:
        return "other_detector"
    if SEVERITY_ORDER.index(d.severity) < SEVERITY_ORDER.index(rule.min_severity):
        return "below_severity"
    if rule.critical_assets_only and not d.critical_asset:
        return "not_critical"
    if excluded(rule.exclude, d.ends, ip_lists, label_groups):
        return "excluded"
    return None


def evaluate_lateral_rule(rule: LateralRule, changed: Sequence[DetectionFact], *,
                          ip_lists: IpLists | None = None, label_groups: LabelGroups | None = None) -> list[Trigger]:
    """A detection alerts when it is new and again when its severity rises — not on every repeat. ip_lists,
    label_groups: what the IP lists and label groups the rule's exclusion names stand for."""
    out = []
    for d in changed:
        if not (d.is_new or d.severity_rose) or lateral_rule_reason(rule, d, ip_lists=ip_lists,
                                                                         label_groups=label_groups) is not None:
            continue
        c = d.confidence
        devices, more = capped(devices_of_detection(d.fingerprint))
        out.append(Trigger(
            devices=devices, devices_more=more,
            rule_id=rule.id, rule_type=AlertRuleType.LATERAL, subject_key=d.fingerprint,
            severity=rule.severity or d.severity, first_seen=d.first_seen, last_seen=d.last_seen, late=d.late,
            message_key=LATERAL_MESSAGE_KEYS[d.detector],
            params={**dict(d.summary), "detector": d.detector.value, "risen": d.severity_rose and not d.is_new,
                    "host": d.subject_name, "account": d.subject_key, "minutes": d.summary.get("window_minutes")},
            facts={"detection_id": d.id, "critical_asset": d.critical_asset, "detection_severity": d.severity.value},
            evidence=d.segment,
            confidence=Confidence(window=(d.first_seen, d.last_seen), field=c.get("field"), covered=c.get("covered"),
                                  total=c.get("total"),
                                  incomplete_gaps=tuple(tuple(g) for g in c.get("incomplete_gaps", ())))))
    return out


# ── system checks ────────────────────────────────────────────────────────────

def _system(rule: SystemRule, subject: str, now: datetime, params: Mapping[str, Any],
            window: tuple[datetime, datetime] | None = None, facts: Mapping[str, Any] | None = None) -> Trigger:
    assert rule.severity is not None
    return Trigger(rule_id=rule.id, rule_type=AlertRuleType.SYSTEM, subject_key=subject, severity=rule.severity,
                   first_seen=window[0] if window else now, last_seen=window[1] if window else now, late=False,
                   message_key=SYSTEM_MESSAGE_KEYS[rule.check], params=params,
                   facts=dict(params if facts is None else facts), evidence=None,
                   confidence=Confidence(window=window), ongoing=rule.check in STATE_CHECKS)


def _gb(n: int) -> str:
    return f"{n / 1024 ** 3:.1f} GB"


def evaluate_system(rule: SystemRule, facts: SystemFacts, *, now: datetime) -> list[Trigger]:
    check = rule.check
    if check is SystemCheck.PCE_HEALTH:
        p = facts.probe
        if p is None or not p.failures or p.consecutive < PROBE_FAILURES_TO_REPORT:
            return []
        return [_system(rule, check.value, now, {"failures": list(p.failures), "checked_at": p.checked_at.isoformat(),
                                                 "consecutive": p.consecutive, "category": p.category,
                                                 "detail_key": p.detail_key, "http_status": p.http_status,
                                                 "notes": list(p.notes),
                                                 **({"since": p.since.isoformat()} if p.since else {})})]
    if check is SystemCheck.COLLECTION_FAILING:
        if facts.pce_told:
            # The PCE does not answer and whoever is to know was told: that nothing can be collected from it is the same
            # news (.106, 2026-12-25: a quarter of an hour's outage was five alerts in four messages). That alert stands
            # until the collections have had their next turn, or CATCH_UP; what still fails then is said here.
            return []
        return [_system(rule, f"{check.value}:{s.source}", now,
                        {"source": s.source, "failures": s.consecutive_failures, "error": s.last_error,
                         "since": s.since.isoformat() if s.since else None})
                for s in facts.sources if s.consecutive_failures >= FAILURES_TO_REPORT]
    if check is SystemCheck.DATA_LOSS:
        return [_system(rule, f"{check.value}:{g.source}:{g.kind}", now,
                        {"source": g.source, "kind": g.kind, "start": g.start.isoformat(), "end": g.end.isoformat()},
                        window=(g.start, g.end)) for g in facts.new_gaps]
    if check is SystemCheck.JOB_FAILING:
        return [_system(rule, f"{check.value}:{j.job_id}", now,
                        {"job": j.job_id, "failures": j.consecutive_failures, "error": j.last_error})
                for j in facts.jobs if j.consecutive_failures >= FAILURES_TO_REPORT] + [
                    _system(rule, f"{check.value}:{j.job_id}:stuck", now, {"job": j.job_id, "stuck_minutes": j.running_minutes})
                    for j in facts.jobs if j.running_minutes >= (LONG_STUCK_MINUTES if j.job_id in LONG_JOBS else STUCK_MINUTES)]
    if check is SystemCheck.DISK_LOW:
        if facts.disk_free_bytes is None or facts.disk_warn_bytes is None or facts.disk_free_bytes >= facts.disk_warn_bytes:
            return []
        return [_system(rule, check.value, now, {"free": _gb(facts.disk_free_bytes), "warn": _gb(facts.disk_warn_bytes)},
                        facts={"free_bytes": facts.disk_free_bytes, "warn_bytes": facts.disk_warn_bytes})]
    if check is SystemCheck.SIEM_BACKLOG:
        return [_system(rule, f"{check.value}:{f.destination_id}", now,
                        {"destination": f.destination, "pending": f.pending, "warn": f.warn,
                         "dlq_full": f.dlq_full, "error": f.error or "", "down_minutes": f.down_minutes})
                for f in facts.siem if _siem_behind(f)]
    if check is SystemCheck.CHANNEL_FAILING:
        return [_system(rule, f"{check.value}:{c.channel}", now,
                        {"channel": c.channel, "failures": c.consecutive_failures, "error": c.error or "",
                         "since": c.since.isoformat() if c.since else None})
                for c in facts.channels if c.consecutive_failures >= FAILURES_TO_REPORT]
    if check is SystemCheck.CERTIFICATE_EXPIRING:
        out = []
        for c in facts.certificates:
            days = (c.not_after - now).days  # -1 once it is past
            stage = next((s for s in CERTIFICATE_STAGES if days <= s), None)
            if stage is not None:
                out.append(_system(rule, f"{check.value}:{c.key}:{'expired' if days < 0 else stage}", now,
                                   {"place": c.place, "name": c.name, "days": days, "renewed": c.renewed,
                                    "not_after": c.not_after.isoformat()}))
        return out
    if check is SystemCheck.REPORT_FAILING:
        return [_system(rule, f"{check.value}:{r.schedule_id}", now,
                        {"schedule": r.schedule, "schedule_id": r.schedule_id, "report_id": r.report_id,
                         "report_type": r.report_type, "problem": r.problem, "error_key": r.error_key,
                         "detail": r.detail})
                for r in facts.reports]
    return []


# ── how a state a system alert reported stands now ───────────────────────────

SystemState = Literal["on", "over", "gone", "unknown"]  # gone: nothing is there any more to be on or over


def system_state(subject_key: str, facts: SystemFacts, *, now: datetime) -> SystemState:
    """What became of what a system alert reported; subject_key: as evaluate_system writes it."""
    name, _, about = subject_key.partition(":")
    check = SystemCheck(name)

    def stands(on: bool) -> SystemState:
        return "on" if on else "over"

    if check is SystemCheck.PCE_HEALTH:
        p = facts.probe
        if p is None:
            return "unknown"
        if p.failures:
            return "on"
        behind = any(s.consecutive_failures or not _read_since(s, p.since) for s in facts.sources if s.source in PCE_SOURCES)
        return "unknown" if p.since is not None and now - p.since < (CATCH_UP if behind else PASSING_AGAIN) else "over"
    if check is SystemCheck.COLLECTION_FAILING:
        source = next((s for s in facts.sources if s.source == about), None)
        return "gone" if source is None else stands(source.consecutive_failures > 0)
    if check is SystemCheck.JOB_FAILING:
        job_id, _, stuck = about.partition(":")
        job = next((j for j in facts.jobs if j.job_id == job_id), None)
        return "gone" if job is None else stands(job.running_minutes > 0 if stuck else job.consecutive_failures > 0)
    if check is SystemCheck.DISK_LOW:
        if facts.disk_free_bytes is None or facts.disk_warn_bytes is None:
            return "unknown"
        return stands(facts.disk_free_bytes < facts.disk_warn_bytes * DISK_ROOM)
    if check is SystemCheck.SIEM_BACKLOG:
        dest = next((f for f in facts.siem if f.destination_id == about), None)
        return "gone" if dest is None else stands(_siem_behind(dest) or dest.failing)
    if check is SystemCheck.CHANNEL_FAILING:
        return "gone" if about not in facts.channels_on else stands(any(c.channel == about for c in facts.channels))
    return "gone"


def _siem_behind(f: SiemFact) -> bool:
    return f.dlq_full or f.pending > f.warn or f.down_minutes >= SIEM_DOWN_MINUTES


@dataclass(frozen=True)
class Recovery:
    """What a system alert reported is over."""
    began: datetime
    ended: datetime
    whole: bool | None = None  # whether the data of that time is all here; None: not known, or not about collecting


def _read_since(source: SourceFact, at: datetime | None) -> bool:
    """Whether the source has been read from the PCE since then."""
    return at is None or (source.since is not None and source.since >= at)


def recovery(subject_key: str, facts: SystemFacts, *, began: datetime, now: datetime) -> Recovery:
    name, _, about = subject_key.partition(":")
    sources = {SystemCheck.PCE_HEALTH.value: PCE_SOURCES, SystemCheck.COLLECTION_FAILING.value: (about,)}.get(name, ())
    collected = {s.source for s in facts.sources} & set(sources) & set(PCE_SOURCES)
    ended = now
    read_from = began
    if name == SystemCheck.PCE_HEALTH.value and facts.probe is not None and facts.probe.since is not None:
        ended = read_from = facts.probe.since  # when it passed again, not when its data had been fetched
    if any(g.source in collected and g.end > began and g.start < now for g in facts.missing):
        return Recovery(began, ended, whole=False)
    # Without a gap on record the data is all here only once it was read again: a collection that has not had its turn
    # since recorded none either.
    if not collected or not all(_read_since(s, read_from) for s in facts.sources if s.source in collected):
        return Recovery(began, ended)
    return Recovery(began, ended, whole=True)
