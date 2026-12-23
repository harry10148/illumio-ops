"""The one way a report is made (spec §6.5 報表): a manual request and a schedule both enqueue a row; the
reports job runs the oldest queued row through its builder and the renderers. A report that cannot be made
says why and leaves no files; nothing half-made or mixed from two PCEs is kept."""
from __future__ import annotations

import dataclasses
import os
import shutil
import traceback
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from pathlib import Path
from urllib.parse import urlsplit

from loguru import logger

from illumio_ops.domain.conclusion import conclusion
from illumio_ops.domain.echo import HISTORY_DAYS
from illumio_ops.domain.filter import FilterSpec
from illumio_ops.domain.report import CAVEATS_MAX, ReportDocument
from illumio_ops.domain.values import (
    CollectionMode,
    IngestSource,
    Language,
    ReportFormat,
    ReportStatus,
    ReportType,
)
from illumio_ops.i18n import translate
from illumio_ops.services import archive_read, custom_reports
from illumio_ops.services.collect.guard import (
    BindingMismatch,
    normalize_target,
    require_same_pce,
)
from illumio_ops.services.collect.mode import collects
from illumio_ops.services.context import AppContext
from illumio_ops.services.coverage import store_coverage
from illumio_ops.services.flowsource import LONG_RECORD_DAYS, longest_record_days
from illumio_ops.services.ondemand import OnDemandFailed, OnDemandResult, pull_period
from illumio_ops.services.reports import method
from illumio_ops.services.reports.common import utc_days_note
from illumio_ops.services.reports.deliver import deliver, gui_link
from illumio_ops.services.reports.finish import finish
from illumio_ops.services.reports.registry import (
    RETIRED,
    BuildInput,
    Lane,
    ReportFailed,
    ReportParams,
    ReportSpec,
    app_filter_ok,
    flow_retention,
    names_app,
    specs,
)
from illumio_ops.services.reports.render_html import fmt_time, render_html
from illumio_ops.services.reports.render_xlsx import render_xlsx
from illumio_ops.settings.schema import PceSettings, Settings
from illumio_ops.store import reports as store
from illumio_ops.store.flowdb import echo as echo_store
from illumio_ops.store.flowdb.db import StaleGeneration

ERROR_DETAIL_MAX = 500
# Set while a report is built, by the three places that find part of its period missing (time not collected, a pull
# that stopped short, days the archive lacks): its numbers are then not kept as a period to compare with
# (history.with_stored_previous). A report is built in one thread, start to end.
_PART_MISSING: ContextVar[bool] = ContextVar("report_part_missing", default=False)
# Set beside it when a row limit left traffic of the period out: whole days of it may be missing, and against the
# stored numbers of the previous period that would read as a fall. Such a report is compared with none.
_PERIOD_CUT: ContextVar[bool] = ContextVar("report_period_cut", default=False)
SHORTEST_MONTH, LONGEST_MONTH = 28, 31
MAX_GAP_LINES = 10
GAP_REASON_KEYS = {"before_retention": "rpt_gap_reason_before_retention",
                   "not_yet_collected": "rpt_gap_reason_not_yet_collected",
                   "collection_off": "rpt_gap_reason_collection_off", "ingest_failed": "rpt_gap_reason_ingest_failed",
                   "truncated": "rpt_gap_reason_truncated"}


_Fail = ReportFailed


def part_missing() -> None:
    """A builder's word that the report in the making did not read its whole period (a PCE answer that stopped at
    its row limit): its numbers are not kept as a period to compare with. The gaps, pulls and archive days this
    module finds itself are marked where they are found."""
    _PART_MISSING.set(True)


def pce_label(pce: PceSettings) -> str:
    host = urlsplit(pce.url).hostname or pce.url
    return f"{host} (org {pce.org_id})" if pce.org_id else host


def _midnight(day: date, tz: tzinfo | None) -> datetime:
    """00:00 of a calendar day in the display zone, as UTC (each end on its own: a DST change between them)."""
    local = datetime.combine(day, time(0))
    return (local.replace(tzinfo=tz) if tz is not None else local.astimezone()).astimezone(UTC)


def period(now: datetime, lookback_days: int, tz: tzinfo | None) -> tuple[datetime, datetime]:
    """The last `lookback_days` whole days in the display zone, ending at today's 00:00 there (end exclusive)."""
    today = now.astimezone(tz).date()
    return _midnight(today - timedelta(days=lookback_days), tz), _midnight(today, tz)


def params_period(params: ReportParams, now: datetime, tz: tzinfo | None) -> tuple[datetime, datetime]:
    """The report's period: its own calendar days when it names them (both included), else the last lookback_days."""
    if params.period_from is not None and params.period_to is not None:
        return _midnight(params.period_from, tz), _midnight(params.period_to + timedelta(days=1), tz)
    return period(now, params.lookback_days, tz)


