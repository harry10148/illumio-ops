"""The period's stored detections and detection-category alert history; this report never queries the PCE."""
from __future__ import annotations

import dataclasses
import sqlite3
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from typing import Any

from illumio_ops.domain.alert_devices import devices_of_detection
from illumio_ops.domain.alertcategory import category_filter
from illumio_ops.domain.report import (
    Column,
    Kpi,
    ReportDocument,
    Section,
    TableBlock,
    TextBlock,
)
from illumio_ops.domain.values import (
    SEVERITY_ORDER,
    DeliveryStatus,
    DetectorKind,
    IngestSource,
    ReportType,
)
from illumio_ops.services.alerts.channels import scrub
from illumio_ops.services.analysis.context import load_lateral_context
from illumio_ops.services.collect.mode import collects
from illumio_ops.services.context import AppContext
from illumio_ops.services.reports import method
from illumio_ops.services.reports.common import (
    detector_name,
    host_key,
    host_keys,
    host_name,
    severity_name,
    tr,
)
from illumio_ops.services.reports.detection_words import detection_sentence, how_judged
from illumio_ops.services.reports.reads import reading
from illumio_ops.services.reports.registry import BuildInput
from illumio_ops.services.reports.render_html import fmt_time
from illumio_ops.services.reports.weekly_overview import alerts_known_from
from illumio_ops.store import alerts as alert_store
from illumio_ops.store import detection_annotations
from illumio_ops.store.flowdb import analysis
from illumio_ops.store.flowdb.db import db_time

# The lateral-posture report uses 1,000 detections; keep the same ranked detail size here.
DETECTION_ROWS = 1000
TOP_HOSTS = 5
_DETECTION_CATEGORIES = ("lateral", "anomaly")
_SEVERITIES = tuple(reversed(SEVERITY_ORDER))
_DELIVERY_NOT_NOTIFIED = frozenset({DeliveryStatus.GROUPED.value, DeliveryStatus.NO_CHANNEL.value,
                                    DeliveryStatus.NOT_NOTIFIED.value, DeliveryStatus.BELOW_SEVERITY.value,
                                    DeliveryStatus.PAUSED.value})


def _host_rows(conn: sqlite3.Connection, start: datetime, end: datetime) -> list[sqlite3.Row]:
    return conn.execute("SELECT detector, fingerprint, subject_key, critical_asset FROM detections WHERE first_seen >= ? "
                        f"AND first_seen < ? AND {analysis.CURRENT}", (db_time(start), db_time(end))).fetchall()


def _period_alerts(ctx: AppContext, pce_url: str, org_id: str, start: datetime,
                   end: datetime) -> list[sqlite3.Row]:
    out: list[sqlite3.Row] = []
    with ctx.db() as conn:
        for category_name in _DETECTION_CATEGORIES:
            types, inside, outside = category_filter(category_name)  # type: ignore[arg-type]
            out.extend(alert_store.period_alerts(conn, pce_url=pce_url, org_id=org_id, since=start, until=end,
                                                 rule_types=types, detectors_in=inside, detectors_not_in=outside))
    return out


def _deliveries(ctx: AppContext, alert_ids: list[int]) -> list[sqlite3.Row]:
    if not alert_ids:
        return []
    with ctx.db() as conn:
        return [row for i in range(0, len(alert_ids), 500)
                for row in alert_store.deliveries(conn, alert_ids[i:i + 500]) if row["about"] == "alert"]


def _local_day(at: str, tz: Any) -> date:
    return datetime.fromisoformat(at).astimezone(tz).date()


