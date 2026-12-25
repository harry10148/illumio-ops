"""System › Background jobs, diagnostics, and the focus list the detection page shows."""
from __future__ import annotations

from datetime import UTC, datetime

from flask import Blueprint, Response, request
from flask_login import current_user
from pydantic import BaseModel

from illumio_ops.jobs.scheduler import job_intervals
from illumio_ops.services import diagnostics, home
from illumio_ops.services.collect.guard import BindingMismatch
from illumio_ops.services.home import AttentionCounts, FocusView
from illumio_ops.store.job_health import list_health
from illumio_ops.web.auth import get_ctx
from illumio_ops.web.contract import ApiFailure, api_route, operation
from illumio_ops.web.errors import api_error


class JobView(BaseModel):
    job_id: str
    interval_seconds: int | None
    last_started_at: datetime | None
    last_finished_at: datetime | None
    last_ok: bool | None
    last_error: str | None
    runs: int
    failures: int                     # of `runs`, since the install
    last_failed_at: datetime | None   # None beside failures: they were before 6.30.0 kept the time
    last_failure: str | None


class JobList(BaseModel):
    jobs: list[JobView]


OP_JOBS = operation("system.jobs.list", "GET", "/api/system/jobs", None, JobList)
OP_FOCUS = operation("home.focus", "GET", "/api/home/focus", None, FocusView)
OP_ATTENTION = operation("home.attention", "GET", "/api/home/attention", None, AttentionCounts)

bp = Blueprint("system_jobs", __name__)


@api_route(bp, OP_JOBS)
def list_jobs() -> JobList:
    ctx = get_ctx()
    intervals = job_intervals(ctx.settings.current())
    with ctx.db() as conn:
        health = {h.job_id: h for h in list_health(conn)}
    out = []
    for job_id in sorted(set(intervals) | set(health)):
        h = health.get(job_id)
        out.append(JobView(
            job_id=job_id,
            interval_seconds=intervals.get(job_id),
            last_started_at=h.last_started_at if h else None,
            last_finished_at=h.last_finished_at if h else None,
            last_ok=h.last_ok if h else None,
            last_error=h.last_error if h else None,
            runs=h.runs if h else 0,
            failures=h.failures if h else 0,
            last_failed_at=h.last_failed_at if h else None,
            last_failure=h.last_failure if h else None,
        ))
    return JobList(jobs=out)


@api_route(bp, OP_FOCUS)
def home_focus() -> FocusView:
    try:
        return home.focus_view(get_ctx())
    except BindingMismatch:
        raise ApiFailure(409, "pce_switched", "wb_pce_switched") from None


@api_route(bp, OP_ATTENTION)
def home_attention() -> AttentionCounts:
    try:
        return home.attention_counts(get_ctx())
    except BindingMismatch:
        raise ApiFailure(409, "pce_switched", "wb_pce_switched") from None


@bp.get("/system/diagnostics/export")
def export_diagnostics() -> Response | tuple[Response, int]:
    ctx = get_ctx()
    if not current_user.is_authenticated:
        return api_error(401, "auth_required", "err_auth_required")
    if ctx.settings.current().web.must_change_password:
        return api_error(423, "password_change_required", "err_password_change_required")
    now = datetime.now(UTC)
    try:
        data = diagnostics.build(ctx, keep_names=request.args.get("keep_names") == "1", now=now)
    except diagnostics.SecretFound as exc:
        return api_error(500, "diagnostics_failed", "diag_blocked", params={"file": str(exc)})
    resp = Response(data, mimetype="application/zip")
    name = f"illumio-ops-diagnostics-{now:%Y%m%dT%H%M%SZ}.zip"
    resp.headers["Content-Disposition"] = f'attachment; filename="{name}"'
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "no-store"
    return resp
