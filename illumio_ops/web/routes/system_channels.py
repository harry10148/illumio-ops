"""Settings › Notification channels: the five channels, secrets masked; a test message with the values on the
page, saved or not (spec §6.5 告警: per-channel test)."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from flask import Blueprint
from pydantic import BaseModel, ValidationError

from illumio_ops.domain.values import ChannelKind, Severity
from illumio_ops.services.alerts.channels import merge_channels
from illumio_ops.services.alerts.dispatch import send_test
from illumio_ops.settings.schema import AlertChannels
from illumio_ops.settings.secrets import MASK, CredentialsRequired, redact
from illumio_ops.store import alerts as store
from illumio_ops.web.auth import get_ctx
from illumio_ops.web.contract import ApiFailure, api_route, invalid, operation


# The page's copy of AlertChannels: the same fields as plain values, because a masked URL is not a URL. What is
# saved or sent is validated as AlertChannels after the secrets are merged back in.
class _ChannelInput(BaseModel):
    enabled: bool
    min_severity: Severity  # alerts less severe are not sent to it (low: all are)


class SmtpInput(_ChannelInput):
    host: str
    port: int
    security: Literal["none", "starttls", "tls"]
    username: str
    password: str
    sender: str
    recipients: list[str]


class LineInput(_ChannelInput):
    access_token: str
    target_id: str


class TelegramInput(_ChannelInput):
    bot_token: str
    chat_id: str


class TeamsInput(_ChannelInput):
    webhook_url: str


class WebhookInput(_ChannelInput):
    url: str


class ChannelsInput(BaseModel):
    smtp: SmtpInput
    line: LineInput
    telegram: TelegramInput
    teams: TeamsInput
    webhook: WebhookInput


class ChannelState(BaseModel):
    channel: str
    consecutive_failures: int
    cooldown_until: datetime | None
    last_error: str | None
    last_ok_at: datetime | None


class ChannelsView(BaseModel):
    revision: int
    channels: ChannelsInput
    state: list[ChannelState]
    gui_external_url_set: bool  # without it no message links back to this console (settings.reports.gui_external_url)


class ChannelsUpdate(BaseModel):
    revision: int
    channels: ChannelsInput


class ChannelTest(BaseModel):
    channel: ChannelKind
    channels: ChannelsInput | None = None


class ChannelTestResult(BaseModel):
    ok: bool
    error: str | None


class ChannelTestAll(BaseModel):
    channels: ChannelsInput | None = None


class ChannelTestOutcome(ChannelTestResult):
    channel: ChannelKind


class ChannelTestAllResult(BaseModel):
    results: list[ChannelTestOutcome]  # one per enabled channel; empty when none is enabled


OP_GET = operation("system.channels.get", "GET", "/api/system/channels", None, ChannelsView)
OP_UPDATE = operation("system.channels.update", "PUT", "/api/system/channels", ChannelsUpdate, ChannelsView)
OP_TEST = operation("system.channels.test", "POST", "/api/system/channels/test", ChannelTest, ChannelTestResult)
OP_TEST_ALL = operation("system.channels.test_all", "POST", "/api/system/channels/test-all", ChannelTestAll,
                        ChannelTestAllResult)

bp = Blueprint("system_channels", __name__)


def _t(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _view() -> ChannelsView:
    ctx = get_ctx()
    s = ctx.settings.current()
    with ctx.db() as conn:
        rows = store.channel_state(conn)
    state = [ChannelState(channel=c, consecutive_failures=r["consecutive_failures"], cooldown_until=_t(r["cooldown_until"]),
                          last_error=r["last_error"], last_ok_at=_t(r["last_ok_at"])) for c, r in sorted(rows.items())]
    return ChannelsView(revision=s.revision, channels=ChannelsInput.model_validate(redact(s)["alerts"]["channels"]),
                        state=state, gui_external_url_set=bool(s.reports.gui_external_url))


def _merged(channels: ChannelsInput) -> dict[str, Any]:
    try:
        return merge_channels(get_ctx().settings.current().alerts.channels, channels.model_dump(), mask=MASK)
    except CredentialsRequired as exc:
        raise ApiFailure(400, "credentials_required", "err_channel_credentials_required", field=exc.field) from None


@api_route(bp, OP_GET)
def get_channels() -> ChannelsView:
    return _view()


@api_route(bp, OP_UPDATE)
def update_channels(body: ChannelsUpdate) -> ChannelsView:
    ctx, merged = get_ctx(), _merged(body.channels)
    before = ctx.settings.current().alerts.channels
    ctx.settings.update(body.revision, lambda d: d["alerts"].__setitem__("channels", merged))
    after = ctx.settings.current().alerts.channels
    with ctx.db() as conn:
        for kind in ChannelKind:
            if getattr(before, kind.value) != getattr(after, kind.value):
                store.channel_put_right(conn, kind.value, datetime.now(UTC))
    return _view()


def _page_channels(channels: ChannelsInput | None) -> AlertChannels | None:
    """The page's values, secrets merged back and validated; None: the saved settings."""
    if channels is None:
        return None
    try:
        return AlertChannels.model_validate(_merged(channels))
    except ValidationError as exc:
        raise invalid(exc) from None


@api_route(bp, OP_TEST)
def test_channel(body: ChannelTest) -> ChannelTestResult:
    r = send_test(get_ctx(), body.channel, cfg=_page_channels(body.channels))
    return ChannelTestResult(ok=r.ok, error=r.error)


@api_route(bp, OP_TEST_ALL)
def test_all_channels(body: ChannelTestAll) -> ChannelTestAllResult:
    """A test message to every enabled channel, one after another (5.x tested them all at once)."""
    ctx = get_ctx()
    cfg = _page_channels(body.channels) or ctx.settings.current().alerts.channels
    out = []
    for kind in ChannelKind:
        if getattr(cfg, kind.value).enabled:
            r = send_test(ctx, kind, cfg=cfg)
            out.append(ChannelTestOutcome(channel=kind, ok=r.ok, error=r.error))
    return ChannelTestAllResult(results=out)
