"""The weekly overview (UI redesign spec §9.2): two pages for a manager or a shift handover — the key
numbers, the things to do first from the 19 findings rules and the VENs' state, the high detections that go on, the
apps whose traffic changed the most, and four bars of how the week is made up (6.22.0; it had nine pages, half of them
tables of the numbers the bars draw). The tables behind the numbers are in the XLSX only.

Every number is one a topic report gives for the same data, counted by the same function: alerts by the alert
store's reads, VENs by ven_status.read_fleet, traffic by flowsource.flow_totals, new connections by
new_connections.count_new, provisions by eventsource.audit_counts.

Traffic. Alerts, the inventory and events are read from the install in every mode. Traffic is read from the install's
store when that keeps the period, else pulled from the PCE here, once: the period first, then the previous period and
the new connections' baseline, as far as the pull's row limit reaches. When the PCE cannot give it — the pull fails, stops at its row limit before the period,
or returns no flow at all (a period older than what the PCE keeps looks like that) — the places
traffic would be say why in one sentence, its numbers are None with that reason, the rules are reported as not run
for that reason, and the rest stands: the report is made. A PCE switched meanwhile fails the report as it fails
any other (BindingMismatch, StaleGeneration and the generator's own check are not caught here).

A number of the previous period is given only where that period's records are known to be whole — never a 0 for
"no record":
- alerts: both periods are checked against where this install's alert records start (alerts_known_from);
- traffic and new connections: the previous period was collected whole; on a pull, it was read whole and the PCE also
  returned a flow from before it (a pulled store counts its whole range as collected whatever the PCE still keeps);
- enforcement modes: the daily snapshot of the previous period's last day (workloads.mode_counts_on);
- VENs online or out of contact: the inventory keeps no history, so this period only."""
from __future__ import annotations

import dataclasses
import sqlite3
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from illumio_ops.domain.audit import PROVISION
from illumio_ops.domain.filter import FilterSpec
from illumio_ops.domain.findings_rules import RuleOutcome
from illumio_ops.domain.report import (
    Block,
    Column,
    Finding,
    Kpi,
    ReportDocument,
    Section,
    Share,
    ShareBlock,
    TableBlock,
    TextBlock,
)
from illumio_ops.domain.values import (
    SEVERITY_ORDER,
    IngestSource,
    Language,
    ReportType,
    Severity,
)
from illumio_ops.services.analysis.context import load_lateral_context
from illumio_ops.services.collect.guard import normalize_target, require_same_pce
from illumio_ops.services.collect.mode import collects
from illumio_ops.services.context import AppContext
from illumio_ops.services.eventsource import audit_counts
from illumio_ops.services.flowsource import (
    LONG_RECORD_DAYS,
    FlowTotals,
    connections_by_app,
    flow_totals,
    longest_record_days,
)
from illumio_ops.services.hosts import display_names
from illumio_ops.services.ondemand import (
    ONDEMAND_MAX_ROWS,
    OnDemandFailed,
    OnDemandResult,
    pull_period,
)
from illumio_ops.services.reports import findings, flowsections, reads
from illumio_ops.services.reports.common import (
    BUCKET_PART,
    DECISION_KEYS,
    SEVERITY_PART,
    detector_name,
    host_key,
    host_keys,
    mode_word,
    modes_share,
    pb_deny_sentence,
    severity_name,
    tr,
    utc_days_note,
)
from illumio_ops.services.reports.common import decisions_share as decisions_share_block
from illumio_ops.services.reports.generate import (
    CoverageText,
    caveats_in_order,
    coverage_text,
    keeps_traffic,
    ondemand_lines,
    part_missing,
    previous_period,
    rollup_caveat,
    traffic_covered,
)
from illumio_ops.services.reports.new_connections import NewCounts, count_new
from illumio_ops.services.reports.registry import BuildInput, specs
from illumio_ops.services.reports.render_html import fmt_time
from illumio_ops.services.reports.ven_status import (
    _BUCKET_KEYS,
    _KPI_KEYS,
    MODES,
    OUT_OF_CONTACT,
    read_fleet,
    ven_findings,
)
from illumio_ops.settings.schema import PceSettings
from illumio_ops.store import alerts as alert_store
from illumio_ops.store import detection_annotations
from illumio_ops.store.detection_annotations import marked
from illumio_ops.store.flowdb import analysis, binding, workloads
from illumio_ops.store.flowdb.db import db_day

TOP_HOSTS = 5  # the hosts with the most alerts that are listed
TOP_ROWS = 5  # detections and apps the page lists; the XLSX lists every one
PROVISION_USERS = 3  # eventsource.audit_counts keeps an event type's first three users
DETAIL_MAX = 300  # characters of the PCE's own error the data notes keep; a longer one ends with an ellipsis
NEW_KINDS = ("new", "admin")
BUCKETS = ("online", "lost_24h", "lost_48h", "long_offline", "unknown")
_BUCKET_LABELS = {**{b: _KPI_KEYS[b] for b in BUCKETS if b in _KPI_KEYS}, "unknown": _KPI_KEYS["status_unknown"]}
_CATEGORY_KEYS = {"lateral": "alert_cat_lateral", "anomaly": "alert_cat_anomaly", "traffic": "alert_cat_traffic",
                  "event": "alert_cat_event", "system": "alert_cat_system"}
