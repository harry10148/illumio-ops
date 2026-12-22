"""System › Data collection (settings, status, backfill) and System › Logs."""
from __future__ import annotations

import threading
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal

from flask import Blueprint
from pydantic import BaseModel, Field

from illumio_ops.domain.values import IngestSource
from illumio_ops.jobs.scheduler import apply_schedule, instrument, run_steps
from illumio_ops.services import data_status, logs
from illumio_ops.services.alerts.retention import run_alert_retention
from illumio_ops.services.collect import backfill
from illumio_ops.services.collect.guard import BindingMismatch
from illumio_ops.services.collect.mode import backfill_sources, in_mode
from illumio_ops.services.collect.reset import clear_collected
from illumio_ops.services.collect.retention import run_retention
from illumio_ops.services.collect.status import CollectionStatus, collection_status
from illumio_ops.services.data_status import DataStatus
from illumio_ops.services.reports.retention import run_report_retention
from illumio_ops.settings.schema import CollectionSettings, Settings
from illumio_ops.store.flowdb.db import FlowDbBusy
from illumio_ops.web.auth import get_ctx
from illumio_ops.web.contract import ApiFailure, Empty, api_route, operation


class CollectionView(BaseModel):
    revision: int
    settings: CollectionSettings
    # How long everything is kept is set on one page (2026-12-23: it was on three).
    alert_retention_days: int
    report_retention_days: int


class CollectionUpdate(BaseModel):
    revision: int
    settings: CollectionSettings
    alert_retention_days: int = Field(ge=0, le=3650)  # 0 = forever
    report_retention_days: int = Field(ge=1, le=3650)


BackfillSources = Literal["both", "events", "traffic"]


class BackfillRequest(BaseModel):
    start: date
    end: date  # inclusive
    # 5.x backfilled either source per request; "both" reads what the collection mode collects (events only in
    # lightweight mode).
    sources: BackfillSources = "both"


class BackfillAccepted(BaseModel):
    start: datetime
    end: datetime


class RetentionQueued(BaseModel):
    queued: bool


CLEAR_WORD = "CLEAR"  # typed to confirm (5.x `cache flush --confirm`); the same in every language


class ClearRequest(BaseModel):
    confirm: str = Field(max_length=100)


class CollectedCleared(BaseModel):
    cleared: list[str]
    archive_moved_to: str | None  # folder under data/archive the archive files were moved to


class LogQuery(BaseModel):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] | None = None
    module: str | None = Field(default=None, max_length=200)
    contains: str | None = Field(default=None, max_length=200)
    limit: int = Field(default=200, ge=1, le=1000)


class LogLine(BaseModel):
    ts: str
    level: str
    module: str
    message: str


class LogLines(BaseModel):
    lines: list[LogLine]
    truncated: bool


OP_GET = operation("system.collection.get", "GET", "/api/system/collection", None, CollectionView)
OP_UPDATE = operation("system.collection.update", "PUT", "/api/system/collection", CollectionUpdate, CollectionView)
OP_DATA = operation("system.collection.data", "GET", "/api/system/collection/data", None, DataStatus)
OP_STATUS = operation("system.collection.status", "GET", "/api/system/collection/status", None, CollectionStatus)
OP_BACKFILL = operation("system.collection.backfill", "POST", "/api/system/collection/backfill", BackfillRequest,
                        BackfillAccepted)
OP_RETENTION = operation("system.collection.retention_run", "POST", "/api/system/collection/retention/run", Empty,
                         RetentionQueued)
OP_CLEAR = operation("system.collection.clear", "POST", "/api/system/collection/clear", ClearRequest, CollectedCleared)
OP_LOGS = operation("system.logs.query", "POST", "/api/system/logs/query", LogQuery, LogLines)

bp = Blueprint("system_collection", __name__)


def _view() -> CollectionView:
    s = get_ctx().settings.current()
    return CollectionView(revision=s.revision, settings=s.collection, alert_retention_days=s.alerts.retention_days,
                          report_retention_days=s.reports.retention_days)


@api_route(bp, OP_GET)
def get_collection() -> CollectionView:
    return _view()


@api_route(bp, OP_UPDATE)
def update_collection(body: CollectionUpdate) -> CollectionView:
    ctx = get_ctx()

    def mutate(d: dict[str, Any]) -> None:
        d["collection"] = body.settings.model_dump(mode="json")
        d["alerts"]["retention_days"] = body.alert_retention_days
        d["reports"]["retention_days"] = body.report_retention_days

    new = ctx.settings.update(body.revision, mutate)
    if ctx.scheduler is not None:
        apply_schedule(ctx.scheduler, new)
    if ctx.rate_limiter is not None:
        ctx.rate_limiter.set_rate(new.collection.rate_limit_per_minute)
    return _view()


