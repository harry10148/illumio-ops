"""In-process scheduler. Every job runs through instrument(): its start, end and failure
land in job_health, and a failing job never takes the scheduler down with it."""
from __future__ import annotations

import traceback
from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler
from loguru import logger

from illumio_ops.domain.values import SystemCheck
from illumio_ops.pce.client import PceNotConfigured
from illumio_ops.services import certificates, operator_log, pce_health
from illumio_ops.services.alerts.dispatch import run_dispatch
from illumio_ops.services.alerts.evaluate import (
    evaluate_events,
    evaluate_lateral,
    evaluate_system,
    evaluate_traffic,
)
from illumio_ops.services.alerts.retention import run_alert_retention
from illumio_ops.services.analysis.detect import (
    clear_late_day,
    pending_late_days,
    queue_late_day,
    run_detection,
)
from illumio_ops.services.analysis.hourly import run_hourly_analysis
from illumio_ops.services.collect.archive import run_archive
from illumio_ops.services.collect.backfill import ensure_initial_backfill
from illumio_ops.services.collect.events import run_events_cycle
from illumio_ops.services.collect.inventory import run_inventory_cycle
from illumio_ops.services.collect.reread import ensure_daily_reread, last_reread_day
from illumio_ops.services.collect.reset import finish_pending_switch
from illumio_ops.services.collect.retention import run_retention
from illumio_ops.services.collect.traffic import run_traffic_cycle
from illumio_ops.services.context import AppContext
from illumio_ops.services.reports.generate import recover as recover_reports
from illumio_ops.services.reports.generate import run_queued
from illumio_ops.services.reports.retention import run_report_retention
from illumio_ops.services.reports.schedules import tick_schedules
from illumio_ops.services.rule_schedules import tick as rule_schedule_tick
from illumio_ops.services.siem.dispatch import run_siem
from illumio_ops.services.siem.dlq import run_dlq_retention
from illumio_ops.settings.schema import Settings
from illumio_ops.store.job_health import record_finish, record_start
from illumio_ops.tls import ensure_self_signed

PCE_PROBE_SECONDS = 300
TLS_RENEW_SECONDS = 86400
DAILY_SECONDS = 86400
# A daily job that failed tries again this soon: until 6.27.0 the next try was the next day, and the alert about a
# failing job (three in a row) came on the third.
DAILY_RETRY = timedelta(hours=1)
# How late a run may start before APScheduler skips it. Its default is one second, and 15 jobs share the first moment
# after a start: a daily one skipped then waited a day.
MISFIRE_GRACE_SECONDS = 3600
# Checks whether a first backfill (or an interrupted one) or the nightly re-read needs to run;
# cheap when nothing is due.
BACKFILL_CHECK_SECONDS = 600
# Moves committed flow-store pages from the WAL into the database outside the write lock (FlowDb).
FLOWS_CHECKPOINT_SECONDS = 60
# The exposure graph, ransomware overlay, tamper summary and focus list (services.analysis.hourly).
ANALYSIS_HOURLY_SECONDS = 3600
# The system checks (collection failing, data loss, failing jobs, disk) between collection cycles.
ALERTS_SYSTEM_SECONDS = 60
# Sends what is due; a slow channel holds up only this job, never a collector.
ALERTS_DISPATCH_SECONDS = 60
# Queued reports are picked up within this; one report per run, so a long one never piles up behind itself.
REPORTS_RUN_SECONDS = 30
# Rule schedules are checked every five minutes (5.x tick_rule_schedules); the first check a minute after start-up.
RULE_SCHEDULES_SECONDS = 300
RULE_SCHEDULES_FIRST_RUN_DELAY = timedelta(seconds=60)
# Collectors wait a little after start-up so the listener and the first probe come first.
COLLECTOR_FIRST_RUN_DELAY = timedelta(seconds=30)


def job_intervals(settings: Settings) -> dict[str, int]:
    """job id -> interval in seconds (the home page and the jobs page read this too)."""
    c = settings.collection
    return {
        "pce_probe": PCE_PROBE_SECONDS,
        "tls_renew_check": TLS_RENEW_SECONDS,
        "certificates_check": DAILY_SECONDS,
        "collect_traffic": c.traffic_interval_seconds,
        "collect_events": c.events_interval_seconds,
        "collect_inventory": c.inventory_interval_seconds,
        "collect_backfill": BACKFILL_CHECK_SECONDS,
        "collect_archive": DAILY_SECONDS,
        "collect_retention": DAILY_SECONDS,
        "flows_checkpoint": FLOWS_CHECKPOINT_SECONDS,
        "analysis_hourly": ANALYSIS_HOURLY_SECONDS,
        "alerts_system": ALERTS_SYSTEM_SECONDS,
        "alerts_retention": DAILY_SECONDS,
        "alerts_dispatch": ALERTS_DISPATCH_SECONDS,
        "reports_run": REPORTS_RUN_SECONDS,
        "reports_run_pce": REPORTS_RUN_SECONDS,
        "reports_retention": DAILY_SECONDS,
        "siem_dispatch": settings.siem.tick_seconds,
        "rule_schedules_tick": RULE_SCHEDULES_SECONDS,
    }


