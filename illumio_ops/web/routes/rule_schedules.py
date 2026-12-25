"""Rule scheduling (UI redesign spec §4.5): the schedules of the current PCE with their state, the targets to pick from,
and create / change / pause / resume / delete. Writes need the optional write key; a refusal from the PCE is answered
with its status and words."""
from __future__ import annotations

from datetime import UTC, datetime

from flask import Blueprint, request
from flask_login import current_user
from pydantic import BaseModel, Field

from illumio_ops.domain.rule_schedule import Expiry, local_instant
from illumio_ops.pce.client import (
    PceBudgetExhausted,
    PceNotConfigured,
    PceTransportError,
)
from illumio_ops.pce.collections import PceCollectionIncomplete
from illumio_ops.services import rule_schedule_targets as targets
from illumio_ops.services import rule_schedules as rs
from illumio_ops.services import rulesets
from illumio_ops.services.rule_schedule_targets import TargetSearch
from illumio_ops.services.rule_schedules import (
    CheckResult,
    DeleteResult,
    PlanField,
    RunView,
    ScheduleOverview,
    ScheduleView,
    WeekRow,
)
from illumio_ops.web.auth import get_ctx, resolve_display_zone
from illumio_ops.web.contract import (
    ApiFailure,
    Empty,
    api_route,
    operation,
    pce_failure,
)


class RuleSchedulesView(BaseModel):
    overview: ScheduleOverview
    items: list[ScheduleView]
    week: list[WeekRow]  # this week's windows, in week_zone
    week_zone: str       # the display zone, named as the page names it (an offset as UTC+08:00)
    read_at: datetime


_LOCAL = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$"


class ScheduleCreate(BaseModel):
    href: str = Field(pattern=r"^/orgs/\d+/sec_policy/(active|draft)/rule_sets/\d+(/(sec_rules|deny_rules)/\d+)?$")
    plan: PlanField
    name: str = Field(min_length=1, max_length=200)
    ruleset_name: str = Field(max_length=200)
    summary: str = Field(max_length=1000)
    pce_url: str = Field(max_length=500)  # the PCE the target was found on (TargetSearch): another PCE is refused
    org_id: str = Field(max_length=50)
    provision: bool = False
    # an expiry as typed (YYYY-MM-DDTHH:MM in the plan's zone): read here in that zone, not taken from the browser
    expire_local: str | None = Field(default=None, pattern=_LOCAL)


class ScheduleEdit(BaseModel):
    plan: PlanField
    provision: bool
    revision: str = Field(min_length=1, max_length=64)  # the version the edit was made on (ScheduleView.revision)
    expire_local: str | None = Field(default=None, pattern=_LOCAL)


class RunList(BaseModel):
    items: list[RunView]


OP_LIST = operation("rule_schedules.list", "GET", "/api/rule-schedules", None, RuleSchedulesView)
OP_TARGETS = operation("rule_schedules.targets", "GET", "/api/rule-schedules/targets", None, TargetSearch)
OP_RUNS = operation("rule_schedules.runs", "GET", "/api/rule-schedules/runs", None, RunList)
OP_CREATE = operation("rule_schedules.create", "POST", "/api/rule-schedules", ScheduleCreate, ScheduleView)
OP_PAUSE = operation("rule_schedules.pause", "POST", "/api/rule-schedules/<int:schedule_id>/pause", Empty, ScheduleView)
OP_RESUME = operation("rule_schedules.resume", "POST", "/api/rule-schedules/<int:schedule_id>/resume", Empty,
                      ScheduleView)
OP_RULESETS = operation("rule_schedules.rulesets", "GET", "/api/rule-schedules/rulesets", None,
                        rulesets.RulesetBrowse)
OP_UPDATE = operation("rule_schedules.update", "PUT", "/api/rule-schedules/<int:schedule_id>", ScheduleEdit,
                      ScheduleView)
OP_CHECK = operation("rule_schedules.check", "POST", "/api/rule-schedules/<int:schedule_id>/check", Empty, CheckResult)
OP_DELETE = operation("rule_schedules.delete", "DELETE", "/api/rule-schedules/<int:schedule_id>", None, DeleteResult)

bp = Blueprint("rule_schedules", __name__)


def _mapped(exc: Exception) -> ApiFailure:
    if isinstance(exc, rs.NoWriteKey | PceNotConfigured):
        return ApiFailure(412, "no_write_key", "rs_err_no_write_key")
    if isinstance(exc, rs.DraftPending):
        return ApiFailure(409, "draft_pending", "rs_err_draft_pending")
    if isinstance(exc, rs.AlreadyScheduled):
        return ApiFailure(409, "already_scheduled", "rs_err_already_scheduled")
    if isinstance(exc, rs.ModeMixed):
        return ApiFailure(409, "mode_mixed", "rs_err_mode_mixed", params={"name": exc.name})
    if isinstance(exc, rs.NotProvisioned):
        return ApiFailure(409, "not_provisioned", "rs_err_not_provisioned")
    if isinstance(exc, rs.SchedulePaused):
        return ApiFailure(409, "paused", "rs_err_paused")
    if isinstance(exc, rs.PceSwitched):
        return ApiFailure(409, "pce_switched", "rs_err_pce_switched")
    if isinstance(exc, rs.Changed):
        return ApiFailure(409, "changed", "rs_err_changed")
    if isinstance(exc, rs.PceRefused):
        return ApiFailure(502, "pce_refused", "rs_err_pce_refused",
                          params={"status": str(exc.status or "—"), "detail": exc.detail})
    return ApiFailure(404, "not_found", "rs_err_not_found")


