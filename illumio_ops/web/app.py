"""Flask application factory. Hook order matters: the IP allowlist gate is registered
before any extension so a refused client never receives an HTTP response."""
from __future__ import annotations

import traceback
import uuid
from pathlib import Path

from flask import Flask, Response, request, send_from_directory
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_login import LoginManager, current_user
from flask_wtf.csrf import CSRFError, CSRFProtect, generate_csrf
from loguru import logger
from werkzeug.exceptions import HTTPException, MethodNotAllowed, NotFound
from werkzeug.routing import Map, Rule
from werkzeug.wrappers import Response as WerkzeugResponse

from illumio_ops.services import operator_log
from illumio_ops.services.context import AppContext
from illumio_ops.web import oplog, security, sessions, stepup, transfer
from illumio_ops.web.auth import AdminUser, make_auth_blueprint
from illumio_ops.web.contract import op_id_for_endpoint
from illumio_ops.web.errors import api_error
from illumio_ops.web.ipallow import RstDrop, is_allowed, rst_drop
from illumio_ops.web.routes import (
    alert_pauses,
    alert_rules,
    alerts,
    custom_reports,
    fleet,
    hosts,
    lateral,
    quarantine,
    report_schedules,
    reports,
    rhc,
    rule_schedules,
    shell,
    siem,
    system_channels,
    system_collection,
    system_jobs,
    system_lateral,
    system_operations,
    system_pce,
    system_security,
    system_tls,
    workbench,
)
from illumio_ops.web.routes import i18n as i18n_routes

DEFAULT_STATIC_DIR = Path(__file__).resolve().parent / "static"

# Operations reachable without a session (the login page needs these before signing in).
PUBLIC_OPS = frozenset({"auth.login", "auth.csrf", "i18n.dictionary"})
# While the admin must change the password, only these respond.
PASSWORD_CHANGE_OPS = frozenset({"auth.password", "auth.logout", "auth.me", "auth.csrf"})

# Why a session is gone, said on the sign-in page.
ENDED_KEYS = {"idle": "err_session_idle", "lifetime": "err_session_lifetime"}