def days_back(params: ReportParams, now: datetime, tz: tzinfo | None) -> int:
    """How many days before today the period starts."""
    if params.period_from is not None:
        return (now.astimezone(tz).date() - params.period_from).days
    return params.lookback_days


def reach(ctx: AppContext, now: datetime) -> dict[str, datetime]:
    """Per kind ("flows", "events"), the earliest time the archive can be read back from, where it goes further
    back than the store. Lightweight mode keeps no traffic and archives none: its reports pull from the PCE."""
    collection = ctx.settings.current().collection
    if collection.mode is CollectionMode.LIGHTWEIGHT or not collection.archive.enabled:
        return {}
    edge = archive_read.floors(ctx, now)
    out = {}
    for kind in ("flows", "events"):
        first = archive_read.earliest(ctx, kind, now)
        if first < edge[kind]:
            out[kind] = first
    return out


def earliest_start(settings: Settings, spec: ReportSpec, now: datetime,
                   reached: Mapping[str, datetime]) -> datetime | None:
    """The earliest a period of this type may start (None: no limit). A traffic report reaches the PCE's on-demand
    window or, further back, the first archived day; a type with its own limit counts its days back from today."""
    if spec.retention is not None or spec.needs_traffic:
        base = now - timedelta(days=(spec.retention or flow_retention)(settings))
        return min(base, reached["flows"]) if "flows" in reached else base
    if spec.max_lookback is not None:
        tz = settings.display.zone()
        back = spec.max_lookback(settings)
        # A limit of about a month admits the longest calendar month: a monthly schedule of the previous month
        # (ReportSchedule.period), run on the 1st, starts 31 days back and is not refused for a day.
        back = LONGEST_MONTH if SHORTEST_MONTH <= back < LONGEST_MONTH else back
        return _midnight(now.astimezone(tz).date() - timedelta(days=back), tz)
    return None


def first_day(start: datetime | None, tz: tzinfo | None) -> date | None:
    """The first whole calendar day in the display zone at or after `start` (what a date picker may offer)."""
    if start is None:
        return None
    d = start.astimezone(tz).date()
    return d if _midnight(d, tz) >= start else d + timedelta(days=1)


def whole_month(start: datetime, end: datetime, tz: tzinfo | None) -> bool:
    """[start, end) is one calendar month in the display zone: from a first day's 00:00 to the next first day's."""
    a, b = start.astimezone(tz), end.astimezone(tz)
    first = a.date().replace(day=1)
    following = (first + timedelta(days=32)).replace(day=1)
    return start == _midnight(first, tz) and end == _midnight(following, tz) and b.date() == following


def previous_period(start: datetime, end: datetime, tz: tzinfo | None) -> tuple[datetime, datetime]:
    """The period a report compares with: the same number of calendar days just before [start, end) — or, for one
    whole calendar month, the whole month before it (October is compared with September's 30 days, not with the 31
    days before October)."""
    first = start.astimezone(tz).date()
    if whole_month(start, end, tz):
        return _midnight((first - timedelta(days=1)).replace(day=1), tz), start
    days = (end.astimezone(tz).date() - first).days
    return _midnight(first - timedelta(days=days), tz), start


def comparable(prev_start: datetime, prev_end: datetime, start: datetime, end: datetime, tz: tzinfo | None) -> bool:
    """Whether [prev_start, prev_end) is the previous period of [start, end): exactly the one previous_period
    chooses (the same number of days just before; for a whole calendar month, the month before)."""
    return (prev_start, prev_end) == previous_period(start, end, tz)


def pce_target(pce: PceSettings) -> str:
    """The PCE's identity (normalized URL and org); taken from the same settings snapshot as its label."""
    url, org = normalize_target(pce.url, pce.org_id)
    return f"{url}#{org}"


def traffic_covered(ctx: AppContext, start: datetime, end: datetime, *, now: datetime,
                    flows: bool = False) -> bool:
    """Traffic was collected for all of [start, end) with no recorded gap: only then is a count over it a
    number to compare with (spec §4.3: missing data is never shown as 0). flows: the count reads the flows
    table, kept flow_days, not the rollups' rollup_days."""
    settings = ctx.settings.current()
    retention = settings.collection.retention
    floor = ctx.traffic_floor(retention.flow_days if flows else retention.rollup_days, now)
    with ctx.flows().connect() as conn:
        cov = store_coverage(conn, IngestSource.TRAFFIC, (start, end), floor=floor,
                             collected=ctx.ondemand or collects(settings, IngestSource.TRAFFIC))
        # a day not judged yet by the counting rules of the day after it (method.py) is no number to compare with,
        # nor one the store could not judge again (method.before_rejudged)
        waiting = echo_store.unjudged_days(conn, start, end)
        old = method.before_rejudged(echo_store.counting_change(conn), start)
    return cov.covers_any and not cov.gaps and not waiting and not old