_NEW_LABELS = {"new": "rpt_new_kpi_new", "admin": "rpt_new_kpi_admin"}
_SEVERITIES = tuple(reversed(SEVERITY_ORDER))  # the most severe first


@dataclass(frozen=True)
class Traffic:
    """What the report read of the period's traffic."""
    totals: FlowTotals
    before: FlowTotals | None  # the previous period's; None: it cannot be compared with
    new: NewCounts
    apps: dict[str, int]  # destination app -> connections
    apps_before: dict[str, int] | None  # None with `before`
    outcomes: list[RuleOutcome]  # the rules' outcomes; empty when the period holds no flow (they did not run)
    coverage: CoverageText
    notes: tuple[str, ...] = ()  # the data notes of a pull
    # False: a pull whose first flow is later than the previous period's start — nothing says the PCE still keeps
    # that period, and no number of it is given
    reaches: bool = True
    # A pull whose records of the previous period span this many days (the PCE keeps traffic that old by the week):
    # a count of the period would be of whole weeks, and no number of it is given. 0: they are records of a day
    long_before: int = 0
    # A pull that reached its row limit after this many rows, before the previous period was read whole: no number of
    # it is given. 0: it was read
    before_unread: int = 0
    # The same as long_before of the period itself: its numbers count whole weeks, said on the first page (rollup_caveat). 0: a day
    long_days: int = 0


@dataclass(frozen=True)
class NoTraffic:
    """The PCE could not give the period's traffic: `reason` is why, as the report says it wherever a traffic
    number or chapter would be; `detail` is the PCE's own error, said once, in the data notes."""
    reason: str
    detail: str | None = None


@dataclass(frozen=True)
class AlertCounts:
    by_severity: dict[str, int]
    by_category: dict[str, int]
    notified: int  # a notification went out
    recorded: int  # the rule only records it

    @property
    def total(self) -> int:
        return sum(self.by_severity.values())

    @property
    def critical_high(self) -> int:
        return self.by_severity.get("critical", 0) + self.by_severity.get("high", 0)


def alerts_known_from(ctx: AppContext, pce: PceSettings, now: datetime) -> datetime | None:
    """From when on this install's alert records of this PCE are whole: a count over a period that starts before it
    counts less than happened. The later of two times —
    - since when alerts have been evaluated for this PCE: when the flow store was bound to it
      (store/flowdb/binding.py bound_at), or the oldest alert of this PCE still kept when that is earlier (the binding
      was renewed since: the same PCE at a new address);
    - what the retention still keeps: alerts.retention_days back from now (services/alerts/retention.py deletes the
      older ones; 0 keeps them forever).
    None when neither a binding nor an alert says since when: no period can be said to be whole."""
    with ctx.db() as conn:
        first = alert_store.first_fired_at(conn, pce_url=pce.url, org_id=pce.org_id)
    with ctx.flows().connect() as conn:
        bound = binding.current(conn)
    same = bound is not None and (normalize_target(bound.pce_url, bound.org_id)
                                  == normalize_target(pce.url, pce.org_id))
    since = min((x for x in (first, bound.bound_at if bound is not None and same else None) if x is not None),
                default=None)
    if since is None:
        return None
    days = ctx.settings.current().alerts.retention_days
    return max(since, now - timedelta(days=days)) if days else since


def read_alerts(ctx: AppContext, pce: PceSettings, start: datetime, end: datetime) -> AlertCounts:
    with ctx.db() as conn:
        by_severity = alert_store.period_counts(conn, pce_url=pce.url, org_id=pce.org_id, since=start, until=end)
        by_category = alert_store.counts_by_category(conn, pce_url=pce.url, org_id=pce.org_id, since=start, until=end)
        notified, recorded = alert_store.notified_counts(conn, pce_url=pce.url, org_id=pce.org_id, since=start, until=end)
    by_severity.pop("grouped", None)  # alerts marked as known, across the severities: not one more severity
    return AlertCounts(by_severity=by_severity, by_category=by_category, notified=notified, recorded=recorded)


