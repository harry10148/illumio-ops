"""The frame around every page: mode, collection state, unprocessed alerts (UI redesign spec §3)."""
from __future__ import annotations

from flask import Blueprint

from illumio_ops.services import shell
from illumio_ops.services.shell import ShellStatus
from illumio_ops.web import sessions
from illumio_ops.web.auth import get_ctx
from illumio_ops.web.contract import api_route, operation


class ShellView(ShellStatus):
    signs_out_in_seconds: int  # how long this sign-in lasts if nobody uses the page
    signs_out_for: sessions.EndReason


OP_STATUS = operation("shell.status", "GET", "/api/shell/status", None, ShellView)

bp = Blueprint("shell", __name__)


@api_route(bp, OP_STATUS)
def shell_status() -> ShellView:
    ctx = get_ctx()
    seconds, why = sessions.left(ctx.settings.current().web)
    return ShellView(**shell.status(ctx).model_dump(), signs_out_in_seconds=seconds, signs_out_for=why)