def instrument(job_id: str, fn: Callable[[], None], ctx: AppContext) -> Callable[[], None]:
    def keep(what: Callable[..., None], *args: Any) -> None:
        """Job health is about the job, not a condition of it: with a database that could not be written (a full disk, a
        lock) no job ran at all, the alerts among them, and nothing said so (6.28.0)."""
        try:
            with ctx.db() as conn:
                what(conn, job_id, *args)
        except Exception as exc:  # noqa: BLE001
            logger.error("job {}: its state could not be recorded: {}: {}", job_id, type(exc).__name__, exc)

    def run() -> None:
        keep(record_start, datetime.now(UTC))
        error: str | None = None
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - job boundary: record every failure, never propagate
            logger.error("job {} failed: {}", job_id, traceback.format_exc())
            error = f"{type(exc).__name__}: {exc}"[:500]
        keep(record_finish, datetime.now(UTC), error)
        if error is not None:
            _retry_sooner(ctx, job_id)

    run.__name__ = f"job_{job_id}"
    return run


def _retry_sooner(ctx: AppContext, job_id: str) -> None:
    job = ctx.scheduler.get_job(job_id) if ctx.scheduler is not None else None
    if job is not None and job.trigger.interval >= timedelta(seconds=DAILY_SECONDS):
        job.modify(next_run_time=datetime.now(UTC) + DAILY_RETRY)


def run_steps(*steps: Callable[[], object]) -> None:
    """Run every step even when one fails (a failed detection must not stop the alert evaluation after it);
    the job then fails with the first error, so job health records it."""
    first: Exception | None = None
    for step in steps:
        try:
            step()
        except Exception as exc:  # noqa: BLE001 - the remaining steps still run; the first error is raised below
            logger.error("job step {} failed: {}", getattr(step, "__name__", step), traceback.format_exc())
            first = first or exc
    if first is not None:
        raise first


def _probe_job(ctx: AppContext) -> Callable[[], None]:
    def probe() -> None:
        try:
            pce_health.run_probe(ctx)
        except PceNotConfigured:
            return  # nothing to check yet; not a failure
        evaluate_system(ctx, checks={SystemCheck.PCE_HEALTH})
    return probe


def _tls_renew_job(ctx: AppContext) -> Callable[[], None]:
    def renew() -> None:
        tls = ctx.settings.current().web.tls
        if tls.enabled and tls.mode == "self_signed" and tls.auto_renew:
            # A renewed certificate is used after the next restart (the listener keeps the
            # one it started with); the certificate page says so.
            ensure_self_signed(ctx.paths.tls_dir, tls)
    return renew


def _rule_schedules_job(ctx: AppContext) -> Callable[[], None]:
    def rule_schedules() -> None:
        rule_schedule_tick(ctx)
    return rule_schedules


