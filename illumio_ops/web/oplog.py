"""Records every state-changing API operation and every file taken out, in the operator log (services.operator_log):
two hooks around the whole request, so a refusal before the handler (a rate limit, a wrong value) is recorded as one,
and an operation added later cannot be left out."""
from __future__ import annotations

from flask import Flask, Response, g, request
from flask_login import current_user
from loguru import logger

from illumio_ops.services import operator_log
from illumio_ops.services.context import AppContext
from illumio_ops.services.operator_log import Change, Outcome
from illumio_ops.settings import watch
from illumio_ops.web.contract import op_id_for_endpoint

SIGN_IN = "auth.login"


def _action() -> str | None:
    op_id = op_id_for_endpoint(request.endpoint)
    if op_id is None:
        return operator_log.DOWNLOADS.get(request.endpoint or "") if request.method == "GET" else None
    return op_id if request.method != "GET" and op_id not in operator_log.READS else None


def _target() -> str | None:
    return ", ".join(f"{k}={v}" for k, v in (request.view_args or {}).items()) or None


def install(app: Flask, ctx: AppContext) -> None:
    @app.before_request
    def begin() -> None:
        g.op_action = _action()
        if g.op_action is not None:
            watch.start()
            # Who asked: read now, as a sign-out or a new user name changes it on the way.
            g.op_actor = str(current_user.get_id()) if current_user.is_authenticated else None

    @app.after_request
    def end(resp: Response) -> Response:
        try:
            return note(resp)
        except Exception as exc:  # noqa: BLE001 — what was asked for has been answered: its answer is not lost for this
            logger.error("operator log: {} from {} could not be recorded: {}", g.get("op_action"), request.remote_addr,
                         type(exc).__name__)
            return resp

    def note(resp: Response) -> Response:
        action, actor = g.get("op_action"), g.get("op_actor")
        if action is None or (actor is None and action != SIGN_IN):
            return resp  # nothing was asked of us, or by somebody not signed in: refused with 401 before anything ran
        outcome: Outcome = "done" if resp.status_code < 400 else "refused" if resp.status_code < 500 else "failed"
        reason = None
        if outcome != "done" and resp.is_json and isinstance(said := resp.get_json(silent=True), dict):
            reason = (said.get("error") or {}).get("code")
            if reason in ("csrf_error", "confirm_password"):
                return resp  # nothing ran, and the console asks again with a new token or the password: that is recorded
        if action == SIGN_IN:
            # The name typed is kept only when it is the account's: people type their password there by mistake.
            body = request.get_json(silent=True)
            asked = str(body.get("username", "")).strip() if isinstance(body, dict) else ""
            name = ctx.settings.current().web.username
            actor = name if asked == name else "?"
        changes: list[Change] = []
        for before, after in watch.seen():
            changes += operator_log.settings_changes(before, after)
        if action not in operator_log.SETTINGS_OPS:
            changes = [*operator_log.request_details(action, request.get_json(silent=True)), *changes]
        operator_log.record(ctx, action, actor=actor or "?", source_ip=request.remote_addr, target=_target(),
                            outcome=outcome, reason=reason, changes=changes, stranger=outcome != "done" and action == SIGN_IN)
        return resp