def _read_traffic(inp: BuildInput, ctx: AppContext, prev_start: datetime, pulled: OnDemandResult | None) -> Traffic:
    """The period's traffic from `ctx`'s store: the install's, or the one pulled from the PCE (`pulled`)."""
    spec = FilterSpec(start=inp.start, end=inp.end)
    totals = flow_totals(ctx, spec)
    # A pulled store counts its whole range as collected: the previous period is known only when the PCE returned a
    # flow from before it started (it still keeps that far back).
    before_unread = pulled.rows if pulled is not None and pulled.read_from is not None and pulled.read_from > prev_start else 0
    reaches = pulled is None or (pulled.earliest is not None and pulled.earliest <= prev_start and not before_unread)
    # ... and only when the PCE keeps that period by the day: records of a week would count the week (flowsource)
    longest = longest_record_days(ctx, prev_start, inp.start) if pulled is not None and reaches else 0
    long_before = longest if longest > LONG_RECORD_DAYS else 0
    before = (flow_totals(ctx, spec.model_copy(update={"start": prev_start, "end": inp.start}))
              if reaches and not long_before and traffic_covered(ctx, prev_start, inp.start, now=inp.now, flows=True)
              else None)
    app_key = "app"  # the label key the traffic report groups by
    apps = connections_by_app(ctx, spec, app_key=app_key)
    apps_before = (connections_by_app(ctx, spec.model_copy(update={"start": prev_start, "end": inp.start}),
                                      app_key=app_key) if before is not None else None)
    lc = load_lateral_context(ctx, now=inp.now)
    with reads.reading(ctx) as conn:
        new = count_new(ctx, conn, lc, start=inp.start, end=inp.end, tz=inp.tz, now=inp.now, lang=inp.lang,
                        kinds=NEW_KINDS)
    if not reaches or long_before:
        new = dataclasses.replace(new, before=dict.fromkeys(NEW_KINDS), prev_known=False)
    outcomes = (findings.run_rules(ctx, spec, ctx.settings.current().reports.rule_thresholds, inp.lang, now=inp.now)
                if totals.flows else [])
    return Traffic(totals=totals, before=before, new=new, apps=apps, apps_before=apps_before, outcomes=outcomes,
                   long_days=longest_record_days(ctx, inp.start, inp.end) if pulled is not None else 0,
                   coverage=coverage_text(ctx, inp.start, inp.end, inp.lang, now=inp.now, tz=inp.tz, flows=True,
                                          reads_log=True),
                   notes=(*(ondemand_lines(pulled, inp.start, inp.end, inp.lang, inp.tz) if pulled is not None else ()),
                          *utc_days_note(inp.start, inp.end, inp.lang)),
                   reaches=reaches, long_before=long_before, before_unread=before_unread)


def read_traffic(inp: BuildInput, base: AppContext, prev_start: datetime) -> Traffic | NoTraffic:
    """The period's traffic: from the install's store when it keeps the period, else from one pull of the PCE that
    reaches back over the previous period and the baseline the new connections are told by (the lead, and the step
    run on the pulled store, of the new connections report). Only what the PCE could not give is a NoTraffic; a PCE
    switched meanwhile raises, as in every report."""
    if keeps_traffic(base, inp.start, inp.now):
        return _read_traffic(inp, base, prev_start, None)
    settings = base.settings.current()
    baseline = specs()[ReportType.NEW_CONNECTIONS]
    lead = baseline.ondemand_lead(settings) if baseline.ondemand_lead else timedelta(0)
    try:
        with pull_period(base, start=min(prev_start, inp.start - lead), end=inp.end, now=inp.now, about=inp.start) as res:
            # the period is read first: only when its first hours alone are over the limit
            if res.unread_from is not None and res.unread_from <= inp.start:
                return NoTraffic(tr(inp.lang, "rpt_wk_reason_capped", n=f"{ONDEMAND_MAX_ROWS:,}"))
            if res.earliest is None:
                # Not one flow in the whole pull, the baseline's month included: nothing says the PCE keeps traffic
                # that old, so the period is not said to hold none. (A pull that brought older flows and none of the
                # period is a period without traffic, and is read as one below.)
                return NoTraffic(tr(inp.lang, "rpt_wk_reason_none"))
            if baseline.ondemand_prepare is not None:
                baseline.ondemand_prepare(res.ctx, inp.now)
            got = _read_traffic(inp, res.ctx, prev_start, res)
    except OnDemandFailed as exc:
        said = str(exc)
        return NoTraffic(tr(inp.lang, "rpt_wk_reason_failed"),
                         detail=said if len(said) <= DETAIL_MAX else said[:DETAIL_MAX] + "…")
    return got