def create_app(ctx: AppContext, *, use_https: bool, static_dir: Path | None = None) -> Flask:
    static_root = (static_dir or DEFAULT_STATIC_DIR).resolve()
    app = Flask(__name__, static_folder=None)
    app.extensions["illumio_ops"] = ctx
    web = ctx.settings.current().web

    # 1. IP allowlist — MUST be the first before_request hook (CSRF, limiter and
    #    Talisman hooks below can all emit a response to an untrusted client).
    @app.before_request
    def ip_allowlist_gate() -> None:
        if not is_allowed(ctx.settings.current().web.allowed_ips, request.remote_addr):
            logger.warning("refused connection from a non-allowlisted address")
            rst_drop()

    # 2. Session
    app.secret_key = web.secret_key
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_SECURE=use_https,
        PERMANENT_SESSION_LIFETIME=web.session_lifetime_seconds,
        MAX_CONTENT_LENGTH=25 * 1024 * 1024,
        JSON_AS_ASCII=False,
    )

    # 3. Login
    login_manager = LoginManager(app)
    login_manager.session_protection = "strong"

    @login_manager.user_loader
    def _load_user(user_id: str) -> AdminUser | None:
        name = ctx.settings.current().web.username
        return AdminUser(name) if user_id == name and sessions.is_live() else None

    # 3a. A session nobody uses ends, before anything below asks who is signed in. Not only under /api/: report files
    # and the DLQ export are handed over elsewhere, and asked the session alone they never ended it.
    @app.before_request
    def end_session_in_time() -> None:
        now = ctx.settings.current().web
        if not request.path.startswith("/assets/") and (why := sessions.check(now)) is not None:
            operator_log.record(ctx, "auth.timeout", actor=now.username, source_ip=request.remote_addr, reason=why)

    # 3b. The operator log: before the hooks below that can refuse a request, so a refusal is recorded too
    oplog.install(app, ctx)

    # 4. CSRF
    app.config.update(
        WTF_CSRF_ENABLED=True,
        WTF_CSRF_TIME_LIMIT=web.session_lifetime_seconds,
        WTF_CSRF_CHECK_DEFAULT=True,
        WTF_CSRF_HEADERS=["X-CSRFToken", "X-CSRF-Token"],
    )
    csrf = CSRFProtect(app)

    # 5. Rate limiting (inbound)
    uri = security.limiter_storage_uri(ctx.paths)
    app.config["RATELIMIT_STORAGE_URI"] = uri
    limiter = Limiter(get_remote_address, app=app, default_limits=["300 per minute"],
                      storage_uri=uri, strategy="fixed-window")

    # 6. Security headers
    security.install_talisman(app, use_https=use_https)
    app.after_request(transfer.lighten)
    app.after_request(security.add_static_headers)

    # 7. Authentication for /api/*
    @app.before_request
    def require_login() -> tuple[Response, int] | None:
        op_id = op_id_for_endpoint(request.endpoint)
        if not request.path.startswith("/api/") or op_id in PUBLIC_OPS:
            return None
        if not current_user.is_authenticated:
            return api_error(401, "auth_required", ENDED_KEYS.get(sessions.ended() or "", "err_auth_required"))
        if ctx.settings.current().web.must_change_password and op_id not in PASSWORD_CHANGE_OPS:
            return api_error(423, "password_change_required", "err_password_change_required")
        if sessions.BACKGROUND_HEADER not in request.headers:
            sessions.use()
        if op_id in stepup.ASK_AGAIN and not sessions.is_confirmed():
            return api_error(403, "confirm_password", "err_confirm_password")
        return None

    app.register_blueprint(make_auth_blueprint(csrf, limiter))
    app.register_blueprint(i18n_routes.bp)
    app.register_blueprint(system_pce.bp)
    app.register_blueprint(system_jobs.bp)
    app.register_blueprint(system_operations.bp)
    app.register_blueprint(system_tls.make_blueprint(limiter))
    app.register_blueprint(system_security.bp)
    app.register_blueprint(system_collection.bp)
    app.register_blueprint(system_lateral.bp)
    app.register_blueprint(system_channels.bp)
    app.register_blueprint(alerts.bp)
    app.register_blueprint(alert_rules.bp)
    app.register_blueprint(alert_pauses.bp)
    app.register_blueprint(reports.bp)
    app.register_blueprint(report_schedules.bp)
    app.register_blueprint(rhc.bp)
    app.register_blueprint(workbench.bp)
    app.register_blueprint(hosts.bp)
    app.register_blueprint(lateral.bp)
    app.register_blueprint(quarantine.bp)
    app.register_blueprint(fleet.bp)
    app.register_blueprint(custom_reports.bp)
    app.register_blueprint(siem.bp)
    app.register_blueprint(shell.bp)
    app.register_blueprint(rule_schedules.bp)

    api_paths = {rule.rule for rule in app.url_map.iter_rules() if op_id_for_endpoint(rule.endpoint) is not None}
    api_path_adapter = Map([Rule(path) for path in api_paths]).bind("localhost")

    # 8. The single-page app: hashed assets, anything else that is a file, else index.html
    @app.get("/")
    @app.get("/<path:path>")
    def spa(path: str = "") -> Response:
        if path == "api" or path.startswith("api/"):
            try:
                api_path_adapter.match(f"/{path}")
            except NotFound:
                raise NotFound() from None
            raise MethodNotAllowed()
        if path and (static_root / path).is_file():
            return send_from_directory(static_root, path, max_age=31536000 if path.startswith("assets/") else 0)
        return send_from_directory(static_root, "index.html", max_age=0)

    @app.errorhandler(RstDrop)
    def _rst(_: RstDrop) -> Response:
        # Refused peers are normally reset at accept time (web.server). This only runs for a
        # keep-alive connection whose address was removed from the list mid-connection, or
        # when the socket could not be reached: end it without content and never with 200.
        return Response(b"", status=403, headers={"Connection": "close"})

    @app.errorhandler(CSRFError)
    def _csrf_error(_: CSRFError) -> tuple[Response, int]:
        return api_error(400, "csrf_error", "err_csrf_error", data={"csrf_token": generate_csrf()})

    @app.errorhandler(429)
    def _rate_limited(_: HTTPException) -> tuple[Response, int]:
        return api_error(429, "rate_limited", "err_rate_limited")

    @app.errorhandler(Exception)
    def _unhandled(exc: Exception) -> WerkzeugResponse | tuple[Response, int]:
        if isinstance(exc, HTTPException):
            if not request.path.startswith("/api/"):
                return exc.get_response()
            if exc.code == 404:
                return api_error(404, "not_found", "err_not_found")
            if exc.code == 405:
                try:
                    api_path_adapter.match(request.path)
                except NotFound:
                    return api_error(404, "not_found", "err_not_found")
                return api_error(405, "method_not_allowed", "err_method_not_allowed")
            return api_error(exc.code or 500, "http_error", "err_http_error", params={"status": str(exc.code)})
        ref = uuid.uuid4().hex[:8]
        logger.error("unhandled error ref={}: {}", ref, traceback.format_exc())
        return api_error(500, "internal_error", "err_internal_error", params={"ref": ref})

    return app