def _display_zone() -> str:
    """The display zone as the page names it beside a time (time.ts zoneName): an offset as UTC+08:00."""
    name = resolve_display_zone(get_ctx().settings.current().display)
    return f"UTC{name}" if name[:1] in "+-" else name


def _typed(plan: PlanField, typed: str | None) -> PlanField:
    """An expiry typed as a wall-clock time is the instant it is in the plan's own zone, as read here."""
    if not isinstance(plan, Expiry) or typed is None:
        return plan
    at = local_instant(typed, plan.timezone)
    if at is None:
        raise ApiFailure(400, "time_skipped", "rs_err_time_skipped", field="expire_at",
                         params={"at": typed.replace("T", " "), "zone": plan.timezone})
    return plan.model_copy(update={"expire_at": at})


@api_route(bp, OP_LIST)
def list_schedules() -> RuleSchedulesView:
    at = datetime.now(UTC)
    overview, items = rs.schedules(get_ctx(), now=at)
    zone = _display_zone()
    return RuleSchedulesView(overview=overview, items=items, week=rs.week(items, zone, now=at), week_zone=zone,
                             read_at=at)


@api_route(bp, OP_TARGETS)
def search_targets() -> TargetSearch:
    q = request.args.get("q", "")
    if len(q) > 200:
        raise ApiFailure(400, "invalid_input", "err_invalid_input", field="q")
    try:
        return targets.search(get_ctx(), q)
    except PceNotConfigured:
        raise ApiFailure(409, "pce_not_configured", "err_pce_not_configured") from None


@api_route(bp, OP_RULESETS)
def browse_rulesets() -> rulesets.RulesetBrowse:
    """Read-only: the PCE's active rule sets and their rules (5.x #/policy/rulesets)."""
    q = request.args.get("q", "")
    if len(q) > 200:
        raise ApiFailure(400, "invalid_input", "err_invalid_input", field="q")
    try:
        return rulesets.browse(get_ctx(), q)
    except PceNotConfigured:
        raise ApiFailure(409, "pce_not_configured", "err_pce_not_configured") from None
    except (PceCollectionIncomplete, PceTransportError, PceBudgetExhausted) as exc:
        raise pce_failure(exc, "pce_read_failed", "rs_err_rulesets_read") from None


@api_route(bp, OP_RUNS)
def list_runs() -> RunList:
    raw = request.args.get("schedule_id")
    return RunList(items=rs.runs(get_ctx(), schedule_id=int(raw) if raw and raw.isdigit() else None))


@api_route(bp, OP_CREATE)
def create(body: ScheduleCreate) -> ScheduleView:
    try:
        return rs.create(get_ctx(), href=body.href, plan=_typed(body.plan, body.expire_local), name=body.name,
                         ruleset_name=body.ruleset_name,
                         summary=body.summary, by=str(current_user.get_id()), pce=(body.pce_url, body.org_id),
                         provision=body.provision)
    except (rs.NoWriteKey, PceNotConfigured, rs.DraftPending, rs.AlreadyScheduled, rs.NotProvisioned,
            rs.PceRefused, rs.PceSwitched, rs.ModeMixed) as exc:
        raise _mapped(exc) from None


@api_route(bp, OP_UPDATE)
def update(body: ScheduleEdit, schedule_id: int) -> ScheduleView:
    """Write the new note using the selected schedule mode before saving the plan."""
    try:
        return rs.update(get_ctx(), schedule_id, _typed(body.plan, body.expire_local), provision=body.provision,
                         revision=body.revision)
    except (LookupError, rs.NoWriteKey, PceNotConfigured, rs.DraftPending, rs.PceRefused, rs.PceSwitched,
            rs.ModeMixed, rs.Changed) as exc:
        raise _mapped(exc) from None


@api_route(bp, OP_CHECK)
def check(body: Empty, schedule_id: int) -> CheckResult:
    try:
        return rs.check_now(get_ctx(), schedule_id)
    except (LookupError, rs.NoWriteKey, PceNotConfigured, rs.SchedulePaused) as exc:
        raise _mapped(exc) from None


@api_route(bp, OP_PAUSE)
def pause(body: Empty, schedule_id: int) -> ScheduleView:
    try:
        return rs.set_paused(get_ctx(), schedule_id, True)
    except LookupError as exc:
        raise _mapped(exc) from None


@api_route(bp, OP_RESUME)
def resume(body: Empty, schedule_id: int) -> ScheduleView:
    try:
        return rs.set_paused(get_ctx(), schedule_id, False)
    except LookupError as exc:
        raise _mapped(exc) from None


@api_route(bp, OP_DELETE)
def delete(schedule_id: int) -> DeleteResult:
    """?revision=: the version the deletion was confirmed on (whether the cleared note is provisioned is its mode)."""
    revision = request.args.get("revision", "")
    if not revision or len(revision) > 64:
        raise ApiFailure(400, "invalid_input", "err_invalid_input", field="revision")
    try:
        return rs.delete(get_ctx(), schedule_id, by=str(current_user.get_id()), revision=revision)
    except (LookupError, rs.Changed) as exc:
        raise _mapped(exc) from None
