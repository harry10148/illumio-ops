"""System › Operator log: who did what to this product. Read only: there is no operation that changes or deletes one."""
from __future__ import annotations

from typing import Literal

from flask import Blueprint, request
from pydantic import BaseModel, Field, ValidationError

from illumio_ops.services import operator_log
from illumio_ops.services.operator_log import OperatorLog
from illumio_ops.web.auth import get_ctx
from illumio_ops.web.contract import ApiFailure, api_route, operation

Group = Literal["sign_in", "alerts", "pce_writes", "reports", "siem", "system"]


class OperationsQuery(BaseModel):
    days: int = Field(default=30, ge=1, le=400)
    group: Group | None = None
    problems: bool = False  # only what was refused or failed
    text: str | None = Field(default=None, max_length=200)
    page: int = Field(default=1, ge=1, le=100_000)
    page_size: int = Field(default=50, ge=1, le=200)


OP_LIST = operation("system.operations.list", "GET", "/api/system/operations", None, OperatorLog)

bp = Blueprint("system_operations", __name__)


@api_route(bp, OP_LIST)
def list_operations() -> OperatorLog:
    try:
        q = OperationsQuery.model_validate(request.args.to_dict())
    except ValidationError:
        raise ApiFailure(400, "invalid_input", "err_invalid_input") from None
    return operator_log.query(get_ctx(), days=q.days, group=q.group, problems=q.problems, text=q.text or None, page=q.page,
                              page_size=q.page_size)