def availability(ctx: AppContext) -> dict[ReportType, str | None]:
    """Each built type -> None when it can be generated now, else the message key saying why not. Every mode
    can make every type: a flow report the install keeps no traffic for pulls it from the PCE (spec §6.4), and the
    policy usage report is made whether or not Rule Hit Count is on (its chapter then says why it has no counts;
    until 6.10.0 the Rule Hit Count report was greyed out here). A type that is no longer made is not listed:
    refusal() says where it went."""
    return {t: None for t in specs()}


def pulls_on_demand(ctx: AppContext, spec: ReportSpec, start: datetime, now: datetime,
                    params: ReportParams | None = None) -> bool:
    """The report reads traffic the install does not keep: lightweight mode keeps none, the others keep
    flow_days. A gap inside the kept range stays a disclosed gap (a pull would be slower than the gap is worth)."""
    if not spec.needs_traffic:
        return False
    if spec.needs_traffic_for is not None and params is not None and not spec.needs_traffic_for(ctx, params):
        return False
    return not keeps_traffic(ctx, start, now)


def keeps_traffic(ctx: AppContext, start: datetime, now: datetime) -> bool:
    """The install's own store holds the traffic of a period starting at `start`: not in lightweight mode (it keeps
    none), and only flow_days back in the others."""
    settings = ctx.settings.current()
    if settings.collection.mode is CollectionMode.LIGHTWEIGHT:
        return False
    return start >= now - timedelta(days=settings.collection.retention.flow_days)


def ondemand_lines(res: OnDemandResult, start: datetime, end: datetime, lang: Language,
                   tz: tzinfo | None) -> tuple[str, ...]:
    def tr(key: str, **params: object) -> str:
        return translate(lang, key, {k: str(v) for k, v in params.items()})

    lines = [tr("rpt_quality_ondemand")]
    if (res.earliest is None or res.earliest > start + timedelta(days=1) or res.truncated
            or res.unread_from is not None or res.read_from is not None):
        _PART_MISSING.set(True)
    if res.unread_from is not None or any(b > start for _, b, _ in res.truncated):
        _PERIOD_CUT.set(True)
    if res.earliest is None:
        lines.append(tr("rpt_quality_ondemand_none"))
    elif res.earliest > start + timedelta(days=1):
        lines.append(tr("rpt_quality_ondemand_earliest", start=fmt_time(res.earliest.isoformat(), tz)))
    if res.truncated:  # the baseline before the period included: a connection it missed would count as new
        lines.append(tr("rpt_quality_ondemand_truncated", n=len(res.truncated),
                        start=fmt_time(min(a for a, _, _ in res.truncated).isoformat(), tz),
                        end=fmt_time(max(b for _, b, _ in res.truncated).isoformat(), tz)))
    if res.unread_from is not None:
        lines.append(tr("rpt_quality_ondemand_capped", n=f"{res.rows:,}",
                        start=fmt_time(res.unread_from.isoformat(), tz)))
    if res.read_from is not None:  # the period came first; of the days it is compared with, those before this were left
        lines.append(tr("rpt_quality_ondemand_lead_capped", n=f"{res.rows:,}",
                        start=fmt_time(min(res.read_from, start).isoformat(), tz)))
    longest = longest_record_days(res.ctx, start, end)
    if longest > LONG_RECORD_DAYS:  # traffic this old is kept by the week: the period's counts are of whole weeks
        lines.append(tr("rpt_quality_ondemand_long_records", n=longest))
    return tuple(lines)


def _archive_kinds(ctx: AppContext, spec: ReportSpec, inp: BuildInput, lead: timedelta) -> tuple[str, ...]:
    """What this report reads from the archive: traffic, events or both, when its period starts before what the
    store keeps of it and the archive is on (lightweight mode keeps no traffic: it pulls from the PCE). Traffic
    comes from the archive only when the archive reaches the period's start (and the baseline before it); a period
    the archive covers only in part is pulled from the PCE as before."""
    collection = ctx.settings.current().collection
    if collection.mode is CollectionMode.LIGHTWEIGHT or not collection.archive.enabled:
        return ()
    edge = archive_read.floors(ctx, inp.now)
    traffic = spec.needs_traffic and (spec.needs_traffic_for is None or spec.needs_traffic_for(ctx, inp.params))
    kinds = []
    # The period itself decides (as pulls_on_demand): a period the store keeps reads the store, whose own baseline
    # covers the days before it. Counting the baseline's lead here sent every weekly report to a throwaway store.
    if traffic and inp.start < edge["flows"] and archive_read.earliest(ctx, "flows", inp.now) <= inp.start - lead:
        kinds.append("flows")
    if spec.reads_events and inp.start < edge["events"] and archive_read.archive_files(ctx, "events"):
        kinds.append("events")
    return tuple(kinds)


ARCHIVE_LINE_KEYS = {"flows": "rpt_quality_archive_flows", "events": "rpt_quality_archive_events"}