def _detections(base: AppContext, inp: BuildInput) -> tuple[Section, ...]:
    """The high and critical detections seen in the period, one row per kind and host, the ones that have gone on the
    longest first; those marked as known are counted, not listed. Nothing in lightweight mode, which runs no detector
    (the first page's findings and the lateral posture report say so)."""
    lang, settings = inp.lang, base.settings.current()

    def t(msg: str, /, **params: object) -> str:
        return tr(lang, msg, **params)
    if not collects(settings, IngestSource.TRAFFIC):
        return ()
    with reads.reading(base) as conn:
        rows = analysis.severe_detections_active(conn, inp.start, inp.end)
    with base.db() as conn:
        marks = detection_annotations.for_pce(conn, settings.pce.url, settings.pce.org_id)
    open_rows = [r for r in rows if not marked(r, marks)]
    groups: dict[tuple[str, str], list[sqlite3.Row]] = {}
    for r in open_rows:
        groups.setdefault((str(r["detector"]), str(r["subject_key"])), []).append(r)
    # the read is the most severe first; the page's five are the ones that have gone on the longest
    groups = dict(sorted(groups.items(), key=lambda kv: min(str(r["first_seen"]) for r in kv[1])))
    names = display_names(base, {k for _, k in groups}, lang=lang, period=(inp.start, inp.end))
    listed = tuple((severity_name(lang, str(g[0]["severity"])), detector_name(lang, kind), names.get(key, key),
                    min(str(r["first_seen"]) for r in g), max(str(r["last_seen"]) for r in g))
                   for (kind, key), g in groups.items())
    table = TableBlock(
        title=t("rpt_wk_tbl_detections"),
        columns=(Column(key="severity", label=t("rpt_col_severity")), Column(key="kind", label=t("rpt_col_detector")),
                 Column(key="host", label=t("rpt_wk_col_subject"), kind="host"),
                 Column(key="first", label=t("rpt_col_first_seen"), kind="time"),
                 Column(key="last", label=t("rpt_col_last_seen"), kind="time")),
        rows=listed, total_rows=len(listed), empty_text=t("rpt_wk_detections_none"), html_rows=TOP_ROWS,
        html_rows_always=True, html_note=t("rpt_wk_first_detections", n=TOP_ROWS, total=f"{len(listed):,}"),
        host_keys=host_keys(host=(host_key({}, key) for _, key in groups)), host_section="alerts")
    known = len(rows) - len(open_rows)
    words = (*((t("rpt_wk_detections_known", n=f"{known:,}"),) if known else ()),
             *((t("rpt_wk_see_report", report=t("rpt_title_lateral_posture")),) if listed else ()))
    return (Section(id="detections", title=t("rpt_wk_sec_detections"), intro=t("rpt_wk_detections_intro"),
                    blocks=(table, *((TextBlock(paragraphs=words),) if words else ()))),)


def _apps(traffic: Traffic, lang: Language, no_previous: str) -> tuple[Block, ...]:
    """The apps whose incoming connections changed the most since the previous period; without one, the apps with the
    most, and why there is nothing to compare with."""
    def t(msg: str, /, **params: object) -> str:
        return tr(lang, msg, **params)
    now, before = traffic.apps, traffic.apps_before
    app = Column(key="app", label=t("rpt_col_app"))
    current = Column(key="now", label=t("rpt_wk_col_connections_now"), kind="number")
    columns: tuple[Column, ...] = (app, current)
    rows: list[tuple[str | int | float | None, ...]]
    if before is None:
        rows = [(a, n) for a, n in sorted(now.items(), key=lambda x: (-x[1], x[0]))]
        title = t("rpt_wk_tbl_apps_most")
    else:
        change = {a: now.get(a, 0) - before.get(a, 0) for a in now.keys() | before.keys()}
        rows = [(a, now.get(a, 0), before.get(a, 0), n)
                for a, n in sorted(change.items(), key=lambda x: (-abs(x[1]), x[0])) if n]
        columns = (*columns, Column(key="before", label=t("rpt_wk_col_connections_before"), kind="number"),
                   Column(key="change", label=t("rpt_wk_col_change"), kind="number"))
        title = t("rpt_wk_tbl_apps")
    table = TableBlock(title=title, columns=columns, rows=tuple(rows), total_rows=len(rows),
                       empty_text=t("rpt_wk_apps_none"), html_rows=TOP_ROWS, html_rows_always=True,
                       html_note=t("rpt_wk_first_apps", n=TOP_ROWS, total=f"{len(rows):,}"))
    return (table, *((TextBlock(paragraphs=(no_previous,)),) if before is None else ()))