def detection_content(inp: BuildInput, base: AppContext | None = None) -> ReportDocument:
    """Build the detection sections and their KPIs for a report which owns these chapters.

    Detection records, alert history and their collection mode always belong to the install, even when the
    containing report has pulled a temporary traffic store for its exposure chapters.
    """
    ctx = base or inp.install or inp.ctx
    inp = dataclasses.replace(inp, ctx=ctx)
    lang = inp.lang
    settings = ctx.settings.current()
    pce = settings.pce
    detection_mode = collects(settings, IngestSource.TRAFFIC)
    lateral = load_lateral_context(ctx, now=inp.now)
    with reading(ctx) as conn:
        if detection_mode:
            kind_counts = analysis.detection_counts(conn, inp.start, inp.end)
            detection_rows, detection_total = analysis.detections_first_seen_between(
                conn, inp.start, inp.end, limit=DETECTION_ROWS)
            all_detection_rows = _host_rows(conn, inp.start, inp.end)
            set_aside = method.set_aside(conn, inp.start, inp.end)
        else:
            kind_counts, detection_rows, detection_total, all_detection_rows, set_aside = {}, [], 0, [], method.SetAside(0)
    with ctx.db() as conn:
        marks = detection_annotations.for_pce(conn, pce.url, pce.org_id)
    known_from = alerts_known_from(ctx, pce, inp.now)
    alerts = _period_alerts(ctx, pce.url, pce.org_id, inp.start, inp.end)
    deliveries = _deliveries(ctx, [int(a["id"]) for a in alerts])
    alerts_by_id = {int(a["id"]): a for a in alerts}
    deliveries_by_alert: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for delivery in deliveries:
        deliveries_by_alert[int(delivery["alert_id"])].append(delivery)

    failed = [d for d in deliveries if d["status"] == DeliveryStatus.FAILED.value]
    known_alerts = sum(1 for a in alerts if a["grouped_annotation"] is not None)
    # Counted per channel, but for "not notified": alerts that went to none. Pending is kept separate from those.
    rule_stats: dict[str, dict[str, Any]] = {}
    for rule in settings.alerts.rules:
        if rule.type == "lateral":
            rule_stats[rule.id] = {"name": rule.name or tr(lang, rule.pack_key or ""), "fired": 0,
                                   "severity": Counter(), "known": 0, "sent": 0, "failed": 0,
                                   "not_notified": 0, "pending": 0}
    for alert in alerts:
        rid = str(alert["rule_id"])
        info = rule_stats.setdefault(rid, {"name": str(alert["rule_name"]), "fired": 0,
                                           "severity": Counter(), "known": 0, "sent": 0, "failed": 0,
                                           "not_notified": 0, "pending": 0})
        info["name"] = str(alert["rule_name"] or info["name"])
        info["fired"] += 1
        info["severity"][str(alert["severity"])] += 1
        info["known"] += int(alert["grouped_annotation"] is not None)
        kept = 0
        for delivery in deliveries_by_alert[int(alert["id"])]:
            status = str(delivery["status"])
            if status in _DELIVERY_NOT_NOTIFIED:
                kept += 1
            elif status in info:
                info[status] += 1
        # one that went to a channel was notified, whichever others it was too minor for: counted when none had it
        info["not_notified"] += int(kept > 0 and kept == len(deliveries_by_alert[int(alert["id"])]))

    by_kind_hosts: dict[str, set[str]] = defaultdict(set)
    host_kinds: dict[str, Counter[str]] = defaultdict(Counter)
    for row in all_detection_rows:
        for device in devices_of_detection(str(row["fingerprint"])):
            by_kind_hosts[str(row["detector"])].add(device.key)
            host_kinds[device.key][str(row["detector"])] += 1
    # none listed because every one was made by the old rules: not "none" (data notes say why)
    none_text = tr(lang, "rpt_det_set_aside_empty" if set_aside.total and not detection_total else "rpt_det_none")
    all_kinds = [kind.value for kind in DetectorKind]
    empty_kinds = [kind for kind in all_kinds if kind_counts.get(kind, (0, 0))[0] == 0]
    by_kind = TableBlock(
        title=tr(lang, "rpt_det_tbl_by_kind"),
        columns=(Column(key="kind", label=tr(lang, "rpt_col_detector")),
                 Column(key="new", label=tr(lang, "rpt_det_col_new"), kind="number"),
                 Column(key="high_critical", label=tr(lang, "rpt_col_high_or_critical"), kind="number"),
                 Column(key="hosts", label=tr(lang, "rpt_det_col_hosts"), kind="number"),
                 Column(key="critical_assets", label=tr(lang, "rpt_det_col_critical_assets"), kind="number")),
        rows=tuple((detector_name(lang, kind), *kind_counts.get(kind, (0, 0)), len(by_kind_hosts[kind]),
                    sum(1 for row in all_detection_rows if row["detector"] == kind and row["critical_asset"]))
                   for kind in all_kinds),
        total_rows=len(all_kinds), empty_text=none_text, xlsx_only=True)
    kinds_key = "rpt_det_no_kinds_set_aside" if set_aside.total else "rpt_det_no_kinds"
    none_line = (TextBlock(paragraphs=(tr(lang, kinds_key, kinds=tr(lang, "rpt_list_sep").join(
        detector_name(lang, kind) for kind in empty_kinds)),)) if empty_kinds else None)

    # names as the workbench gives them: the inventory, else what the flows called the host (an unmanaged Workload
    # has a name there), else words — the inventory alone called those "removed" (6.15.0 on .106)
    from illumio_ops.services.hosts import display_names
    named = display_names(ctx, {str(r["subject_key"]) for r in detection_rows} | set(host_kinds), lang=lang,
                          period=(inp.start, inp.end))

    def shown(key: str) -> str:
        return host_name(lateral.hosts, key, lang, lateral.address_hosts) if key.startswith("ip:") else \
            named.get(key) or host_name(lateral.hosts, key, lang, lateral.address_hosts)

    detection_table_rows = tuple(
        (severity_name(lang, str(row["severity"])),
         # the detector and what it saw in one column: a ninth column would make the table scroll on screen
         tr(lang, "rpt_det_kind_what", kind=detector_name(lang, str(row["detector"])),
            what=detection_sentence(lang, str(row["detector"]), str(row["summary_json"]),
                                    shown(str(row["subject_key"])))),
         shown(str(row["subject_key"])),
         row["first_seen"], row["last_seen"], row["occurrences"],
         tr(lang, "rpt_yes") if row["critical_asset"] else tr(lang, "rpt_no"),
         tr(lang, "rpt_yes") if detection_annotations.marked(row, marks) else tr(lang, "rpt_no"))
        for row in detection_rows)
    detail = TableBlock(
        title=tr(lang, "rpt_det_tbl_list"),
        columns=(Column(key="severity", label=tr(lang, "rpt_col_severity")),
                 Column(key="kind", label=tr(lang, "rpt_det_col_kind_what")),
                 Column(key="host", label=tr(lang, "rpt_col_host"), kind="host"),
                 Column(key="first", label=tr(lang, "rpt_col_first_seen"), kind="time"),
                 Column(key="last", label=tr(lang, "rpt_col_last_seen_so_far"), kind="time"),
                 Column(key="occurrences", label=tr(lang, "rpt_col_occurrences_so_far"), kind="number"),
                 Column(key="critical", label=tr(lang, "rpt_det_col_critical_assets")),
                 Column(key="known", label=tr(lang, "rpt_det_col_known"))),
        rows=detection_table_rows, total_rows=detection_total, empty_text=none_text,
        limit_note=tr(lang, "rpt_limit_top", shown=len(detection_rows), total=detection_total)
        if detection_total > len(detection_rows) else None,
        host_keys=host_keys(host=(host_key({}, str(row["subject_key"])) for row in detection_rows)),
        host_section="connections", xlsx_only=True)
    # The page's list: one row per kind and host, for the same host's same kind is one thing to look at (6.22.0: 93
    # detections were 93 rows on .106, 25 of them of one host). detection_rows come most severe first, a critical
    # asset before the others, so a group's first row is its most serious one and gives its example.
    groups: dict[tuple[str, str], list[sqlite3.Row]] = {}
    for row in detection_rows:
        groups.setdefault((str(row["detector"]), str(row["subject_key"])), []).append(row)
    rank = {s.value: n for n, s in enumerate(_SEVERITIES)}
    grouped = sorted(groups.values(), key=lambda rows: (
        rank.get(str(rows[0]["severity"]), len(rank)), not any(r["critical_asset"] for r in rows), -len(rows),
        str(rows[0]["detector"]), str(rows[0]["subject_key"])))
    summary = TableBlock(
        title=tr(lang, "rpt_det_tbl_grouped"),
        columns=(Column(key="severity", label=tr(lang, "rpt_col_severity")),
                 Column(key="kind", label=tr(lang, "rpt_col_detector")),
                 Column(key="host", label=tr(lang, "rpt_col_subject"), kind="host"),
                 Column(key="n", label=tr(lang, "rpt_det_col_new"), kind="number"),
                 Column(key="last", label=tr(lang, "rpt_col_last_seen_so_far"), kind="time"),
                 Column(key="what", label=tr(lang, "rpt_det_col_example")),
                 Column(key="critical", label=tr(lang, "rpt_det_col_critical_assets"))),
        rows=tuple((severity_name(lang, str(rows[0]["severity"])), detector_name(lang, str(rows[0]["detector"])),
                    shown(str(rows[0]["subject_key"])), len(rows), max(str(r["last_seen"]) for r in rows),
                    detection_sentence(lang, str(rows[0]["detector"]), str(rows[0]["summary_json"]),
                                       shown(str(rows[0]["subject_key"]))),
                    tr(lang, "rpt_yes") if any(r["critical_asset"] for r in rows) else "") for rows in grouped),
        total_rows=len(grouped), empty_text=none_text,
        limit_note=tr(lang, "rpt_det_grouped_read", shown=f"{len(detection_rows):,}", total=f"{detection_total:,}")
        if detection_total > len(detection_rows) else None,
        host_keys=host_keys(host=(host_key({}, str(rows[0]["subject_key"])) for rows in grouped)),
        host_section="connections")

    host_ranked = sorted(host_kinds.items(), key=lambda item: (-sum(item[1].values()), item[0]))[:TOP_HOSTS]
    host_table = TableBlock(
        title=tr(lang, "rpt_det_tbl_hosts"),
        columns=(Column(key="host", label=tr(lang, "rpt_col_host"), kind="host"),
                 Column(key="detections", label=tr(lang, "rpt_col_count"), kind="number"),
                 Column(key="kinds", label=tr(lang, "rpt_col_detector"))),
        rows=tuple((shown(key), sum(kinds.values()), tr(lang, "rpt_list_sep").join(
            f"{detector_name(lang, kind)}: {count}" for kind, count in
            sorted(kinds.items(), key=lambda item: (-item[1], item[0])))) for key, kinds in host_ranked),
        total_rows=len(host_kinds), empty_text=tr(lang, "rpt_det_hosts_none"),
        limit_note=tr(lang, "rpt_limit_top", shown=len(host_ranked), total=len(host_kinds))
        if len(host_kinds) > len(host_ranked) else None,
        host_keys=host_keys(host=(host_key({}, key) for key, _ in host_ranked)), host_section="connections",
        xlsx_only=True)

    alert_rows = []
    same_name = Counter(str(stats["name"]) for stats in rule_stats.values())
    # the rules that fired first: the page prints those and counts the others
    for rule_id, stats in sorted(rule_stats.items(), key=lambda item: (
            -int(item[1]["fired"]), str(item[1]["name"]).casefold(), item[0])):
        severity_counts = stats["severity"]
        # a rule's id only tells apart two rules of the same name: otherwise it is noise beside the name
        label = str(stats["name"]) if same_name[str(stats["name"])] == 1 else f"{stats['name']} (…{rule_id[-6:]})"
        spread = tr(lang, "rpt_list_sep").join(f"{severity_name(lang, s.value)} {severity_counts[s.value]}"
                                               for s in _SEVERITIES if severity_counts.get(s.value))
        alert_rows.append((label, stats["fired"], spread or "—", stats["known"],
                           stats["sent"], stats["failed"], stats["not_notified"], stats["pending"]))
    fired_rules = sum(1 for r in alert_rows if r[1])
    history = TableBlock(
        title=tr(lang, "rpt_det_tbl_rules"),
        columns=(Column(key="rule", label=tr(lang, "rpt_det_col_rule")),
                 Column(key="fired", label=tr(lang, "rpt_det_col_fired"), kind="number"),
                 Column(key="severity", label=tr(lang, "rpt_col_severity")),
                 Column(key="known", label=tr(lang, "rpt_det_col_known"), kind="number"),
                 Column(key="sent", label=tr(lang, "rpt_det_col_sent"), kind="number"),
                 Column(key="failed", label=tr(lang, "rpt_det_col_failed"), kind="number"),
                 Column(key="not_notified", label=tr(lang, "rpt_det_col_not_notified"), kind="number"),
                 Column(key="pending", label=tr(lang, "rpt_det_col_pending"), kind="number")),
        rows=tuple(alert_rows), total_rows=len(alert_rows), empty_text=tr(lang, "rpt_det_rules_none"),
        html_rows=fired_rules if fired_rules < len(alert_rows) else None, html_rows_always=True,
        html_note=(tr(lang, "rpt_det_rules_quiet" if fired_rules else "rpt_det_rules_all_quiet",
                      n=len(alert_rows) - fired_rules) if fired_rules < len(alert_rows) else None))

    local_start = inp.start.astimezone(inp.tz).date()
    local_end = inp.end.astimezone(inp.tz).date()
    by_day = Counter(_local_day(str(a["fired_at"]), inp.tz) for a in alerts)
    days = []
    day = local_start
    while day < local_end:
        days.append((day.isoformat(), by_day.get(day, 0)))
        day += timedelta(days=1)
    day_spread = TableBlock(
        title=tr(lang, "rpt_det_chart_days"), columns=(
            Column(key="day", label=tr(lang, "rpt_det_col_day")),
            Column(key="n", label=tr(lang, "rpt_det_col_fired"), kind="number")),
        rows=tuple(days), total_rows=len(days), empty_text=tr(lang, "rpt_det_alerts_none"), xlsx_only=True)

    channel_settings = settings.alerts.channels
    failed_rows = []
    for delivery in sorted(failed, key=lambda row: (str(alerts_by_id[int(row["alert_id"])]["fired_at"]),
                                                    int(row["alert_id"]), str(row["channel"])), reverse=True):
        alert = alerts_by_id[int(delivery["alert_id"])]
        error = scrub(str(delivery["last_error"] or ""), channel_settings)
        failed_rows.append((fmt_time(str(alert["fired_at"]), inp.tz), str(alert["rule_name"]),
                            severity_name(lang, str(alert["severity"])), str(delivery["channel"]),
                            int(delivery["attempts"]), error))
    failed_table = TableBlock(
        title=tr(lang, "rpt_det_tbl_failed"),
        columns=(Column(key="fired", label=tr(lang, "rpt_det_col_fired_at")),
                 Column(key="rule", label=tr(lang, "rpt_det_col_rule")),
                 Column(key="severity", label=tr(lang, "rpt_col_severity")),
                 Column(key="channel", label=tr(lang, "rpt_det_col_channel")),
                 Column(key="attempts", label=tr(lang, "rpt_det_col_attempts"), kind="number"),
                 Column(key="error", label=tr(lang, "rpt_det_col_last_error"))),
        rows=tuple(failed_rows), total_rows=len(failed_rows), empty_text=tr(lang, "rpt_det_failed_none"))

    limits = [tr(lang, "rpt_det_limits_suppressed")]
    event_days = settings.collection.retention.event_days
    if detection_mode and inp.start < inp.now - timedelta(days=event_days):
        limits.append(tr(lang, "rpt_det_event_retention", days=event_days))
    # Lightweight mode runs no detector: its detection numbers and lists were never measured, so none is shown as
    # 0 or as "none" (the alerts and their deliveries were, and stay).
    unmeasured = not detection_mode
    if known_from is None:
        limits.append(tr(lang, "rpt_det_alert_floor_unknown"))
    elif inp.start < known_from:
        limits.append(tr(lang, "rpt_det_alert_floor_partial", since=fmt_time(known_from.isoformat(), inp.tz)))
    ch = method.change(inp.ctx)
    limits.extend(method.set_aside_notes(ch, set_aside, lang, inp.tz))  # the old rules' detections, left out
    # The detectors that wait for the baseline did not judge: their 0 is not "none happened" (6.19.6 added the pivot
    # chain to them). This is the merged report's one line on it (6.20.0 removed lateral's own).
    # While the first backfill runs the days may already reach the requirement: "30 of 30, not full" says nothing.
    if detection_mode and lateral.baseline_backfilling:
        limits.append(tr(lang, "rpt_det_baseline_backfilling", section=tr(lang, "rpt_det_sec_how")))
    elif detection_mode and not lateral.baseline_full():
        limits.append(tr(lang, "rpt_det_baseline_accumulating", days=f"{lateral.baseline_days:.0f}",
                         required=lateral.baseline_required, section=tr(lang, "rpt_det_sec_how")))

    total_detections = sum(n for n, _ in kind_counts.values())
    high_critical = sum(high for _, high in kind_counts.values())
    kpis: tuple[Kpi, ...] = (
        Kpi(key="new_detections", label=tr(lang, "rpt_det_kpi_new"), value=total_detections, previous=None),
        Kpi(key="high_critical_detections", label=tr(lang, "rpt_det_kpi_high_critical"), value=high_critical,
            previous=None),
        Kpi(key="detection_alerts", label=tr(lang, "rpt_det_kpi_alerts"), value=len(alerts), previous=None),
        Kpi(key="failed_deliveries", label=tr(lang, "rpt_det_kpi_failed"), value=len(failed), previous=None),
        Kpi(key="known_alerts", label=tr(lang, "rpt_det_kpi_known"), value=known_alerts, previous=None),
    )
    kpi_note = method.set_aside_kpi_note(ch, set_aside, total_detections, lang, inp.tz)
    if kpi_note is not None:  # none counted: no number, not a 0 read as "nothing found"
        kpis = tuple(k.model_copy(update={"value": k.value if total_detections else None, "note": kpi_note})
                     if k.key in ("new_detections", "high_critical_detections") else k for k in kpis)
    if not detection_mode:  # never measured: not listed (a lead cell read "no data" under the caveat saying why)
        kpis = tuple(k for k in kpis if k.key not in ("new_detections", "high_critical_detections"))

    # Lightweight mode runs no detector: the detection chapters were never measured, so they are left out rather
    # than kept empty (an empty chapter is listed as "computed, nothing this period"). The report's first page says
    # once why (rpt_lat_caveat_no_detections); the alerts and their deliveries were measured and stay.
    measured_sections = () if unmeasured else (
        Section(id="detection_list", title=tr(lang, "rpt_det_sec_list"),
                blocks=(summary, *((none_line,) if none_line is not None and detection_total else ()), detail, by_kind,
                        host_table)),
    )
    # How each kind is judged explains the report: with the closing part. The kinds seen; every kind while the baseline
    # fills, for the data note then sends the reader here to find the ones that do not judge yet.
    waiting = detection_mode and (lateral.baseline_backfilling or not lateral.baseline_full())
    explained = [k for k in all_kinds if waiting or kind_counts.get(k, (0, 0))[0]]
    closing = () if unmeasured or not explained else (
        Section(id="how", title=tr(lang, "rpt_det_sec_how"), intro=tr(lang, "rpt_det_how_intro"),
                blocks=(how_judged(lang, explained),)),)

    return ReportDocument(
        report_type=ReportType.LATERAL_POSTURE, lang=lang, title=tr(lang, "rpt_title_lateral_posture"),
        period_start=inp.start, period_end=inp.end, generated_at=inp.now, pce_label=inp.pce_label, kpis=kpis,
        findings=(), findings_off=() if not unmeasured else (tr(lang, "rpt_what_detections"),),
        # the limits are said once, among the report's data notes (a chapter of them repeated every line)
        data_quality=tuple(limits),
        sections=(
            *measured_sections,
            Section(id="alert_history", title=tr(lang, "rpt_det_sec_alerts"),
                    blocks=(history, day_spread, TextBlock(paragraphs=(tr(lang, "rpt_det_delivery_unit"),)))),
            Section(id="failed_deliveries", title=tr(lang, "rpt_det_sec_failed"), blocks=(failed_table,)),
            *closing,
        ))