def _archive_lines(res: archive_read.ArchiveResult, lang: Language, tz: tzinfo | None) -> tuple[str, ...]:
    def tr(key: str, **params: object) -> str:
        return translate(lang, key, {k: str(v) for k, v in params.items()})

    lines = []
    for kind in ("flows", "events"):
        days = res.archived_days.get(kind) or []
        if days:
            lines.append(tr(ARCHIVE_LINE_KEYS[kind], first=days[0], last=days[-1], n=len(days)))
        missing = res.missing_days.get(kind) or []
        if missing:
            shown = ", ".join(missing[:MAX_GAP_LINES]) + ("…" if len(missing) > MAX_GAP_LINES else "")
            lines.append(tr("rpt_quality_archive_missing", n=len(missing), days=shown))
    if res.unreadable:
        lines.append(tr("rpt_quality_archive_unreadable", n=res.unreadable))
    if res.unread_from is not None:
        lines.append(tr("rpt_quality_archive_truncated", n=archive_read.ARCHIVE_MAX_ROWS,
                        start=fmt_time(res.unread_from.isoformat(), tz)))
    return tuple(lines)


def _build(ctx: AppContext, spec: ReportSpec, inp: BuildInput) -> ReportDocument:
    settings = ctx.settings.current()
    lead = spec.ondemand_lead(settings) if spec.ondemand_lead else timedelta(0)
    kinds = _archive_kinds(ctx, spec, inp, lead)
    if kinds:
        with archive_read.archive_period(ctx, start=inp.start - lead, end=inp.end, now=inp.now, kinds=kinds) as arc:
            if spec.ondemand_prepare is not None and "flows" in kinds:
                spec.ondemand_prepare(arc.ctx, inp.now)
            # a type that gets its own traffic reads it, the inventory and alerts from the install, not from the
            # archive's store of events
            built = spec.build(dataclasses.replace(inp, ctx=arc.ctx, install=ctx if spec.own_traffic else None))
        return built.model_copy(update={"data_quality": (*built.data_quality,
                                                         *_archive_lines(arc, inp.lang, inp.tz)),
                                        "caveats": caveats_in_order(
                                            built.caveats, archive=archive_caveat(arc, inp.lang))})
    if not pulls_on_demand(ctx, spec, inp.start, inp.now, inp.params):
        return spec.build(inp)
    try:
        pushed = None if inp.params.filter is None else FilterSpec.model_validate(
            {**inp.params.filter.model_dump(), "start": inp.start - lead, "end": inp.end})
        with pull_period(ctx, start=inp.start - lead, end=inp.end, spec=pushed, now=inp.now, about=inp.start) as res:
            if spec.ondemand_prepare is not None:
                spec.ondemand_prepare(res.ctx, inp.now)
            doc = spec.build(dataclasses.replace(inp, ctx=res.ctx, install=ctx))
            notes = ondemand_lines(res, inp.start, inp.end, inp.lang, inp.tz)  # reads the pulled store: while it is open
            rollup = rollup_caveat(inp.lang, longest_record_days(res.ctx, inp.start, inp.end))
    except OnDemandFailed as exc:
        raise _Fail("rpt_err_ondemand_failed", str(exc)[:ERROR_DETAIL_MAX]) from exc
    # the traffic reports' note says labels are those at the time of each flow: a pulled period's are those of the
    # pull (rpt_quality_ondemand says so), and two notes of one report said both (6.19.0 reader test, .135)
    counts = translate(inp.lang, "rpt_trf_quality_counts", {})
    kept = tuple(translate(inp.lang, "rpt_trf_quality_counts_pulled", {}) if q == counts else q
                 for q in doc.data_quality)
    return doc.model_copy(update={"data_quality": (*kept, *notes),
                                  "caveats": caveats_in_order(doc.caveats, rollup=rollup)})


def _counts_traffic(ctx: AppContext, spec: ReportSpec, params: ReportParams) -> bool:
    """The report counts the period's traffic: a type built on it, or rule usage (the PCE's recompute of the same
    records). The weekly overview says it itself, when it had traffic to count (weekly_overview.py)."""
    if params.report_type is ReportType.POLICY_USAGE:
        return True
    return spec.needs_traffic and (spec.needs_traffic_for is None or spec.needs_traffic_for(ctx, params))


# The parameter each refusal is about, for the API's field name.
REFUSAL_FIELDS = {**{message: "report_type" for message in RETIRED.values()},
                  "rpt_unavailable_not_built": "report_type",
                  "rpt_err_custom_required": "custom_id", "rpt_err_custom_not_supported": "custom_id",
                  "rpt_err_custom_missing": "custom_id", "rpt_err_lookback_beyond_retention": "lookback_days", "rpt_err_app_required": "filter",
                  "rpt_err_filter_not_supported": "filter", "rpt_err_app_filter_shape": "filter",
                  "rpt_err_format_unsupported": "formats", "rpt_err_before_archive": "period_from",
                  "rpt_err_period_not_over": "period_to"}


