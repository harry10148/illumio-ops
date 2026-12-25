"""The five notification channels (5.x src/alerts/plugins.py, 5.x 035f7519): LINE push, Telegram, a Teams card,
a generic webhook and SMTP. Standard library only. Whatever a failure reports passes through scrub(): tokens,
passwords and the secret part of webhook URLs never reach a delivery record, a log or the GUI (5.x L-12)."""
from __future__ import annotations

import http.client
import json
import smtplib
import ssl
import urllib.error
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from email import encoders
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formatdate, make_msgid
from urllib.parse import urlsplit

from illumio_ops.domain.values import SEVERITY_ORDER, ChannelKind, Severity
from illumio_ops.services.alerts.messages import Rendered
from illumio_ops.settings.schema import AlertChannels, SmtpChannel
from illumio_ops.settings.secrets import CredentialsRequired

LINE_PUSH_URL = "https://api.line.me/v2/bot/message/push"
TELEGRAM_API = "https://api.telegram.org"
_OK = {200, 201, 202, 204}
# What the receiver says of the message itself, not of the sender or the address: sending the same again changes nothing.
_REFUSED = {400, 413, 422}
_ERROR_BODY = 300  # characters of a receiver's error body kept in the record


@dataclass(frozen=True)
class SendResult:
    ok: bool
    error: str | None      # already scrubbed; with ok: the recipients the mail server refused, nothing else
    refused: bool = False  # the receiver answered and would not take this message (not: unreachable, not signed in)


def enabled_channels(cfg: AlertChannels) -> list[str]:
    """The channels new alerts are queued for, in a fixed order."""
    on = {"smtp": cfg.smtp.enabled, "line": cfg.line.enabled, "telegram": cfg.telegram.enabled,
          "teams": cfg.teams.enabled, "webhook": cfg.webhook.enabled}
    return [name for name, enabled in on.items() if enabled]


def takes(cfg: AlertChannels, channel: str, severity: Severity) -> bool:
    """Whether alerts this severe go to the channel (its own lowest severity)."""
    floor: Severity = getattr(cfg, channel).min_severity
    return SEVERITY_ORDER.index(severity) >= SEVERITY_ORDER.index(floor)


def _secrets(cfg: AlertChannels) -> list[str]:
    values = [cfg.smtp.password, cfg.line.access_token, cfg.telegram.bot_token, cfg.teams.webhook_url, cfg.webhook.url]
    for url in (cfg.teams.webhook_url, cfg.webhook.url):
        if url:
            parts = urlsplit(url)
            tail = parts.path + (f"?{parts.query}" if parts.query else "")
            values += [tail, parts.path, parts.query]
    # An exception message may hold a secret escaped (repr) or without the whitespace around it.
    values += [form for v in list(values) if v for form in (v.strip(), repr(v)[1:-1])]
    return sorted({v for v in values if v and len(v) > 1}, key=len, reverse=True)


def scrub(text: str, cfg: AlertChannels) -> str:
    """Remove every channel secret from a text: the values themselves and the path and query of webhook URLs."""
    out = str(text)
    for secret in _secrets(cfg):
        out = out.replace(secret, "...")
    return out


def _https_only(url: str) -> None:
    if not url.startswith("https://"):
        raise ValueError("only https:// URLs are sent to")


def _post(url: str, body: dict[str, object], *, headers: dict[str, str], timeout: float) -> SendResult:
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method="POST", headers={"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return SendResult(True, None) if resp.status in _OK else SendResult(False, f"status={resp.status}")
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001 - an unreadable error body must not hide the status
            detail = ""
        return SendResult(False, f"status={exc.code} {detail}".strip(), refused=exc.code in _REFUSED)
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError, ValueError) as exc:
        return SendResult(False, f"{type(exc).__name__}: {exc}")


def _header(value: str) -> str:
    """CR/LF in a header is header injection (5.x _sanitize_header)."""
    return value.replace("\r", " ").replace("\n", " ")


