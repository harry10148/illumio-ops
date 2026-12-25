"""Alert rules and notifications › Maintenance windows: the times alerts are recorded and not sent."""
from __future__ import annotations

from flask import Blueprint
from flask_login import current_user
from pydantic import AwareDatetime, BaseModel, Field

from illumio_ops.services.alerts import pauses
from illumio_ops.services.alerts.pauses import NOTE_MAX, PauseRefused, PausesView
from illumio_ops.web.auth import get_ctx
from illumio_ops.web.contract import ApiFailure, Empty, api_route, operation


class PauseWrite(BaseModel):
    starts_at: AwareDatetime | None  # None: now
    ends_at: AwareDatetime
    note: str = Field(max_length=NOTE_MAX)
    keep_critical: bool


class PauseChange(PauseWrite):
    version: int  # the one the edit was made on (PauseView.version)


OP_LIST = operation("alert_pauses.list", "GET", "/api/alert-pauses", None, PausesView)
OP_CREATE = operation("alert_pauses.create", "POST", "/api/alert-pauses", PauseWrite, PausesView)
OP_UPDATE = operation("alert_pauses.update", "PUT", "/api/alert-pauses/<int:pause_id>", PauseChange, PausesView)
OP_END = operation("alert_pauses.end", "POST", "/api/alert-pauses/<int:pause_id>/end", Empty, PausesView)

bp = Blueprint("alert_pauses", __name__)


def _refused(exc: Exception) -> ApiFailure:
    if isinstance(exc, PauseRefused):
        return ApiFailure(400 if exc.field else 409, exc.reason, exc.message_key, field=exc.field)
    return ApiFailure(404, "not_found", "pause_err_not_found")


@api_route(bp, OP_LIST)
def list_pauses() -> PausesView:
    return pauses.pauses(get_ctx())


@api_route(bp, OP_CREATE)
def create_pause(body: PauseWrite) -> PausesView:
    try:
        pauses.create(get_ctx(), starts_at=body.starts_at, ends_at=body.ends_at, note=body.note,
                      keep_critical=body.keep_critical, by=str(current_user.get_id()))
    except PauseRefused as exc:
        raise _refused(exc) from None
    return pauses.pauses(get_ctx())


@api_route(bp, OP_UPDATE)
def update_pause(body: PauseChange, pause_id: int) -> PausesView:
    try:
        pauses.change(get_ctx(), pause_id, starts_at=body.starts_at, ends_at=body.ends_at, note=body.note,
                      keep_critical=body.keep_critical, version=body.version)
    except (PauseRefused, LookupError) as exc:
        raise _refused(exc) from None
    return pauses.pauses(get_ctx())


@api_route(bp, OP_END)
def end_pause(body: Empty, pause_id: int) -> PausesView:
    """End the one that runs (what it held is said within a minute), or take away one that has not begun."""
    try:
        pauses.end(get_ctx(), pause_id, by=str(current_user.get_id()))
    except (PauseRefused, LookupError) as exc:
        raise _refused(exc) from None
    return pauses.pauses(get_ctx())