def unbuilt_reason(report_type: ReportType) -> str:
    """Why a type without a builder cannot be made."""
    return RETIRED.get(report_type, "rpt_unavailable_not_built")


def refusal(settings: Settings, params: ReportParams, *, now: datetime | None = None,
            reached: Mapping[str, datetime] | None = None) -> str | None:
    """Why these parameters cannot make this report (the reason is stored on a failed row), or None. With
    `now`, the period's actual start is checked against earliest_start (a DST change or a short retention can put
    it a few hours past what the lookback limit allows); `reached` is reach(), where the archive goes further."""
    spec = specs().get(params.report_type)
    if spec is None:  # no longer a report of its own: where it went; any other type this build has no builder for
        return unbuilt_reason(params.report_type)
    if not set(params.formats) <= set(spec.formats):
        return "rpt_err_format_unsupported"
    tz = settings.display.zone()
    if now is not None and params.period_to is not None and params.period_to >= now.astimezone(tz).date():
        return "rpt_err_period_not_over"  # whole days only: today is not over yet
    reached = reached or {}
    traffic = spec.retention is not None or spec.needs_traffic
    # A schedule's lookback past the type's own limit; a traffic type whose archive reaches further may go on
    # (earliest_start below has the last word). A named period is checked against earliest_start only.
    if (spec.max_lookback is not None and params.period_from is None
            and params.lookback_days > spec.max_lookback(settings) and not (traffic and "flows" in reached)):
        return "rpt_err_lookback_beyond_retention"
    limit = earliest_start(settings, spec, now, reached) if now is not None else None
    if limit is None and now is not None and spec.reads_events and params.period_from is not None:
        # A named period of an events report starts where events can be read (a lookback keeps showing its gaps).
        floor = now - timedelta(days=settings.collection.retention.event_days)
        limit = min(floor, reached["events"]) if "events" in reached else floor
    if limit is not None and now is not None and params_period(params, now, tz)[0] < limit:
        archive = "flows" in reached if traffic else "events" in reached and spec.reads_events
        return "rpt_err_before_archive" if archive else "rpt_err_lookback_beyond_retention"
    if params.filter is not None and not spec.accepts_filter:
        return "rpt_err_filter_not_supported"
    if params.report_type is ReportType.CUSTOM and params.custom_id is None:
        return "rpt_err_custom_required"
    if params.report_type is not ReportType.CUSTOM and params.custom_id is not None:
        return "rpt_err_custom_not_supported"
    if spec.requires_app and not names_app(params.filter):
        return "rpt_err_app_required"
    if spec.requires_app and not app_filter_ok(params.filter):
        return "rpt_err_app_filter_shape"
    return None


def enqueue(ctx: AppContext, params: ReportParams, *, trigger: str, schedule_id: str | None, now: datetime) -> int:
    """A queued report, or a failed one at once when it cannot be made (the reason is stored, no files)."""
    settings = ctx.settings.current()
    start, end = params_period(params, now, settings.display.zone())
    reason = availability(ctx).get(params.report_type) or refusal(
        settings, params, now=now, reached=reach(ctx, now))
    if reason is None and params.report_type is ReportType.CUSTOM and custom_reports.get(ctx, params.custom_id or 0) is None:
        reason = "rpt_err_custom_missing"
    with ctx.db() as conn:
        return store.insert(conn, report_type=params.report_type.value, params_json=params.model_dump_json(),
                            status=ReportStatus.FAILED if reason else ReportStatus.QUEUED, trigger=trigger,
                            schedule_id=schedule_id, pce_label=pce_label(settings.pce), period_start=start,
                            period_end=end, created_at=now, error_key=reason, pce_target=pce_target(settings.pce))


def recover(ctx: AppContext, *, now: datetime | None = None) -> tuple[int, int, int]:
    """Once, when the service starts and before any report job runs (never from a job: the other lane's report in
    the making would be queued again and made twice): what the stopped service left half done is put right
    (store.recover), and the key numbers of the reports kept are recorded where they are not yet (history)."""
    from illumio_ops.services.reports import history
    at = (now or datetime.now(UTC)).astimezone(UTC)
    with ctx.db() as conn:
        out = store.recover(conn, at=at, error_key="rpt_err_interrupted")
    if any(out):
        logger.info("reports: after the restart {} queued again, {} failed (interrupted twice), {} email(s) marked "
                    "interrupted", *out)
    history.record_kept(ctx, now=at)
    return out


def _file_name(doc: ReportDocument, report_id: int, fmt: ReportFormat, tz: tzinfo | None) -> str:
    last_day = (doc.period_end - timedelta(microseconds=1)).astimezone(tz)
    return f"{doc.report_type.value}-{last_day:%Y%m%d}-{report_id}.{fmt.value}"


