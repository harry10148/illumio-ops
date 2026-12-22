"""The audit report (spec §6.5 報表, §6.5.5 營運): what happened on the PCE in the period — the event types that
matter by risk, who did what and who failed to sign in, policy provisions, agent security events and brute force —
from the events the product collected. Actors are users and service accounts only: the system and VENs are never
correlated as one person (5.x counted every system event under one "System" actor)."""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator, Mapping
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlencode

from pydantic import ValidationError

from illumio_ops.domain.audit import (
    AGENT_SECURITY,
    AUTH_FAILED,
    AUTHZ_DENIED,
    FAILED_THEN_CHANGE_MINUTES,
    HIGH_RISK_CHANGES,
    PROVISION,
    SIGN_IN_FAILURES,
    is_draft_change,
    risk_of,
)
from illumio_ops.domain.event_catalog import EVENT_DESC_KEYS
from illumio_ops.domain.findings_rules import SEVERITY_RANK
from illumio_ops.domain.report import (
    BarBlock,
    Column,
    Finding,
    Kpi,
    ReportDocument,
    Section,
    TableBlock,
    TextBlock,
)
from illumio_ops.domain.segment import EventFilter, EventSegment
from illumio_ops.domain.values import Language, SegmentView, Severity
from illumio_ops.services.eventsource import (
    USER_KINDS,
    AuditCounts,
    EventRow,
    audit_counts,
    event_detail,
    failed_then_change,
)
from illumio_ops.services.reports.common import event_status_name, severity_name, tr
from illumio_ops.services.reports.generate import gap_caveats, previous_period
from illumio_ops.services.reports.registry import BuildInput
from illumio_ops.services.workbench import EventRequest

TOP = 20
ATTENTION_FINDINGS = 5
USERS_NAMED = 5
FAILED_ROWS = 30
BRUTE_WINDOW = timedelta(minutes=30)
BRUTE_MIN = 5
WORKBENCH_LIMIT = 1_000  # the most rows a workbench request takes
DETAIL_ROWS = 1_000  # newest rows per detail table (an event segment's limit); more are disclosed
_KPI_KEYS = {"total": "rpt_aud_kpi_total", "high_risk": "rpt_aud_kpi_high_risk", "auth_failed": "rpt_aud_kpi_auth_failed",
             "authz_denied": "rpt_aud_kpi_authz_denied", "policy_provisions": "rpt_aud_kpi_provisions",
             "draft_changes": "rpt_aud_kpi_draft_changes", "agent_security": "rpt_aud_kpi_agent_security",
             "actors": "rpt_aud_kpi_actors", "source_ips": "rpt_aud_kpi_source_ips"}
_MATCHED_KEYS = {"user": "rpt_aud_matched_user", "address": "rpt_aud_matched_address"}
_ACTION_KEYS = {Severity.CRITICAL: "rpt_aud_action_critical", Severity.HIGH: "rpt_aud_action_high",
                Severity.MEDIUM: "rpt_aud_action_medium", Severity.LOW: "rpt_aud_action_low"}
# The thing to do each of those sentences belongs to (code, its one sentence): confirming each event, checking the
# changes against the change records and watching the count are three different things to do.
_ACTION_OF = {Severity.CRITICAL: ("review_events", "rpt_act_review_events"),
              Severity.HIGH: ("review_events", "rpt_act_review_events"),
              Severity.MEDIUM: ("change_records", "rpt_act_change_records"),
              Severity.LOW: ("watch_events", "rpt_act_watch_events")}


# The events of someone signing in and out: thousands a week with an integration on the PCE, said in one line so that
# the types table starts with what was done (.106: 4,860 of 5,266).
ROUTINE = ("user.create_session", "user.pce_session_terminated", "user.login_session_terminated")
_DESC_ZH = re.compile(r"^當?(?P<what>.+?)時(?:被)?觸發。?$")
_DESC_EN = re.compile(r"^(?:This event is triggered|Triggers) when (?P<what>.+?)\.?$")


def event_name(lang: Language, event_type: str) -> str:
    """What an event type is, in words, with the PCE's own name beside it to look it up by: from the catalog the alert
    rules page shows (domain/event_catalog.py). The PCE's name alone for a type it does not describe."""
    key = EVENT_DESC_KEYS.get(event_type)
    if key is None:
        return event_type
    said = tr(lang, key)
    m = (_DESC_ZH if lang is Language.ZH_TW else _DESC_EN).match(said)
    # a name, not the catalog's whole explanation
    what = re.split("[，：]", m["what"].strip() if m else said.rstrip("。."))[0]
    return tr(lang, "rpt_aud_event_name", what=what[:1].upper() + what[1:], type=event_type)


