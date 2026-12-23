"""Single-admin login, logout, CSRF token and password change."""
from __future__ import annotations

import hmac
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import Blueprint, Flask, current_app, g, session
from flask_limiter import Limiter
from flask_login import UserMixin, current_user, login_user, logout_user
from flask_wtf.csrf import CSRFProtect, generate_csrf
from loguru import logger
from pydantic import BaseModel, Field

from illumio_ops.domain.values import Language
from illumio_ops.services.context import AppContext
from illumio_ops.settings.schema import DisplaySettings
from illumio_ops.settings.secrets import (
    DEFAULT_ADMIN_PASSWORD,
    PASSWORD_MAX_LEN,
    PASSWORD_MIN_LEN,
    hash_password,
    new_secret_key,
    verify_password,
)
from illumio_ops.settings.store import SettingsConflict
from illumio_ops.store import operator_log as operator_store
from illumio_ops.web import sessions
from illumio_ops.web.contract import ApiFailure, Empty, api_route, operation

__all__ = ["PASSWORD_MAX_LEN", "PASSWORD_MIN_LEN", "AdminUser", "get_ctx", "hash_password",
           "make_auth_blueprint", "verify_password"]


class AdminUser(UserMixin):
    def __init__(self, username: str) -> None:
        self.id = username


def get_ctx(app: Flask | None = None) -> AppContext:
    ctx: AppContext = (app or current_app).extensions["illumio_ops"]
    return ctx


class LoginRequest(BaseModel):
    username: str = Field(max_length=256)
    password: str = Field(max_length=1024)
    language: Language | None = None  # the sign-in page's: a new install takes it at its first sign-in


class PasswordChangeRequest(BaseModel):
    old_password: str | None = Field(default=None, max_length=1024)
    new_password: str = Field(max_length=4096)
    confirm_password: str = Field(max_length=4096)


class ConfirmRequest(BaseModel):
    password: str = Field(max_length=1024)


class UsernameChangeRequest(BaseModel):
    username: str = Field(max_length=1024)
    current_password: str = Field(max_length=1024)


USERNAME_MAX_LEN = 256  # as LoginRequest accepts


class CsrfToken(BaseModel):
    csrf_token: str


class Me(BaseModel):
    username: str
    must_change_password: bool
    language: Language
    default_password_in_use: bool
    display_zone: str


class LoginResult(Me):
    csrf_token: str


OP_CSRF = operation("auth.csrf", "GET", "/api/auth/csrf", None, CsrfToken)
OP_LOGIN = operation("auth.login", "POST", "/api/auth/login", LoginRequest, LoginResult)
OP_LOGOUT = operation("auth.logout", "POST", "/api/auth/logout", None, Empty)
OP_CONFIRM = operation("auth.confirm", "POST", "/api/auth/confirm", ConfirmRequest, Empty)
OP_ME = operation("auth.me", "GET", "/api/auth/me", None, Me)
OP_PASSWORD = operation("auth.password", "POST", "/api/auth/password", PasswordChangeRequest, CsrfToken)
OP_USERNAME = operation("auth.username", "POST", "/api/auth/username", UsernameChangeRequest, CsrfToken)


def _read_local_iana_zone() -> str | None:
    """Return the server's IANA zone, preferring its explicit TZ override."""
    env_zone = os.environ.get("TZ", "").lstrip(":")
    try:
        ZoneInfo(env_zone)
        return env_zone
    except (ValueError, ZoneInfoNotFoundError):
        pass
    try:
        target = os.readlink("/etc/localtime")
        parts = Path(target).parts
        if "zoneinfo" in parts:
            zone = "/".join(parts[parts.index("zoneinfo") + 1:])
            if zone:
                ZoneInfo(zone)
                return zone
    except (OSError, ValueError, ZoneInfoNotFoundError):
        pass
    return None


def _offset_name(offset: timedelta | None) -> str:
    seconds = int((offset or timedelta()).total_seconds())
    sign = "+" if seconds >= 0 else "-"
    minutes = abs(seconds) // 60
    return f"{sign}{minutes // 60:02d}:{minutes % 60:02d}"


def resolve_display_zone(display: DisplaySettings) -> str:
    """Resolve the display setting to an IANA name, UTC, or a normalized fixed offset."""
    if display.timezone == "UTC":
        return "UTC"
    if display.timezone != "local":
        zone = display.zone()
        if zone is not None and not isinstance(zone, ZoneInfo):
            return _offset_name(datetime.now(zone).utcoffset())
        return display.timezone
    named = _read_local_iana_zone()
    if named:
        return named
    return _offset_name(datetime.now().astimezone().utcoffset())


def _me() -> Me:
    s = get_ctx().settings.current()
    return Me(username=s.web.username, must_change_password=s.web.must_change_password,
              language=s.display.language, default_password_in_use=bool(session.get("default_password")),
              display_zone=resolve_display_zone(s.display))