def _render(doc: ReportDocument, fmt: ReportFormat, tz: tzinfo | None, *, xlsx: bool = True) -> bytes:
    if fmt is ReportFormat.HTML:
        return render_html(doc, tz=tz, xlsx=xlsx).encode("utf-8")
    if fmt is ReportFormat.XLSX:
        return render_xlsx(doc, tz=tz)
    raise _Fail("rpt_err_format_unsupported", f"{doc.report_type.value}: {fmt.value}")


def _write(out_dir: Path, doc: ReportDocument, report_id: int, formats: tuple[ReportFormat, ...],
           tz: tzinfo | None) -> list[str]:
    out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    names = []
    for fmt in formats:
        data = _render(doc, fmt, tz, xlsx=ReportFormat.XLSX in formats)
        name = _file_name(doc, report_id, fmt, tz)
        part = out_dir / (name + ".part")
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        part.replace(out_dir / name)
        names.append(name)
    return names


def lane_types(lane: Lane) -> set[str]:
    return {t.value for t, s in specs().items() if s.lane == lane}


def run_queued(ctx: AppContext, *, now: datetime | None = None, lane: Lane | None = None) -> int | None:
    """Make the oldest queued report; None when nothing is queued. Never raises for a report's own failure.
    `lane`: only that lane's types (registry.Lane) — "local" also takes every type without a builder, so a report
    queued before an upgrade still gets its failure; None: any type (one caller making everything, as the tests)."""
    at = (now or datetime.now(UTC)).astimezone(UTC)
    with ctx.db() as conn:
        if lane is None:
            row = store.claim_next(conn, at=at)
        elif lane == "local":
            row = store.claim_next(conn, at=at, skip=lane_types("pce"))
        else:
            row = store.claim_next(conn, at=at, only=lane_types(lane))
    if row is None:
        return None
    out_dir = ctx.paths.reports_dir / str(row.id)
    from illumio_ops.services.reports import history  # it imports this module
    fdb = ctx.flows()
    generation = fdb.generation  # noted before the settings it goes with: a switch in between fails the report
    settings = ctx.settings.current()
    tz = settings.display.zone()
    try:
        params = ReportParams.model_validate(row.params)
        # Queued for another PCE than the one configured now — or before reports recorded their PCE (''): either
        # way the data read now may not be the PCE the report names.
        if row.pce_target != pce_target(settings.pce):
            raise _Fail("rpt_err_pce_switched")
        spec = specs().get(params.report_type)
        if spec is None:  # queued before the upgrade that took the type away
            raise _Fail(unbuilt_reason(params.report_type))
        reason = availability(ctx).get(params.report_type)
        if reason:
            raise _Fail(reason)
        _PART_MISSING.set(False)
        _PERIOD_CUT.set(False)
        doc = _build(ctx, spec, BuildInput(ctx=ctx, params=params, start=row.period_start, end=row.period_end,
                                           lang=params.lang or settings.display.language, tz=tz, now=at,
                                           pce_label=row.pce_label))
        complete = not _PART_MISSING.get()
        if fdb.generation != generation:
            raise _Fail("rpt_err_pce_switched")
        if _counts_traffic(ctx, spec, params):  # a period of days that are not UTC days counts its edge days whole
            doc = doc.model_copy(update={"data_quality": (
                *doc.data_quality, *utc_days_note(row.period_start, row.period_end, doc.lang))})
        if not _PERIOD_CUT.get():
            doc = history.with_stored_previous(ctx, doc, row, params, tz=tz)
        # gui_base before finish: finish says in the data notes when the hosts a table names cannot be links
        doc = finish(doc.model_copy(update={"gui_base": settings.reports.gui_external_url.rstrip("/") or None}))
        doc = doc.model_copy(update={"gui_link": gui_link(settings.reports.gui_external_url, row.id),
                                     "conclusion": conclusion(doc, lambda key, p: translate(doc.lang, key, p), tz=tz)})
        files = _write(out_dir, doc, row.id, params.formats, tz)
        # comparable only when it is not: what a later report may not measure itself against (history.py)
        kpis = [{"key": k.key, "label": k.label, "value": k.value, "previous": k.previous,
                 **({} if k.comparable else {"comparable": False})} for k in doc.kpis]
    except Exception as exc:  # noqa: BLE001 - a report's failure is recorded on the report, never raised to the job
        if isinstance(exc, _Fail):
            key, detail = exc.key, exc.detail
        elif isinstance(exc, (StaleGeneration, BindingMismatch)):
            key, detail = "rpt_err_pce_switched", None
        else:
            logger.error("report {} failed: {}", row.id, traceback.format_exc())
            key, detail = "rpt_err_internal", f"{type(exc).__name__}: {exc}"[:ERROR_DETAIL_MAX]
        shutil.rmtree(out_dir, ignore_errors=True)
        with ctx.db() as conn:
            store.finish(conn, row.id, status=ReportStatus.FAILED, at=datetime.now(UTC), files=[], kpis=[],
                         error_key=key, error_detail=detail)
        return row.id
    with ctx.db() as conn:
        # "sending" with "done", in one change: the list says so while the email is going out, and nothing reads a
        # finished report to be emailed as one that is over
        store.finish(conn, row.id, status=ReportStatus.DONE, at=datetime.now(UTC), files=files, kpis=kpis,
                     conclusion=doc.conclusion, email_status="sending" if params.email else None)
    try:
        with ctx.db() as conn:
            store.record_kpis(conn, report_type=row.report_type, pce_target=row.pce_target,
                              match_json=history.match_key(row.params), period_start=row.period_start,
                              period_end=row.period_end, kpis=history.stamp_definitions(kpis), at=datetime.now(UTC),
                              complete=complete, counting=method.counting_of(ctx, row.period_start)
                              if history.reads_traffic(ctx, params) else method.COUNTING)
    except Exception:  # noqa: BLE001 - the report is made: its numbers not being kept must not stop its email
        logger.error("report {}: its key numbers were not kept: {}", row.id, traceback.format_exc())
    if params.email:
        try:
            deliver(ctx, row.id, doc, params, [out_dir / f for f in files], tz=tz)
        except Exception as exc:  # noqa: BLE001 - the report is made: a send that breaks is recorded on it, not raised
            # Left at "sending" it would stay so until the next restart, and the check on the schedules' reports
            # waits for an email that is going out.
            logger.error("report {}: emailing it failed: {}", row.id, traceback.format_exc())
            with ctx.db() as conn:
                store.set_email(conn, row.id, status="failed", detail=f"{type(exc).__name__}: {exc}"[:ERROR_DETAIL_MAX])
    return row.id