def _collector_jobs(ctx: AppContext) -> dict[str, Callable[[], None]]:
    # Each collector first finishes a PCE switch whose clearing did not complete (services.collect.reset).
    def traffic() -> None:
        finish_pending_switch(ctx)
        run_traffic_cycle(ctx)
        # The detectors evaluate what the cycle just collected; the alert rules then see both.
        run_steps(lambda: run_detection(ctx), lambda: evaluate_traffic(ctx), lambda: evaluate_lateral(ctx))

    def events() -> None:
        finish_pending_switch(ctx)
        run_events_cycle(ctx)
        evaluate_events(ctx)

    def inventory() -> None:
        finish_pending_switch(ctx)
        run_inventory_cycle(ctx)

    def backfill() -> None:
        finish_pending_switch(ctx)
        ensure_initial_backfill(ctx)
        reread = ensure_daily_reread(ctx)
        day = last_reread_day(ctx) if reread is not None and reread.rows > 0 else None
        if day is not None:  # records found late are evaluated, marked late; owed until a pass succeeds
            queue_late_day(ctx, day)
        for owed in pending_late_days(ctx):
            start = datetime.combine(owed, time(0), UTC)
            run_detection(ctx, window=(start, start + timedelta(days=1)), late=True)
            clear_late_day(ctx, owed)
        evaluate_lateral(ctx)  # late detections alert too, marked late

    def archive() -> None:
        run_archive(ctx)

    def retention() -> None:
        # The SIEM DLQ (in the app database) goes too, whatever happened to the flow store's retention.
        run_steps(lambda: run_retention(ctx), lambda: run_dlq_retention(ctx))

    def checkpoint() -> None:
        ctx.flows().checkpoint()

    def hourly_analysis() -> None:
        run_hourly_analysis(ctx)

    def alerts_system() -> None:
        operator_log.say_suppressed(ctx)
        evaluate_system(ctx, checks=[c for c in SystemCheck if c is not SystemCheck.PCE_HEALTH])

    def certificates_check() -> None:
        certificates.run_check(ctx)

    def alerts_retention() -> None:
        run_steps(lambda: run_alert_retention(ctx), lambda: operator_log.run_retention(ctx))

    def alerts_dispatch() -> None:
        run_dispatch(ctx)

    # Two lanes, one report at a time each (services/reports/registry.py Lane). What a stopped service left
    # running is put right in build_scheduler, before either lane starts: a lane doing it would queue the other
    # lane's report in the making again.
    def reports_run() -> None:
        tick_schedules(ctx)
        run_queued(ctx, lane="local")

    def reports_run_pce() -> None:
        run_queued(ctx, lane="pce")

    def reports_retention() -> None:
        run_report_retention(ctx)

    def siem_dispatch() -> None:
        run_siem(ctx)

    # Archive runs before retention so that, with archiving on, expiring days are written first.
    return {"certificates_check": certificates_check, "collect_traffic": traffic, "collect_events": events, "collect_inventory": inventory,
            "collect_backfill": backfill, "collect_archive": archive, "collect_retention": retention,
            "flows_checkpoint": checkpoint, "analysis_hourly": hourly_analysis, "alerts_system": alerts_system,
            "alerts_retention": alerts_retention, "alerts_dispatch": alerts_dispatch,
            "reports_run": reports_run, "reports_run_pce": reports_run_pce, "reports_retention": reports_retention,
            "siem_dispatch": siem_dispatch}


def build_scheduler(ctx: AppContext) -> BackgroundScheduler:
    sched = BackgroundScheduler(timezone=UTC, job_defaults={"coalesce": True, "max_instances": 1})
    intervals = job_intervals(ctx.settings.current())
    recover_reports(ctx)  # once per start, before the report jobs exist
    # coalesce/max_instances are passed per job: job_defaults only apply once the
    # scheduler starts, and a job must never pile up behind a slow previous run.
    sched.add_job(instrument("pce_probe", _probe_job(ctx), ctx), "interval", id="pce_probe",
                  seconds=intervals["pce_probe"], next_run_time=datetime.now(UTC),
                  coalesce=True, max_instances=1, misfire_grace_time=MISFIRE_GRACE_SECONDS)
    sched.add_job(instrument("tls_renew_check", _tls_renew_job(ctx), ctx), "interval", id="tls_renew_check",
                  seconds=intervals["tls_renew_check"], coalesce=True, max_instances=1, misfire_grace_time=MISFIRE_GRACE_SECONDS)
    sched.add_job(instrument("rule_schedules_tick", _rule_schedules_job(ctx), ctx), "interval", id="rule_schedules_tick",
                  seconds=intervals["rule_schedules_tick"], next_run_time=datetime.now(UTC) + RULE_SCHEDULES_FIRST_RUN_DELAY,
                  coalesce=True, max_instances=1, misfire_grace_time=MISFIRE_GRACE_SECONDS)
    first = datetime.now(UTC) + COLLECTOR_FIRST_RUN_DELAY
    for job_id, fn in _collector_jobs(ctx).items():
        sched.add_job(instrument(job_id, fn, ctx), "interval", id=job_id, seconds=intervals[job_id],
                      next_run_time=first, coalesce=True, max_instances=1, misfire_grace_time=MISFIRE_GRACE_SECONDS)
    return sched


def apply_schedule(sched: BackgroundScheduler, settings: Settings) -> None:
    """Follow interval changes made in settings without restarting the service."""
    for job_id, seconds in job_intervals(settings).items():
        job = sched.get_job(job_id)
        if job is not None and job.trigger.interval.total_seconds() != seconds:
            sched.reschedule_job(job_id, trigger="interval", seconds=seconds)