def _values(c: AuditCounts) -> dict[str, int]:
    by = c.by_type
    return {"total": c.total,
            "high_risk": sum(n for k, n in by.items() if risk_of(k) in (Severity.CRITICAL, Severity.HIGH)),
            "auth_failed": by.get(AUTH_FAILED, 0), "authz_denied": by.get(AUTHZ_DENIED, 0),
            "policy_provisions": by.get(PROVISION, 0), "draft_changes": sum(n for k, n in by.items() if is_draft_change(k)),
            "agent_security": sum(by.get(k, 0) for k in AGENT_SECURITY), "actors": c.actors, "source_ips": c.source_ips}


def _walk(value: Any) -> Iterator[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        yield value
        for v in value.values():
            yield from _walk(v)
    elif isinstance(value, list):
        for v in value:
            yield from _walk(v)


def _value(v: Any) -> Any:
    """A changed field comes as {"before": ..., "after": ...}: the value it has now."""
    return v.get("after") if isinstance(v, Mapping) and "after" in v else v


def _first(raw: Mapping[str, Any], key: str) -> Any:
    """The first non-empty value of `key` anywhere in the event (the PCE nests sec_policy under resource_changes,
    and its changes as before/after pairs)."""
    return next((v for m in _walk(raw) if key in m and (v := _value(m[key])) not in (None, "")), None)


def _actor(r: EventRow) -> str | None:
    return r.created_by_name if r.created_by_kind in USER_KINDS and (r.created_by_name or "").strip() else None


def _attempted_user(r: EventRow) -> str | None:
    """Who a failed sign-in was for: the event's own user, else the user name supplied at sign-in
    (notifications[].info.associated_user). The PCE records neither for a failed API request."""
    if (name := _actor(r)):
        return name
    for m in _walk(r.raw.get("notifications")):
        supplied = m.get("supplied_username")
        if isinstance(supplied, str) and supplied.strip():
            return supplied
    return None


def _api_call(raw: Mapping[str, Any]) -> str | None:
    endpoint = _first(raw, "api_endpoint")
    return " ".join(str(v) for v in (_first(raw, "api_method"), endpoint) if v) if endpoint else None


def brute_force(by_ip: Mapping[str, list[datetime]]) -> list[tuple[str, int, int, datetime, datetime]]:
    """(source address, most failures in any 30 minutes, failures, first, last) for addresses with at least
    BRUTE_MIN in one such window, worst first."""
    out = []
    for ip, times in by_ip.items():
        best, j = 0, 0
        for i, at in enumerate(times):
            while times[j] < at - BRUTE_WINDOW:
                j += 1
            best = max(best, i - j + 1)
        if best >= BRUTE_MIN:
            out.append((ip, best, len(times), times[0], times[-1]))
    return sorted(out, key=lambda x: (-x[1], x[0]))


def build_audit(inp: BuildInput) -> ReportDocument:
    lang = inp.lang

    def t(msg: str, /, **params: object) -> str:
        return tr(lang, msg, **params)

    counts = audit_counts(inp.ctx, start=inp.start, end=inp.end, top=TOP, now=inp.now)
    prev_start, _ = previous_period(inp.start, inp.end, inp.tz)
    prev = audit_counts(inp.ctx, start=prev_start, end=inp.start, top=0, now=inp.now)
    last = inp.end - timedelta(microseconds=1)  # event segments include their end: the period's is excluded
    before = _values(prev) if not prev.coverage.gaps else None
    none = t("rpt_aud_no_events")
    now_v = _values(counts)
    kpis = tuple(Kpi(key=k, label=t(label), value=now_v[k] if counts.total else None,
                     previous=before[k] if before is not None else None,
                     better="neutral" if k in ("total", "actors") else "lower",
                     note=None if counts.total else none) for k, label in _KPI_KEYS.items())

    def detail(types: tuple[str, ...], limit: int) -> tuple[list[EventRow], bool]:
        q = event_detail(inp.ctx, EventSegment(filter=EventFilter(start=inp.start, end=last, event_types=types),
                                               view=SegmentView.DETAIL, limit=limit), now=inp.now)
        return q.rows, q.limit_hit

    def link(types: tuple[str, ...], limit: int) -> str | None:
        """detail()'s segment for these event types, opened in the workbench; None without a GUI address or
        when the workbench cannot take the period."""
        base = inp.ctx.settings.current().reports.gui_external_url
        if not base:
            return None
        try:
            req = EventRequest(mode="events", start=inp.start, end=last, view=SegmentView.DETAIL,
                               limit=min(limit, WORKBENCH_LIMIT), event_types=types)
        except (ValidationError, ValueError):
            return None
        return f"{base.rstrip('/')}/investigate?{urlencode({'q': req.model_dump_json(exclude_none=True)})}"

    # ── attention ───────────────────────────────────────────────────────────
    actors = {k: [f"{name} ({n})" for name, n in v] for k, v in counts.type_users.items()}
    no_user = t("rpt_aud_no_user")  # every event of the type came from the system or a VEN
    risky = sorted(((k, risk_of(k), n) for k, n in counts.by_type.items() if risk_of(k) is not None),
                   key=lambda x: (SEVERITY_RANK[x[1]], -x[2], x[0]))  # type: ignore[index]
    attention = TableBlock(
        title=t("rpt_aud_tbl_attention"),
        columns=(Column(key="type", label=t("rpt_aud_col_type")), Column(key="risk", label=t("rpt_aud_col_risk")),
                 Column(key="n", label=t("rpt_aud_col_events"), kind="number"),
                 Column(key="actors", label=t("rpt_aud_col_top_actors"))),
        rows=tuple((event_name(lang, k), severity_name(lang, s.value), n, ", ".join(actors.get(k, ())) or no_user)
                   for k, s, n in risky if s is not None),
        total_rows=len(risky), empty_text=t("rpt_aud_none_attention") if counts.total else none)
    findings = tuple(Finding(severity=s, title=t("rpt_aud_finding_title", type=event_name(lang, k), n=f"{n:,}"),
                             what=t("rpt_aud_finding_what", actors=", ".join(actors.get(k, ())) or no_user),
                             why=t("rpt_aud_finding_why"), action=t(_ACTION_KEYS[s]), action_code=_ACTION_OF[s][0],
                             action_short=t(_ACTION_OF[s][1]))
                     for k, s, n in risky[:ATTENTION_FINDINGS] if s is not None)

    # ── event types and trend ───────────────────────────────────────────────
    routine = {k: counts.by_type[k] for k in ROUTINE if counts.by_type.get(k)}
    types = sorted(((k, n) for k, n in counts.by_type.items() if k not in routine), key=lambda kv: (-kv[1], kv[0]))
    routine_said = (TextBlock(paragraphs=(t(
        "rpt_aud_routine", n=f"{sum(routine.values()):,}", total=f"{counts.total:,}",
        types=t("rpt_list_sep").join(f"{k} {n:,}" for k, n in routine.items())),)),) if routine else ()
    type_table = TableBlock(
        title=t("rpt_aud_tbl_types"),
        columns=(Column(key="type", label=t("rpt_aud_col_type")),
                 Column(key="n", label=t("rpt_aud_col_events"), kind="number"),
                 Column(key="risk", label=t("rpt_aud_col_risk"))),
        rows=tuple((event_name(lang, k), n, severity_name(lang, s.value) if (s := risk_of(k)) else "—")
                   for k, n in types[:TOP]),
        total_rows=len(types), empty_text=t("rpt_aud_none_types") if routine else none,
        limit_note=t("rpt_limit_top_n", n=TOP) if len(types) > TOP else None)
    per_day: Counter[str] = Counter()
    for minute, n in counts.by_minute.items():
        per_day[datetime.fromisoformat(minute + ":00+00:00").astimezone(inp.tz).strftime("%Y-%m-%d")] += n
    first_day, last_day = inp.start.astimezone(inp.tz).date(), last.astimezone(inp.tz).date()
    days = [(first_day + timedelta(days=i)).isoformat() for i in range((last_day - first_day).days + 1)]
    trend = BarBlock(title=t("rpt_aud_bar_daily"), empty_text=none,
                     points=tuple((d, per_day.get(d, 0) if counts.total else None) for d in days))

    # ── users ───────────────────────────────────────────────────────────────
    users = TableBlock(
        title=t("rpt_aud_tbl_users"),
        columns=(Column(key="user", label=t("rpt_col_user")), Column(key="n", label=t("rpt_aud_col_events"), kind="number"),
                 Column(key="failures", label=t("rpt_aud_col_failures"), kind="number"),
                 Column(key="ips", label=t("rpt_aud_col_source_ips"), kind="number")),
        rows=tuple((u.name, u.events, u.failures, u.source_ips) for u in counts.users), total_rows=counts.users_total,
        empty_text=t("rpt_aud_none_users") if counts.total else none,
        limit_note=t("rpt_limit_top_n", n=TOP) if counts.users_total > TOP else None)
    failed, failed_more = detail((AUTH_FAILED,), FAILED_ROWS)
    failed_table = TableBlock(
        title=t("rpt_aud_tbl_failed"),
        columns=(Column(key="at", label=t("rpt_aud_col_time"), kind="time"), Column(key="user", label=t("rpt_col_user")),
                 Column(key="ip", label=t("rpt_aud_col_source_ip")), Column(key="api", label=t("rpt_aud_col_api"))),
        rows=tuple((r.timestamp.isoformat(), _attempted_user(r) or t("rpt_aud_user_not_recorded"),
                    str(_first(r.raw, "src_ip") or "—"), _api_call(r.raw) or "—") for r in failed),
        total_rows=now_v["auth_failed"], empty_text=t("rpt_aud_none_failed") if counts.total else none,
        limit_note=t("rpt_aud_newest_n", n=FAILED_ROWS) if failed_more else None)

    # ── policy provisions ───────────────────────────────────────────────────
    provisions, prov_more = detail((PROVISION,), DETAIL_ROWS)
    policy = TableBlock(
        title=t("rpt_aud_tbl_provisions"),
        columns=(Column(key="at", label=t("rpt_aud_col_time"), kind="time"), Column(key="user", label=t("rpt_col_user")),
                 Column(key="affected", label=t("rpt_aud_col_affected"), kind="number"),
                 Column(key="message", label=t("rpt_aud_col_message"))),
        rows=tuple((r.timestamp.isoformat(), _actor(r) or t("rpt_aud_system"), _first(r.raw, "workloads_affected"),
                    str(_first(r.raw, "commit_message") or "—")) for r in provisions),
        total_rows=now_v["policy_provisions"], empty_text=t("rpt_aud_none_provisions") if counts.total else none,
        limit_note=t("rpt_aud_newest_n", n=DETAIL_ROWS) if prov_more else None)

    # ── agent security ──────────────────────────────────────────────────────
    agent_rows, agent_more = detail(AGENT_SECURITY, DETAIL_ROWS)
    agent = TableBlock(
        title=t("rpt_aud_tbl_agent"),
        columns=(Column(key="at", label=t("rpt_aud_col_time"), kind="time"), Column(key="type", label=t("rpt_aud_col_type")),
                 Column(key="host", label=t("rpt_col_host")), Column(key="status", label=t("rpt_aud_col_status"))),
        rows=tuple((r.timestamp.isoformat(), r.event_type, r.created_by_name or "—", event_status_name(lang, r.status)) for r in agent_rows),
        total_rows=now_v["agent_security"], empty_text=t("rpt_aud_none_agent") if counts.total else none,
        xlsx_only=bool(agent_rows),
        limit_note=t("rpt_aud_newest_n", n=DETAIL_ROWS) if agent_more else None)

    # one row per event type and host: the same host's records of one day are one thing to ask about
    per_host: dict[tuple[str, str], list[EventRow]] = {}
    for r in agent_rows:
        per_host.setdefault((r.event_type, r.created_by_name or "—"), []).append(r)
    agent_hosts = TableBlock(
        title=t("rpt_aud_tbl_agent_hosts"),
        columns=(Column(key="host", label=t("rpt_col_host")), Column(key="type", label=t("rpt_aud_col_type")),
                 Column(key="n", label=t("rpt_aud_col_events"), kind="number"),
                 Column(key="last", label=t("rpt_aud_col_last"), kind="time")),
        rows=tuple((host, event_name(lang, k), len(rows), max(r.timestamp for r in rows).isoformat())
                   for (k, host), rows in sorted(per_host.items(), key=lambda kv: (-len(kv[1]), kv[0]))),
        total_rows=len(per_host), empty_text=t("rpt_aud_none_agent") if counts.total else none,
        limit_note=t("rpt_aud_newest_n", n=DETAIL_ROWS) if agent_more else None)

    # ── brute force ─────────────────────────────────────────────────────────
    found = brute_force(counts.failed_by_ip)
    brute = TableBlock(
        title=t("rpt_aud_tbl_brute"),
        columns=(Column(key="ip", label=t("rpt_aud_col_source_ip")),
                 Column(key="peak", label=t("rpt_aud_col_peak"), kind="number"),
                 Column(key="n", label=t("rpt_aud_col_failures"), kind="number"),
                 Column(key="first", label=t("rpt_aud_col_first"), kind="time"),
                 Column(key="last", label=t("rpt_aud_col_last"), kind="time")),
        rows=tuple((ip, peak, n, a.isoformat(), b.isoformat()) for ip, peak, n, a, b in found),
        total_rows=len(found), empty_text=t("rpt_aud_none_brute") if counts.total else none)

    # ── failed sign-ins followed by a high-risk change ────────────────────────
    chained, chained_total, who = failed_then_change(
        inp.ctx, start=inp.start, end=inp.end, window_minutes=FAILED_THEN_CHANGE_MINUTES,
        failure_types=SIGN_IN_FAILURES, change_types=HIGH_RISK_CHANGES, limit=DETAIL_ROWS, now=inp.now)
    chain = TableBlock(
        title=t("rpt_aud_tbl_failed_change"),
        columns=(Column(key="at", label=t("rpt_aud_col_time"), kind="time"), Column(key="user", label=t("rpt_col_user")),
                 Column(key="change", label=t("rpt_aud_col_change")),
                 Column(key="address", label=t("rpt_aud_col_source_ip")),
                 Column(key="matched", label=t("rpt_aud_col_matched_on")),
                 Column(key="failures", label=t("rpt_aud_col_failures_before"), kind="number"),
                 Column(key="last", label=t("rpt_aud_col_last_failure"), kind="time"),
                 Column(key="gap", label=t("rpt_aud_col_gap"), kind="number")),
        rows=tuple((c.at.isoformat(), c.user, c.change, c.address or "—", t(_MATCHED_KEYS[c.matched]), c.failures,
                    c.last_failure.isoformat(), c.gap_minutes) for c in chained),
        total_rows=chained_total, empty_text=t("rpt_aud_none_failed_change", minutes=FAILED_THEN_CHANGE_MINUTES) if counts.total else none,
        limit_note=t("rpt_aud_newest_n", n=DETAIL_ROWS) if chained_total > len(chained) else None)
    if chained:  # `who` is every such change's user, past the table's DETAIL_ROWS too
        named = ", ".join(who[:USERS_NAMED])
        if len(who) > USERS_NAMED:
            named = t("rpt_aud_users_more", users=named, n=len(who) - USERS_NAMED)
        findings = (Finding(severity=Severity.HIGH, title=t("rpt_aud_failed_change_title", n=f"{chained_total:,}"),
                            what=t("rpt_aud_failed_change_what", users=named,
                                   minutes=FAILED_THEN_CHANGE_MINUTES),
                            why=t("rpt_aud_failed_change_why"), action=t("rpt_aud_failed_change_action"),
                            action_code="failed_then_change",
                            action_short=t("rpt_act_failed_then_change", minutes=FAILED_THEN_CHANGE_MINUTES)),
                    *findings)[:ATTENTION_FINDINGS]

    quality = [t("rpt_aud_quality_gaps", n=len(counts.coverage.gaps)) if counts.coverage.gaps
               else t("rpt_aud_quality_whole"), t("rpt_aud_quality_actors")]
    return ReportDocument(
        report_type=inp.params.report_type, lang=lang, title=t("rpt_title_audit"), period_start=inp.start,
        period_end=inp.end, generated_at=inp.now, pce_label=inp.pce_label, kpis=kpis, findings=findings,
        caveats=gap_caveats(counts.coverage.gaps, lang),
        data_quality=(*quality, *(() if inp.ctx.settings.current().reports.gui_external_url
                                  else (t("rpt_cust_no_links"),))),
        sections=(Section(id="attention", title=t("rpt_aud_sec_attention"), intro=t("rpt_aud_attention_intro"),
                          blocks=(attention,)),
                  Section(id="types", title=t("rpt_aud_sec_types"), blocks=(*routine_said, type_table, trend)),
                  Section(id="users", title=t("rpt_aud_sec_users"), intro=t("rpt_aud_users_intro"),
                          blocks=(users, failed_table)),
                  Section(id="failed_then_change", title=t("rpt_aud_sec_failed_change"),
                          intro=t("rpt_aud_failed_change_intro", minutes=FAILED_THEN_CHANGE_MINUTES,
                                  failures=", ".join(SIGN_IN_FAILURES), changes=", ".join(HIGH_RISK_CHANGES)),
                          blocks=(chain,)),
                  Section(id="policy", title=t("rpt_aud_sec_policy"), blocks=(policy,),
                          workbench_link=link((PROVISION,), DETAIL_ROWS)),
                  Section(id="agent", title=t("rpt_aud_sec_agent"),
                          blocks=(agent_hosts, agent, TextBlock(paragraphs=(t("rpt_aud_agent_see"),))),
                          workbench_link=link(AGENT_SECURITY, DETAIL_ROWS)),
                  Section(id="brute_force", title=t("rpt_aud_sec_brute"), intro=t("rpt_aud_brute_intro"),
                          blocks=(brute,), workbench_link=link((AUTH_FAILED,), DETAIL_ROWS))))