@dataclasses.dataclass(frozen=True)
class CoverageText:
    """What a report says about the traffic it could read: `lines` for the data notes (the whole period, or where it
    starts and each gap), `caveats` for under the conclusion (one sentence when there is any gap, else nothing)."""
    lines: tuple[str, ...]
    caveats: tuple[str, ...]


GAP_HOURS_LEAST = 0.1  # the smallest total the gap sentence gives as a number; under it: "less than 0.1 hours"


def gap_caveats(gaps: Sequence[tuple[datetime, datetime, str]], lang: Language) -> tuple[str, ...]:
    """One sentence for every gap there is (not only the MAX_GAP_LINES the notes list): how many, and the hours they
    cover to one decimal (under GAP_HOURS_LEAST: "less than 0.1 hours", never "0.0"). Two gaps over the same time
    (a failed read and a truncated one) are that time once, and one stretch: the count and the hours are of the same
    merged stretches."""
    if not gaps:
        return ()
    _PART_MISSING.set(True)
    seconds, upto, stretches = 0.0, None, 0
    for a, b, _ in sorted(gaps, key=lambda g: g[0]):
        if upto is None or a > upto:  # starts after the stretch so far: a new one
            stretches += 1
            upto = a
        if b > upto:
            seconds += (b - upto).total_seconds()
            upto = b
    hours = seconds / 3600
    if hours < GAP_HOURS_LEAST:  # one decimal would print "0.0 hours" for gaps that are there
        return (translate(lang, "rpt_caveat_gaps_brief", {"n": str(stretches), "least": f"{GAP_HOURS_LEAST:.1f}"}),)
    return (translate(lang, "rpt_caveat_gaps", {"n": str(stretches), "hours": f"{hours:.1f}"}),)


def caveats_in_order(chosen: Sequence[str] = (), *, gaps: Sequence[str] = (), undecided: Sequence[str] = (),
                     archive: Sequence[str] = (), rollup: Sequence[str] = ()) -> tuple[str, ...]:
    """The sentences under a report's conclusion, the one place that picks them: at most CAVEATS_MAX, in the order
    a reader needs them — time that was not collected (gap_caveats), flows without a decision
    (flowsections.undecided_caveat), days the archive lacks (archive_caveat). A sentence that does not fit is still
    said elsewhere: the gaps and the archive's days in the data notes, the undecided flows in their chapter.
    `chosen`: what an earlier call picked — a builder passes its gaps and undecided flows; the generator, which
    alone knows what the archive lacked, passes the builder's caveats and the archive's sentence.
    `rollup` (rollup_caveat) comes first: the PCE kept the period by the week, so every traffic number on the page
    counts whole weeks, and may be larger than in a report of the same period made earlier (6.18.3)."""
    return tuple([*rollup, *chosen, *gaps, *undecided, *archive][:CAVEATS_MAX])


def rollup_caveat(lang: Language, longest_days: int) -> tuple[str, ...]:
    """One sentence when the traffic read is kept in records longer than LONG_RECORD_DAYS (the data notes say the
    same: rpt_quality_ondemand_long_records); nothing otherwise."""
    return ((translate(lang, "rpt_caveat_long_records", {"n": str(longest_days)}),)
            if longest_days > LONG_RECORD_DAYS else ())