def send_mail(cfg: SmtpChannel, *, subject: str, text: str, html: str | None,
              attachments: Sequence[tuple[str, str, bytes]] = (), recipients: Sequence[str] | None = None,
              timeout: float) -> SendResult:
    """The one SMTP sender (alerts and reports; 5.x had three). attachments: (file name, MIME type, bytes);
    recipients: None = the channel's own. Sent when at least one recipient got it: sending again for the one the server
    refused gave everybody else the same message three times; who was refused is said in the result's error."""
    body = MIMEMultipart("alternative")
    body.attach(MIMEText(text, "plain", "utf-8"))  # plain first: clients show the last part they can
    if html:
        body.attach(MIMEText(html, "html", "utf-8"))
    msg: MIMEMultipart = body
    if attachments:
        msg = MIMEMultipart("mixed")
        msg.attach(body)
        for name, mime, data in attachments:
            maintype, _, subtype = mime.partition("/")
            part = MIMEBase(maintype, subtype)
            part.set_payload(data)
            encoders.encode_base64(part)
            part.add_header("Content-Disposition", "attachment", filename=_header(name))
            msg.attach(part)
    sender = _header(cfg.sender)
    to = [_header(r).strip() for r in (cfg.recipients if recipients is None else recipients)]
    msg["Subject"], msg["From"], msg["To"] = _header(subject), sender, ", ".join(to)
    # Not every relay adds these when they are missing, and a message without them is more likely taken for spam.
    domain = sender.rpartition("@")[2].strip(" >")
    msg["Date"] = formatdate()
    msg["Message-ID"] = make_msgid(domain=domain if domain and domain.isascii() else "illumio-ops")
    # SMTP commands are ASCII: an address that is not stops nobody else's message.
    good, refused = [a for a in to if a.isascii()], [a for a in to if not a.isascii()]
    if not good:
        return SendResult(False, "refused: " + ", ".join(refused))
    try:
        context = ssl.create_default_context()
        if cfg.security == "tls":
            server: smtplib.SMTP = smtplib.SMTP_SSL(cfg.host, cfg.port, timeout=timeout, context=context)
        else:
            server = smtplib.SMTP(cfg.host, cfg.port, timeout=timeout)
        with server:
            server.ehlo()
            if cfg.security == "starttls":
                server.starttls(context=context)
                server.ehlo()
            if cfg.username:
                server.login(cfg.username, cfg.password)
            refused += server.sendmail(sender, good, msg.as_string())
    except smtplib.SMTPDataError as exc:  # the server read the message and would not take it
        return SendResult(False, f"{type(exc).__name__}: {exc}", refused=500 <= exc.smtp_code < 600)
    except (smtplib.SMTPException, OSError, ValueError) as exc:  # ValueError: a sender or account that is not ASCII
        return SendResult(False, f"{type(exc).__name__}: {exc}")
    return SendResult(True, ", ".join(sorted(refused)) or None)


def _smtp(cfg: SmtpChannel, rendered: Rendered, *, timeout: float) -> SendResult:
    return send_mail(cfg, subject=rendered.subject, text=rendered.text, html=rendered.html, timeout=timeout)


def send(channel: ChannelKind, cfg: AlertChannels, rendered: Rendered, *, timeout: float = 10.0) -> SendResult:
    if channel is ChannelKind.SMTP:
        r = _smtp(cfg.smtp, rendered, timeout=timeout)
    elif channel is ChannelKind.LINE:
        r = _post(LINE_PUSH_URL, {"to": cfg.line.target_id, "messages": [{"type": "text", "text": rendered.text}]},
                  headers={"Authorization": f"Bearer {cfg.line.access_token}"}, timeout=timeout)
    elif channel is ChannelKind.TELEGRAM:
        r = _post(f"{TELEGRAM_API}/bot{cfg.telegram.bot_token}/sendMessage",
                  {"chat_id": cfg.telegram.chat_id, "text": rendered.text, "parse_mode": "HTML",
                   "disable_web_page_preview": True}, headers={}, timeout=timeout)
    else:
        url = cfg.teams.webhook_url if channel is ChannelKind.TEAMS else cfg.webhook.url
        body = rendered.card if channel is ChannelKind.TEAMS else rendered.payload
        try:
            _https_only(url)
        except ValueError as exc:
            return SendResult(ok=False, error=str(exc))
        r = _post(url, body or {}, headers={}, timeout=timeout)
    error = r.error if r.ok else r.error or "failed"
    # Scrubbed before it is cut: a secret straddling the cut would otherwise survive as a prefix.
    return SendResult(ok=r.ok, error=scrub(error, cfg)[:_ERROR_BODY] if error else None, refused=r.refused)


# ── saving and testing channel settings from the settings page ───────────────

SECRET_FIELD_OF: dict[str, str] = {"smtp": "password", "line": "access_token", "telegram": "bot_token",
                               "teams": "webhook_url", "webhook": "url"}
_SMTP_DESTINATION = ("host", "port", "security", "username")




def merge_channels(saved: AlertChannels, submitted: dict[str, dict[str, object]], *, mask: str) -> dict[str, object]:
    """The submitted channel settings with each blank or masked secret replaced by the saved one: the page never
    receives the secrets, so it cannot send them back. The SMTP password is kept only while the server and the
    account stay the same — otherwise anyone holding a session could point it at their own mail server (the same
    rule as the PCE connection page)."""
    out: dict[str, dict[str, object]] = {name: dict(values) for name, values in submitted.items()}
    for name, key in SECRET_FIELD_OF.items():
        if out.get(name, {}).get(key) in ("", mask):
            out.setdefault(name, {})[key] = getattr(getattr(saved, name), key)
    smtp = out.get("smtp", {})
    kept = submitted.get("smtp", {}).get("password") in ("", mask) and bool(saved.smtp.password)
    moved = any(smtp.get(f) != getattr(saved.smtp, f) for f in _SMTP_DESTINATION)
    if kept and moved:
        raise CredentialsRequired("channels.smtp.password")
    return dict(out)