@api_route(bp, OP_STATUS)
def status() -> CollectionStatus:
    return collection_status(get_ctx())


def _backfill_reads(settings: Settings, wanted: BackfillSources) -> tuple[IngestSource, ...]:
    if wanted == "both":
        return backfill_sources(settings, manual=True)
    if wanted == "traffic":
        if not in_mode(settings, IngestSource.TRAFFIC):
            raise ApiFailure(400, "backfill_source_not_collected", "err_backfill_traffic_not_collected",
                             field="sources")
        return (IngestSource.TRAFFIC,)
    return (IngestSource.EVENTS,)


@api_route(bp, OP_BACKFILL)
def start_backfill(body: BackfillRequest) -> BackfillAccepted:
    ctx = get_ctx()
    now = datetime.now(UTC).replace(microsecond=0)
    today = now.date()
    if body.start > body.end or body.end > today:
        raise ApiFailure(400, "backfill_range_invalid", "err_backfill_range_invalid", field="start")
    settings = ctx.settings.current()
    reads = _backfill_reads(settings, body.sources)
    keep = settings.collection.retention
    # Kept as the limit: a day older than retention keeps would be deleted by the next retention run (the refusal
    # says so, with the earliest day that can be read).
    days = keep.flow_days if IngestSource.TRAFFIC in reads else keep.event_days
    earliest = today - timedelta(days=days)
    if body.start < earliest:
        raise ApiFailure(400, "backfill_beyond_retention", "err_backfill_beyond_retention", field="start",
                         params={"days": str(days), "earliest": earliest.isoformat()})
    if backfill.BACKFILL_LOCK.locked():
        raise ApiFailure(409, "backfill_running", "err_backfill_running")
    start = datetime.combine(body.start, time.min, tzinfo=UTC)
    end = min(datetime.combine(body.end + timedelta(days=1), time.min, tzinfo=UTC), now)

    def job() -> None:
        backfill.run_backfill(ctx, start=start, end=end, sources=reads)

    if ctx.scheduler is not None:
        ctx.scheduler.add_job(instrument("collect_backfill_manual", job, ctx), "date", run_date=now,
                              id="collect_backfill_manual", replace_existing=True)
    else:  # not serving (tests, tools): run beside the request
        threading.Thread(target=job, daemon=True, name="backfill").start()
    return BackfillAccepted(start=start, end=end)


# everything the page says how long to keep: collected data, alert records, reports
RETENTION_JOBS = ("collect_retention", "alerts_retention", "reports_retention")


@api_route(bp, OP_RETENTION)
def run_retention_now(body: Empty) -> RetentionQueued:
    """5.x POST /retention/run: the daily retention jobs run now (job health records them like any run); the collected
    data's waits for a running backfill, as it always does."""
    ctx = get_ctx()
    if ctx.scheduler is not None:
        for job in RETENTION_JOBS:
            if ctx.scheduler.get_job(job) is not None:
                ctx.scheduler.modify_job(job, next_run_time=datetime.now(UTC))
    else:  # not serving (tests, tools): run beside the request
        threading.Thread(target=lambda: run_steps(lambda: run_retention(ctx), lambda: run_alert_retention(ctx),
                                                  lambda: run_report_retention(ctx)),
                         daemon=True, name="retention").start()
    return RetentionQueued(queued=True)


@api_route(bp, OP_CLEAR)
def clear_collected_data(body: ClearRequest) -> CollectedCleared:
    if body.confirm.strip() != CLEAR_WORD:
        raise ApiFailure(400, "confirm_mismatch", "err_clear_confirm_mismatch", field="confirm",
                         params={"word": CLEAR_WORD})
    try:
        report = clear_collected(get_ctx())
    except FlowDbBusy:
        raise ApiFailure(503, "store_busy", "err_clear_store_busy") from None
    return CollectedCleared(cleared=report.cleared, archive_moved_to=report.archive_moved_to)


@api_route(bp, OP_LOGS)
def query_logs(body: LogQuery) -> LogLines:
    entries, truncated = logs.tail(get_ctx().paths.logs_dir, level=body.level, module=body.module,
                                   contains=body.contains, limit=body.limit)
    # Loguru writes wall time in the server's local zone. Attach that zone's offset so the console
    # can render the same instant in its configured display zone, even when viewed remotely.
    lines = [LogLine(ts=datetime.strptime(e.ts, "%Y-%m-%d %H:%M:%S.%f").astimezone().isoformat(),
                     level=e.level, module=e.module, message=e.message) for e in entries]
    return LogLines(lines=lines,
                    truncated=truncated)


@api_route(bp, OP_DATA)
def data_view() -> DataStatus:
    try:
        return data_status.status(get_ctx())
    except BindingMismatch:
        raise ApiFailure(409, "pce_switched", "wb_pce_switched") from None