def archive_caveat(res: archive_read.ArchiveResult, lang: Language) -> tuple[str, ...]:
    """One sentence when some days of the period are in no archive file (a day lacking for flows and for events is
    one day); nothing when the archive supplied them all."""
    days = {day for missing in res.missing_days.values() for day in missing}
    if days or res.unreadable or res.unread_from is not None:
        _PART_MISSING.set(True)
    if res.unread_from is not None:  # read oldest first: the end of the period is what is missing
        _PERIOD_CUT.set(True)
    return (translate(lang, "rpt_caveat_archive_missing", {"n": str(len(days))}),) if days else ()


def coverage_text(ctx: AppContext, start: datetime, end: datetime, lang: Language, *, now: datetime,
                  tz: tzinfo | None, flows: bool = False, reads_log: bool = False) -> CoverageText:
    """What the report says about traffic in the period: the data-quality lines (whole period, or where it starts and
    every gap) and the one sentence for under the conclusion.
    flows: the report reads the flows table (kept flow_days), not the rollups (rollup_days).
    reads_log: a report reading the flows table also reads the new-connection log, kept longer and counted the old way
    before the first day judged again (method.before_rejudged)."""
    settings = ctx.settings.current()
    fdb = ctx.flows()
    retention = settings.collection.retention
    floor = ctx.traffic_floor(retention.flow_days if flows else retention.rollup_days, now)
    with fdb.connect() as conn:
        require_same_pce(conn, settings.pce)
        cov = store_coverage(conn, IngestSource.TRAFFIC, (start, end), floor=floor,
                             collected=ctx.ondemand or collects(settings, IngestSource.TRAFFIC))
        # the records still kept: a period reaching past the flow retention is counted from where they start
        kept = max(start, ctx.traffic_floor(retention.flow_days, now))
        acc = echo_store.accounting(conn, kept, end) if kept < end else None
        ch = echo_store.counting_change(conn)
        waiting = echo_store.unjudged_days(conn, method.previous_start(start, end), end)
        history = echo_store.history_days(conn)

    def tr(key: str, **params: object) -> str:
        return translate(lang, key, {k: str(v) for k, v in params.items()})

    lines = []
    if settings.collection.mode is CollectionMode.ALERT and not ctx.ondemand:
        lines.append(tr("rpt_quality_alert_mode", days=settings.collection.retention.flow_days))
    # How the records were counted: where each went, and when the rules changed if the period or the one before it
    # began before that (a report made then said other numbers).
    old_days = method.old_days_lines(ch, lang) \
        if ch is not None and (not flows or reads_log) and method.before_rejudged(ch, start) \
        else None
    counting = (*(method.accounting_lines(acc, lang, kept_from=kept if kept > start else None, tz=tz)
                  if acc is not None else ()),
                *((method.changed_note(ch, lang, tz),)
                  if ch is not None and method.counted_before(ch, method.previous_start(start, end)) else ()),
                *((old_days[0],) if old_days else ()))
    rejudging = (*((old_days[1],) if old_days else ()), *((tr("rpt_caveat_rejudging", n=waiting),) if waiting else ()))
    # NetFlow's records in the period, told with too few days of ports: some echoes are still counted
    if acc is not None and (acc.copies or acc.echoes or acc.counted_ingested) and history < HISTORY_DAYS:
        counting = (*counting, tr("rpt_quality_short_history", n=history, days=HISTORY_DAYS))
        rejudging = (*rejudging, tr("rpt_caveat_short_history", n=history))
    if not cov.gaps:
        lines.append(tr("rpt_quality_traffic_whole"))
        return CoverageText(lines=(*lines, *counting), caveats=rejudging[:CAVEATS_MAX])
    for a, b, reason in cov.gaps[:MAX_GAP_LINES]:
        lines.append(tr("rpt_quality_gap", start=fmt_time(a.isoformat(), tz), end=fmt_time(b.isoformat(), tz),
                        reason=tr(GAP_REASON_KEYS.get(reason, "rpt_gap_reason_ingest_failed"))))
    if len(cov.gaps) > MAX_GAP_LINES:
        lines.append(tr("rpt_quality_gaps_more", n=len(cov.gaps) - MAX_GAP_LINES))
    return CoverageText(lines=(*lines, *counting), caveats=(*gap_caveats(cov.gaps, lang), *rejudging)[:CAVEATS_MAX])


def coverage_note(ctx: AppContext, start: datetime, end: datetime, lang: Language, *, now: datetime,
                  tz: tzinfo | None, flows: bool = False) -> tuple[str, ...]:
    """coverage_text's data-quality lines alone."""
    return coverage_text(ctx, start, end, lang, now=now, tz=tz, flows=flows).lines