def build_weekly_overview(inp: BuildInput) -> ReportDocument:
    lang, now = inp.lang, inp.now
    # The install: its alerts, inventory and kept traffic. inp.ctx is the store events are read from — the install's
    # own, or the archive's when the period starts before the events kept (the generator then names the install).
    base = inp.install or inp.ctx
    pce = base.settings.current().pce
    prev_start, _ = previous_period(inp.start, inp.end, inp.tz)

    def t(msg: str, /, **params: object) -> str:
        return tr(lang, msg, **params)

    this, previous = Column(key="now", label=t("rpt_sec_col_this_period"), kind="number"), Column(
        key="before", label=t("rpt_wk_col_previous"), kind="number")

    # ── alerts ──────────────────────────────────────────────────────────────
    known_from = alerts_known_from(base, pce, now)
    alerts = read_alerts(base, pce, inp.start, inp.end)
    alerts_before = (read_alerts(base, pce, prev_start, inp.start)
                     if known_from is not None and prev_start >= known_from else None)
    partial = (t("rpt_wk_alerts_partial", since=fmt_time(known_from.isoformat(), inp.tz))
               if known_from is not None and inp.start < known_from else None)
    with base.db() as conn:
        withdrawn = alert_store.count_alerts(conn, pce_url=pce.url, org_id=pce.org_id, since=inp.start, until=inp.end,
                                             withdrawn=True)
        alerted = alert_store.alerted_devices(conn, pce_url=pce.url, org_id=pce.org_id, since=inp.start, until=inp.end)
        hosts_since = alert_store.devices_recorded_since(conn, pce_url=pce.url, org_id=pce.org_id)
    top = alerted[:TOP_HOSTS]
    names = display_names(base, {r["key"] for r in top}, lang=lang, period=(inp.start, inp.end))
    severity_table = TableBlock(
        title=t("rpt_wk_tbl_alerts_severity"),
        columns=(Column(key="severity", label=t("rpt_col_severity")), this, previous),
        rows=tuple((severity_name(lang, s.value), alerts.by_severity.get(s.value, 0),
                    alerts_before.by_severity.get(s.value, 0) if alerts_before else None) for s in _SEVERITIES),
        total_rows=len(_SEVERITIES), empty_text="", xlsx_only=True)
    category_table = TableBlock(
        title=t("rpt_wk_tbl_alerts_category"),
        columns=(Column(key="category", label=t("rpt_col_category")), this, previous),
        rows=tuple((t(key), alerts.by_category[c], alerts_before.by_category[c] if alerts_before else None)
                   for c, key in _CATEGORY_KEYS.items()),
        total_rows=len(_CATEGORY_KEYS), empty_text="", xlsx_only=True)
    hosts_table = TableBlock(
        title=t("rpt_wk_tbl_alert_hosts"),
        columns=(Column(key="host", label=t("rpt_col_host"), kind="host"),
                 Column(key="n", label=t("rpt_wk_col_alerts"), kind="number"),
                 Column(key="last", label=t("rpt_wk_col_latest_alert"), kind="time")),
        rows=tuple((names.get(r["key"], r["key"]), r["n"], r["last"]) for r in top), total_rows=len(alerted),
        # alerts but none about a host (.135: 3 system alerts) are no "no alert" (6.19.3 acceptance)
        empty_text=t("rpt_wk_alert_hosts_hostless" if sum(alerts.by_severity.values()) else "rpt_wk_alert_hosts_none"),
        limit_note=t("rpt_limit_top_n", n=TOP_HOSTS) if len(alerted) > len(top) else None,
        host_keys=host_keys(host=(host_key({}, r["key"]) for r in top)), host_section="alerts", xlsx_only=True)
    # alerts raised before hosts were recorded with them name no host: the ranking cannot count those
    hosts_partial = (t("rpt_wk_alert_hosts_since", since=fmt_time(hosts_since.isoformat(), inp.tz))
                     if hosts_since is not None and hosts_since > inp.start else None)
    severity_share = ShareBlock(
        title=t("rpt_wk_chart_severity"), empty_text=t("rpt_wk_alert_hosts_none"),
        parts=tuple(Share(label=severity_name(lang, sv.value), value=alerts.by_severity.get(sv.value, 0),
                          tone=SEVERITY_PART[sv]) for sv in _SEVERITIES))
    # ── VENs ────────────────────────────────────────────────────────────────
    fleet = read_fleet(base, now)
    not_online = sum(fleet.counts[b] for b in OUT_OF_CONTACT)
    bucket_table = TableBlock(
        title=t("rpt_wk_tbl_ven_state"),
        columns=(Column(key="state", label=t("rpt_wk_col_state")),
                 Column(key="n", label=t("rpt_col_managed_hosts"), kind="number")),
        rows=tuple((t(_BUCKET_LABELS[b]), fleet.counts[b]) for b in BUCKETS) if fleet.known else (),
        total_rows=len(BUCKETS) if fleet.known else 0, empty_text=t("rpt_ven_quality_no_inventory"), xlsx_only=True)
    # Out of contact now, with the last heartbeat inside the period: the hosts that went quiet during it.
    lost = [w for w in fleet.offline() if w.last_heartbeat_at
            and inp.start <= datetime.fromisoformat(w.last_heartbeat_at) < inp.end]
    # None of them: say where the ones out of contact now went quiet, so "1 out of contact" above and an empty table
    # here do not read as a contradiction (6.19.0 reader test)
    after = sum(1 for w in fleet.offline() if w.last_heartbeat_at
                and datetime.fromisoformat(w.last_heartbeat_at) >= inp.end)
    before = len(fleet.offline()) - after
    lost_none = (t("rpt_ven_quality_no_inventory") if not fleet.known
                 else t("rpt_wk_lost_none_now") if not fleet.offline()
                 else t("rpt_wk_lost_none", n=f"{len(fleet.offline()):,}", before=f"{before:,}", after=f"{after:,}"))
    lost_table = TableBlock(
        title=t("rpt_wk_tbl_lost"),
        columns=(Column(key="host", label=t("rpt_col_host"), kind="host"),
                 Column(key="heartbeat", label=t("rpt_ven_col_heartbeat"), kind="time"),
                 Column(key="bucket", label=t("rpt_ven_col_bucket"))),
        rows=tuple((fleet.name[w.href], w.last_heartbeat_at, t(_BUCKET_KEYS[fleet.buckets[w.href]])) for w in lost),
        total_rows=len(lost), empty_text=lost_none,
        host_keys=host_keys(host=(w.href for w in lost)), host_section="status", xlsx_only=True)
    # The modes of the previous period's last day, from that day's snapshot: only for a period that ends now (the
    # inventory is today's), as the security risk report compares them.
    ends_now = (now.astimezone(inp.tz).date() - inp.end.astimezone(inp.tz).date()).days <= 1
    modes_now = Counter(w.enforcement_mode if w.enforcement_mode in MODES else "unknown" for w in fleet.hosts)
    modes_before: workloads.ModeCounts | None = None
    if ends_now:
        with reads.reading(base) as conn:
            modes_before = workloads.mode_counts_on(conn, db_day(inp.start - timedelta(microseconds=1)))

    def mode_before(mode: str) -> int | None:
        if modes_before is None:
            return None
        if mode == "unknown":  # the managed hosts of that day the PCE gave no mode of these for
            return modes_before.hosts - sum(modes_before.modes.get(m, 0) for m in MODES)
        return modes_before.modes.get(mode, 0)
    mode_rows = [m for m in (*MODES, "unknown") if m != "unknown" or modes_now["unknown"] or mode_before("unknown")]
    modes_table = TableBlock(
        title=t("rpt_wk_tbl_modes"),
        columns=(Column(key="mode", label=t("rpt_ven_col_mode")),
                 Column(key="now", label=t("rpt_wk_col_hosts_now"), kind="number"),
                 Column(key="before", label=t("rpt_wk_col_hosts_before"), kind="number")),
        rows=tuple((mode_word(lang, m) if m != "unknown" else t("rpt_ven_unknown"), modes_now[m], mode_before(m))
                   for m in mode_rows) if fleet.known else (),
        total_rows=len(mode_rows) if fleet.known else 0, empty_text=t("rpt_ven_quality_no_inventory"), xlsx_only=True)
    no_hosts = t("rpt_sec_no_hosts" if fleet.known else "rpt_ven_quality_no_inventory")
    ven_state_share = ShareBlock(
        title=t("rpt_wk_chart_ven_state"), empty_text=no_hosts,
        parts=tuple(Share(label=t(_BUCKET_LABELS[b]), value=fleet.counts[b], tone=BUCKET_PART[b]) for b in BUCKETS))
    mode_share = modes_share(lang, t("rpt_wk_chart_modes"), modes_now, no_hosts, modes=mode_rows)

    # ── traffic, new connections and the rules ──────────────────────────────
    traffic = read_traffic(inp, base, prev_start)
    with base.flows().connect() as conn:  # the install's store is still this PCE's after a pull that took minutes
        require_same_pce(conn, pce)
    decision_blocks: tuple[Block, ...]  # the bar on the page, its table in the XLSX
    new_blocks: tuple[Block, ...] = ()
    app_blocks: tuple[Block, ...]
    rule_findings: tuple[Finding, ...] = ()
    caveats: tuple[str, ...] = ()
    rules_not_run: str | None  # why the traffic rules did not run (their findings cannot be counted); None: they ran
    if isinstance(traffic, NoTraffic):
        no_flows = t("rpt_wk_no_flows", reason=traffic.reason)
        rules_not_run = no_flows
        decision_blocks = app_blocks = (TextBlock(paragraphs=(no_flows,)),)
        pb: int | None = None
        pb_before: int | None = None
        pb_note: str | None = no_flows
        new_now: dict[str, int | None] = dict.fromkeys(NEW_KINDS)
        new_before: dict[str, int | None] = dict.fromkeys(NEW_KINDS)
        new_note: str | None = no_flows
        traffic_notes: tuple[str, ...] = (no_flows, *((t("rpt_wk_pce_error", detail=traffic.detail),)
                                                       if traffic.detail else ()))
        rules_section = findings.unevaluated_section(
            [], lang, title=t("rpt_rules_sec_unevaluated"), intro=t("rpt_trf_findings_intro"),
            table_title=t("rpt_rules_tbl_unevaluated"), evaluated=False, not_run_key="rpt_wk_rules_no_flows")
    else:
        def no_previous(key: str) -> str:
            """Why a chapter gives no previous period: the PCE's reason when the traffic came from it."""
            if traffic.before_unread:
                return t("rpt_wk_no_previous_unread", n=f"{traffic.before_unread:,}")
            if not traffic.reaches:
                return t("rpt_wk_no_previous_pce")
            return t("rpt_wk_no_previous_long", n=traffic.long_before) if traffic.long_before else t(key)

        totals = traffic.totals
        saw = flowsections.seen(totals)
        by_before = {d.decision: d for d in traffic.before.decided()} if traffic.before is not None else None
        decided = totals.decided() if totals.flows else []
        decisions_table = TableBlock(
            title=t("rpt_wk_tbl_decisions"),
            columns=(Column(key="decision", label=t("rpt_col_decision")),
                     Column(key="now", label=t("rpt_wk_col_connections_now"), kind="number"),
                     Column(key="before", label=t("rpt_wk_col_connections_before"), kind="number")),
            rows=tuple((t(DECISION_KEYS[d.decision]), d.connections,
                        by_before[d.decision].connections if by_before is not None else None) for d in decided),
            total_rows=len(decided), empty_text=t("rpt_no_flows"), xlsx_only=True)
        # the connections without a decision are a part of the bar: a whole of the decided ones alone would hide them
        decisions_share = decisions_share_block(
            lang, t("rpt_wk_chart_decisions"), ((d.decision, d.connections) for d in decided),
            totals.undecided.connections if totals.flows else 0, t("rpt_no_flows"))
        decision_blocks = (decisions_share, decisions_table)
        app_blocks = _apps(traffic, lang, no_previous("rpt_wk_flows_no_previous") if totals.flows else t("rpt_no_flows"))
        by_now = {d.decision: d for d in decided}
        pb = by_now["potentially_blocked"].connections if totals.flows else None
        pb_before = by_before["potentially_blocked"].connections if by_before is not None and totals.flows else None
        pb_note = (pb_deny_sentence(lang, by_now["potentially_blocked"].deny_connections,
                                    by_now["potentially_blocked"].unsure_connections, connections=True)
                   if totals.flows else t("rpt_no_flows"))
        new = traffic.new
        new_now, new_before, new_note = dict(new.now), dict(new.before), new.note
        new_table = TableBlock(
            title=t("rpt_wk_tbl_new"),
            columns=(Column(key="kind", label=t("rpt_wk_col_new_kind")), this, previous),
            rows=tuple((t(_NEW_LABELS[k]), new.now[k], new.before[k]) for k in NEW_KINDS),
            total_rows=len(NEW_KINDS), empty_text="", xlsx_only=True)
        new_blocks = (new_table,)
        new_notes = tuple(x for x in (new.partial, new.accumulating,
                                      None if new.prev_known else no_previous("rpt_wk_new_no_previous")) if x)
        rule_findings = findings.as_findings(traffic.outcomes, lang)
        rules_not_run = None if totals.flows else t("rpt_no_flows")
        rules_section = findings.unevaluated_section(
            traffic.outcomes, lang, title=t("rpt_rules_sec_unevaluated"), intro=t("rpt_trf_findings_intro"),
            table_title=t("rpt_rules_tbl_unevaluated"), evaluated=bool(totals.flows))
        caveats = caveats_in_order(gaps=traffic.coverage.caveats, undecided=flowsections.undecided_caveat(
            lang, saw, elsewhere=t("rpt_title_traffic")), rollup=rollup_caveat(lang, traffic.long_days))
        traffic_notes = (*traffic.coverage.lines, *traffic.notes, *new_notes)
    # ── policy ──────────────────────────────────────────────────────────────
    events = audit_counts(inp.ctx, start=inp.start, end=inp.end, top=0, now=now)
    events_prev = audit_counts(inp.ctx, start=prev_start, end=inp.start, top=0, now=now)
    # as the audit report: a period with no event at all has no count to give, and the previous one is compared
    # with only when its events were all collected
    provisions = events.by_type.get(PROVISION, 0) if events.total else None
    provisions_before = events_prev.by_type.get(PROVISION, 0) if not events_prev.coverage.gaps else None
    by_user = events.type_users.get(PROVISION, [])
    users_table = TableBlock(
        title=t("rpt_wk_tbl_provision_users", n=PROVISION_USERS),
        columns=(Column(key="user", label=t("rpt_col_user")),
                 Column(key="n", label=t("rpt_wk_col_provisions"), kind="number")),
        rows=tuple((name, n) for name, n in by_user), total_rows=len(by_user),
        empty_text=t("rpt_aud_none_provisions") if not provisions else t("rpt_aud_no_user"), xlsx_only=True)
    # ── the chapters: what goes on, what changed, how the week is made up; the tables are in the XLSX ──
    sections = (
        *_detections(base, inp),
        Section(id="apps", title=t("rpt_wk_sec_apps"), intro=t("rpt_wk_apps_intro"), blocks=app_blocks),
        Section(id="makeup", title=t("rpt_wk_sec_makeup"), blocks=(
            *decision_blocks, severity_share, ven_state_share, mode_share)),
        Section(id="detail", title=t("rpt_wk_sec_detail"), blocks=(
            severity_table, category_table, hosts_table, bucket_table, lost_table, modes_table, *new_blocks,
            users_table)))

    # ── key numbers ─────────────────────────────────────────────────────────
    of_vens = ven_findings(fleet, lang)
    # the rules' findings and the VENs', the most severe first (the rules' before the VENs' of the same severity)
    found = sorted((*rule_findings, *of_vens), key=lambda f: -SEVERITY_ORDER.index(f.severity))

    # an alert is a record; whether a notification goes out is the rule's setting ("58 alerts sent" was 5 messages and
    # 53 records, 6.30.0). The rest wait, failed or had no channel.
    other = alerts.total - alerts.notified - alerts.recorded
    went_out = (t("rpt_wk_alerts_went_out" if other <= 0 else "rpt_wk_alerts_went_out_rest", sent=f"{alerts.notified:,}",
                  recorded=f"{alerts.recorded:,}", rest=f"{other:,}") if alerts.total else None)
    alerts_note = " ".join(x for x in (went_out, partial) if x) or None

    def severe(fs: Sequence[Finding]) -> int:
        return sum(1 for f in fs if f.severity in (Severity.CRITICAL, Severity.HIGH))
    # The first number (6.19.0; it was the alerts sent, 0 beside a critical finding read as "all is well"): the
    # report's own critical and high findings — the traffic rules' (the security risk report's number for the same
    # period) and the VENs'. Not a 0 when the rules did not run: their findings are then not known.
    kpis = (
        Kpi(key="critical_high_findings", label=t("rpt_sec_kpi_critical_high"),
            value=severe(found) if rules_not_run is None else None, previous=None, better="lower",
            note=rules_not_run if rules_not_run is not None
            else t("rpt_wk_kpi_findings_note", rules=f"{severe(rule_findings):,}", vens=f"{severe(of_vens):,}")
            if fleet.known else t("rpt_wk_kpi_findings_note_no_vens", rules=f"{severe(rule_findings):,}")),
        # how many alerts there were is how loud the rules were, not how safe the network is: 0 -> 3 system alerts read
        # as "riskier than last week", 620 fewer as "better" (6.19.2 reader test, .135 and .106)
        Kpi(key="new_alerts", label=t("rpt_wk_kpi_new_alerts"), value=alerts.total,
            previous=alerts_before.total if alerts_before else None, better="neutral", note=alerts_note),
        # before the inventory is collected there is no VEN to count: not a 0 (a new install's first report, 6.30.0)
        Kpi(key="vens_not_online", label=t("rpt_wk_kpi_vens_not_online"), value=not_online if fleet.known else None,
            previous=None, better="lower", note=None if fleet.known else t("rpt_wk_vens_unknown")),
        Kpi(key="pb_connections", label=t("rpt_wk_kpi_pb_connections"), value=pb, previous=pb_before, better="lower",
            note=pb_note),
        Kpi(key="critical_high_alerts", label=t("rpt_wk_kpi_critical_high_alerts"), value=alerts.critical_high,
            previous=alerts_before.critical_high if alerts_before else None, better="neutral", note=partial),
        # more new connections is change, not risk: the management ones among them are what to check (the 6.19.1
        # reader test read "new connections up 281,147" as the week getting worse while those fell 365 to 69)
        Kpi(key="new_connections", label=t("rpt_new_kpi_new"), value=new_now["new"], previous=new_before["new"],
            better="neutral", note=new_note, comparable=isinstance(traffic, NoTraffic) or traffic.new.comparable),
        Kpi(key="provisions", label=t("rpt_aud_kpi_provisions"), value=provisions, previous=provisions_before,
            better="neutral", note=None if provisions is not None else t("rpt_aud_no_events")))

    if events.coverage.gaps or partial:  # events not all collected, or alerts recorded for a part of the period
        part_missing()  # the counts are of a part: not kept as the next period's "previous"
    quality = (
        *traffic_notes,
        t("rpt_ven_quality_inventory", at=fmt_time(fleet.collected_at, inp.tz)) if fleet.collected_at
        else t("rpt_ven_quality_no_inventory"),
        t("rpt_aud_quality_gaps", n=len(events.coverage.gaps)) if events.coverage.gaps else t("rpt_aud_quality_whole"),
        *((partial,) if partial else ()), *((hosts_partial,) if hosts_partial else ()),
        *((t("rpt_wk_alerts_withdrawn", n=withdrawn),) if withdrawn else ()),
        *(() if alerts_before is not None else (t("rpt_wk_alerts_no_previous"),)),
        *(() if modes_before is not None else (t("rpt_wk_modes_no_previous"),)))
    return ReportDocument(
        report_type=inp.params.report_type, lang=lang, title=t("rpt_title_weekly_overview"), period_start=inp.start,
        period_end=inp.end, generated_at=now, pce_label=inp.pce_label, kpis=kpis, findings=tuple(found),
        caveats=caveats, data_quality=quality,
        findings_pending=() if fleet.known else (t("rpt_wk_pending_vens"),),
        sections=(*sections, *rules_section))
