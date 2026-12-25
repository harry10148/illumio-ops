"""Records every state-changing API operation and every file taken out, in the operator log (services.operator_log):
two hooks around the whole request, so a refusal before the handler (a rate limit, a wrong value) is recorded as one,
and an operation added later cannot be left out."""
from __future__ import annotations

import re
from typing import Any

from flask import Flask, Response, g, request
from flask_login import current_user
from loguru import logger

from illumio_ops.services import operator_log
from illumio_ops.services.context import AppContext
from illumio_ops.services.operator_log import Change, Outcome, Said
from illumio_ops.settings import watch
from illumio_ops.web.contract import op_id_for_endpoint

SIGN_IN = "auth.login"


def _action() -> str | None:
    op_id = op_id_for_endpoint(request.endpoint)
    if op_id is None:
        return operator_log.DOWNLOADS.get(request.endpoint or "") if request.method == "GET" else None
    return op_id if request.method != "GET" and op_id not in operator_log.READS else None


def _target() -> str | None:
    if g.get("op_action") == "diagnostics.export":
        return "keep_names=" + ("true" if request.args.get("keep_names") == "1" else "false")
    return ", ".join(f"{k}={v}" for k, v in (request.view_args or {}).items()) or None


def _kind(error: Any) -> str:
    """What kind of failure a test's error is: an HTTP status, an error's name or number. Never the words after it: what
    a receiver answers may repeat the token it was sent, and an entry is kept 400 days and goes to the SIEM."""
    text = str(error or "")
    if m := re.match(r"status=(\d{3})\b", text):
        return f"HTTP {m.group(1)}"
    m = re.match(r"\[(Errno -?\d+)\]", text) or re.match(r"([A-Za-z_]{2,40})(?=:|$)", text)
    return m.group(1) if m else "failed"


def _failed_tests(data: dict[str, Any]) -> str | None:
    """How the destinations that did not take a test message failed; None when each of them took it."""
    tried = data.get("results") if "results" in data else [data]
    return "; ".join(": ".join(x for x in (r.get("channel"), _kind(r.get("error"))) if x)
                     for r in tried or [] if not r.get("ok")) or None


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
        reason, said = None, None
        body = resp.get_json(silent=True) if resp.is_json and (outcome != "done" or action in operator_log.TESTS) else None
        if outcome != "done" and isinstance(body, dict):
            error = body.get("error") or {}
            reason = error.get("code")
            if reason in ("csrf_error", "confirm_password"):
                return resp  # nothing ran, and the console asks again with a new token or the password: that is recorded
            if error.get("message_key"):
                said = Said(message_key=error["message_key"], field=error.get("field"),
                            params={k: str(v) for k, v in (error.get("params") or {}).items()})
        elif isinstance(body, dict) and (failed := _failed_tests(body.get("data") or {})):
            outcome, reason = "failed", failed
        if action == SIGN_IN:
            # The name typed is kept only when it is the account's: people type their password there by mistake.
            typed = request.get_json(silent=True)
            asked = str(typed.get("username", "")).strip() if isinstance(typed, dict) else ""
            name = ctx.settings.current().web.username
            actor = name if asked == name else "?"
        changes: list[Change] = []
        for before, after in watch.seen():
            changes += operator_log.settings_changes(before, after)
        if action not in operator_log.SETTINGS_OPS:
            changes = [*operator_log.request_details(action, request.get_json(silent=True)), *changes]
        operator_log.record(ctx, action, actor=actor or "?", source_ip=request.remote_addr, target=_target(),
                            outcome=outcome, reason=reason, said=said, changes=changes, stranger=outcome != "done" and action == SIGN_IN)
        return resp