def make_auth_blueprint(csrf: CSRFProtect, limiter: Limiter) -> Blueprint:
    bp = Blueprint("auth", __name__)

    @api_route(bp, OP_CSRF)
    def csrf_token() -> CsrfToken:
        return CsrfToken(csrf_token=generate_csrf())

    @api_route(bp, OP_LOGIN, decorators=[limiter.limit("5 per minute"), csrf.exempt])
    def login(body: LoginRequest) -> LoginResult:
        web = get_ctx().settings.current().web
        # Always run both checks so a wrong username costs the same time as a wrong password.
        username_ok = hmac.compare_digest(body.username.strip().encode(), web.username.strip().encode())
        password_ok = verify_password(body.password, web.password_hash)
        if not (username_ok and password_ok):
            raise ApiFailure(401, "invalid_credentials", "err_invalid_credentials")
        if body.language is not None:
            _take_language(get_ctx(), body.language)
        sessions.start(web)
        # Known from the password just typed; no extra hashing to find out later.
        session["default_password"] = hmac.compare_digest(body.password.encode(), DEFAULT_ADMIN_PASSWORD.encode())
        login_user(AdminUser(web.username))
        return LoginResult(**_me().model_dump(), csrf_token=generate_csrf())

    @api_route(bp, OP_LOGOUT)
    def logout() -> Empty:
        logout_user()
        sessions.end()
        return Empty()

    @api_route(bp, OP_CONFIRM, decorators=[limiter.limit("5 per minute")])
    def confirm(body: ConfirmRequest) -> Empty:
        """The password typed again, for an operation of web.stepup."""
        if not verify_password(body.password, get_ctx().settings.current().web.password_hash):
            raise ApiFailure(400, "old_password_incorrect", "err_old_password_incorrect", field="password")
        sessions.confirm()
        return Empty()

    @api_route(bp, OP_ME)
    def me() -> Me:
        return _me()

    @api_route(bp, OP_PASSWORD, decorators=[limiter.limit("5 per minute")])
    def change_password(body: PasswordChangeRequest) -> CsrfToken:
        ctx = get_ctx()
        cur = ctx.settings.current()
        if not cur.web.must_change_password:
            if not body.old_password:
                raise ApiFailure(400, "old_password_required", "err_old_password_required", field="old_password")
            if not verify_password(body.old_password, cur.web.password_hash):
                raise ApiFailure(400, "old_password_incorrect", "err_old_password_incorrect", field="old_password")
        new = body.new_password
        if not (PASSWORD_MIN_LEN <= len(new) <= PASSWORD_MAX_LEN) or new != body.confirm_password:
            raise ApiFailure(400, "invalid_new_password", "err_invalid_new_password", field="new_password",
                             params={"min": str(PASSWORD_MIN_LEN), "max": str(PASSWORD_MAX_LEN)})
        new_hash, new_key = hash_password(new), new_secret_key()

        def mutate(d: dict[str, Any]) -> None:
            d["web"].update(password_hash=new_hash, secret_key=new_key, must_change_password=False)

        ctx.settings.update(cur.revision, mutate)  # raises before anything below on failure
        _only_this_session(new_key)
        session["default_password"] = False
        logger.info("admin password changed by {}; other sessions revoked", current_user.get_id())
        return CsrfToken(csrf_token=generate_csrf())

    @api_route(bp, OP_USERNAME, decorators=[limiter.limit("5 per minute")])
    def change_username(body: UsernameChangeRequest) -> CsrfToken:
        """5.x changed the admin name in its security settings. Here it takes the current password, and every
        other session ends as on a password change (they were signed in under the old name)."""
        ctx = get_ctx()
        cur = ctx.settings.current()
        if not verify_password(body.current_password, cur.web.password_hash):
            raise ApiFailure(400, "old_password_incorrect", "err_old_password_incorrect", field="current_password")
        name = body.username.strip()
        if not 1 <= len(name) <= USERNAME_MAX_LEN:
            raise ApiFailure(400, "invalid_username", "err_invalid_username", field="username",
                             params={"max": str(USERNAME_MAX_LEN)})
        new_key = new_secret_key()

        def mutate(d: dict[str, Any]) -> None:
            d["web"].update(username=name, secret_key=new_key)

        ctx.settings.update(cur.revision, mutate)  # raises before anything below on failure
        _only_this_session(new_key)
        login_user(AdminUser(name))  # the session names the user; the loader accepts only the current name
        logger.info("admin username changed from {} to {}; other sessions revoked", cur.web.username, name)
        return CsrfToken(csrf_token=generate_csrf())

    return bp


def _take_language(ctx: AppContext, language: Language) -> None:
    """The first sign-in of a new install decides the display language: the sign-in page followed the browser, and every
    page after it was in English until somebody found System › Display (6.30.0). Never again after it, nor on an
    install in use (one with a PCE): the language is then somebody's choice, and alerts and reports go out in it."""
    s = ctx.settings.current()
    if s.pce.configured or s.display.language is not Language.EN or language is Language.EN:
        return  # English is what a new install starts with: any other was chosen, or carried over from 5.x
    with ctx.db() as conn:
        if operator_store.has_signed_in(conn):
            return

    def mutate(d: dict[str, Any]) -> None:
        d["display"]["language"] = language.value
    try:
        ctx.settings.update(s.revision, mutate)
    except (SettingsConflict, OSError) as exc:  # a sign-in is not refused for its language
        logger.warning("the display language was not set at the first sign-in: {}", type(exc).__name__)


def _only_this_session(new_key: str) -> None:
    """Every other session ends (a leaked cookie is a common reason to change the password or the name): drop them
    server-side and rotate the signing key; the response re-signs the caller's session with the new key."""
    sessions.end_others()
    sessions.confirm()  # the current password was just typed
    current_app.secret_key = new_key
    current_app.config["SECRET_KEY"] = new_key
    session.modified = True
    g.pop("csrf_token", None)
