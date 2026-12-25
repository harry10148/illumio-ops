"""Investigate › Workbench (spec §6.5.3, P6a): run a segment, one dimension's top values, an alert's evidence as the
starting conditions, and what the panel offers."""
from __future__ import annotations

from collections.abc import Callable

from flask import Blueprint, request
from flask_login import current_user
from pydantic import BaseModel, Field, ValidationError

from illumio_ops.domain.values import SegmentDimension
from illumio_ops.pce.async_query import PceQueryError
from illumio_ops.pce.client import PceBudgetExhausted, PceTransportError
from illumio_ops.pce.collections import PceCollectionIncomplete
from illumio_ops.services import workbench, workbench_store
from illumio_ops.services.collect.guard import BindingMismatch
from illumio_ops.services.ondemand import OnDemandFailed, Superseded
from illumio_ops.services.workbench import (
    DimensionTop,
    PredictedView,
    WorkbenchMeta,
    WorkbenchRequest,
    WorkbenchResult,
)
from illumio_ops.store.flowdb.db import StaleGeneration
from illumio_ops.web.auth import get_ctx
from illumio_ops.web.contract import ApiFailure, api_route, operation, pce_failure


class WorkbenchRun(BaseModel):
    request: WorkbenchRequest


class WorkbenchDimension(BaseModel):
    request: WorkbenchRequest
    dimension: SegmentDimension
    label_key: str | None = Field(default=None, min_length=1, max_length=64)


class WorkbenchStart(BaseModel):
    request: WorkbenchRequest
    alert_id: int


OP_META = operation("workbench.meta", "GET", "/api/workbench/meta", None, WorkbenchMeta)
OP_RUN = operation("workbench.run", "POST", "/api/workbench/run", WorkbenchRun, WorkbenchResult)
OP_DIMENSION = operation("workbench.dimension", "POST", "/api/workbench/dimension", WorkbenchDimension, DimensionTop)
OP_PREDICTED = operation("workbench.predicted", "POST", "/api/workbench/predicted", WorkbenchRun, PredictedView)
OP_FROM_ALERT = operation("workbench.from_alert", "GET", "/api/workbench/from-alert/<int:alert_id>", None,
                          WorkbenchStart)

bp = Blueprint("workbench", __name__)


TAB_HEADER = "X-Illumio-Ops-Tab"
TAB_MAX = 64


def _wanted(req: object) -> Callable[[], bool]:
    """This query becomes the latest of the browser tab it came from: a pull of a period the tab no longer asks for
    is stopped (workbench_store.asked). A request naming no tab (a script) is always wanted."""
    tab = request.headers.get(TAB_HEADER, "")
    start, end = getattr(req, "start", None), getattr(req, "end", None)
    if not tab or len(tab) > TAB_MAX or start is None or end is None:
        return lambda: True
    return workbench_store.asked((str(current_user.get_id()), tab), start, end)


def _invalid(exc: Exception) -> ApiFailure:
    # never echo input; the request shape was valid, the combination is not (e.g. a dimension of the other source)
    return ApiFailure(400, "invalid_input", "err_invalid_input", field=type(exc).__name__)


@api_route(bp, OP_META)
def meta() -> WorkbenchMeta:
    return workbench.meta(get_ctx())


@api_route(bp, OP_RUN)
def run(body: WorkbenchRun) -> WorkbenchResult:
    try:
        return workbench.run(get_ctx(), body.request, wanted=_wanted(body.request))
    except Superseded:
        raise ApiFailure(409, "superseded", "wb_superseded") from None
    except (StaleGeneration, BindingMismatch):
        raise ApiFailure(409, "pce_switched", "wb_pce_switched") from None
    except (ValidationError, ValueError) as exc:
        raise _invalid(exc) from None
    except OnDemandFailed as exc:
        raise pce_failure(exc, "pull_failed", "wb_pull_failed") from None


@api_route(bp, OP_DIMENSION)
def dimension(body: WorkbenchDimension) -> DimensionTop:
    try:
        return workbench.dimension(get_ctx(), body.request, body.dimension, label_key=body.label_key,
                                   wanted=_wanted(body.request))
    except Superseded:
        raise ApiFailure(409, "superseded", "wb_superseded") from None
    except (StaleGeneration, BindingMismatch):
        raise ApiFailure(409, "pce_switched", "wb_pce_switched") from None
    except OnDemandFailed as exc:
        raise pce_failure(exc, "pull_failed", "wb_pull_failed") from None
    except (ValidationError, ValueError) as exc:
        raise _invalid(exc) from None


@api_route(bp, OP_FROM_ALERT)
def from_alert(alert_id: int) -> WorkbenchStart:
    req = workbench.from_alert(get_ctx(), alert_id)
    if req is None:
        raise ApiFailure(404, "not_found", "err_not_found")
    return WorkbenchStart(request=req, alert_id=alert_id)


@api_route(bp, OP_PREDICTED)
def predicted(body: WorkbenchRun) -> PredictedView:
    try:
        return workbench.predicted(get_ctx(), body.request)
    except (StaleGeneration, BindingMismatch):
        raise ApiFailure(409, "pce_switched", "wb_pce_switched") from None
    except (PceQueryError, PceCollectionIncomplete, PceTransportError, PceBudgetExhausted) as exc:
        raise pce_failure(exc, "predicted_failed", "wb_predicted_failed") from None
    except (ValidationError, ValueError) as exc:
        raise _invalid(exc) from None
