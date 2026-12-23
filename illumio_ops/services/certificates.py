"""When the certificates this product depends on expire: the web UI's own, and those of the PCE, the SIEM receivers and
the mail server it connects to. A daily job reads them; the system check warns while there is time to replace one."""
from __future__ import annotations

import smtplib
import socket
import ssl
from datetime import UTC, datetime
from urllib.parse import urlsplit

from cryptography import x509
from loguru import logger
from requests.utils import get_environ_proxies

from illumio_ops import tls
from illumio_ops.domain.alerting import CertificateFact
from illumio_ops.domain.values import DeploymentType, SiemTransport
from illumio_ops.services.context import AppContext

TIMEOUT = 5.0


def _bare(host: str) -> str:
    return host[1:-1] if host.startswith("[") and host.endswith("]") else host


def _reading() -> ssl.SSLContext:
    """Only the date is read, nothing is sent: a certificate that does not verify still has one."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _expiry(sock: object) -> datetime:
    der = sock.getpeercert(binary_form=True) if isinstance(sock, ssl.SSLSocket) else None
    if not der:
        raise ssl.SSLError("the server sent no certificate")
    return x509.load_der_x509_certificate(der).not_valid_after_utc


def of_server(host: str, port: int) -> datetime:
    with (socket.create_connection((_bare(host), port), timeout=TIMEOUT) as raw,
          _reading().wrap_socket(raw, server_hostname=_bare(host)) as sock):
        return _expiry(sock)


def of_mail_server(host: str, port: int) -> datetime:
    with smtplib.SMTP(_bare(host), port, timeout=TIMEOUT) as smtp:
        smtp.starttls(context=_reading())
        return _expiry(smtp.sock)


def _own(ctx: AppContext) -> CertificateFact | None:
    """The certificate the listener was started with, not the file: a renewed one is used after the next restart."""
    if ctx.served_cert_expires is None or ctx.served_tls is None:
        return None
    t = ctx.served_tls
    path = ctx.paths.tls_dir / tls.SELF_SIGNED_CERT if t.mode == "self_signed" else t.cert_file
    on_disk = tls.cert_info(ctx.paths.root / path)  # an absolute path stays itself
    return CertificateFact("web", "web", "", ctx.served_cert_expires,
                           renewed=on_disk is not None and on_disk.not_after > ctx.served_cert_expires)


def read(ctx: AppContext) -> tuple[CertificateFact, ...]:
    s = ctx.settings.current()
    out = [own] if (own := _own(ctx)) is not None else []
    places = []
    url = urlsplit(s.pce.url)
    # Illumio replaces the SaaS PCE's own; through a proxy the certificate would be the proxy's to show.
    if url.scheme == "https" and url.hostname and s.pce.deployment_type is not DeploymentType.SAAS \
            and not get_environ_proxies(s.pce.url).get("https"):
        places.append(("pce", "pce", url.hostname, url.hostname, url.port or 443, of_server))
    for d in s.siem.destinations if s.siem.enabled else ():
        if d.enabled and d.transport in (SiemTransport.TLS, SiemTransport.HEC):
            places.append(("siem", d.id, d.name, d.host, d.port, of_server))
    mail = s.alerts.channels.smtp
    if mail.enabled and mail.security != "none":
        places.append(("smtp", "smtp", mail.host, mail.host, mail.port,
                       of_server if mail.security == "tls" else of_mail_server))
    for place, key, name, host, port, how in places:
        try:
            out.append(CertificateFact(place, key, name, how(host, port)))
        except (OSError, ValueError, smtplib.SMTPException) as exc:  # not reachable: another check says that
            logger.info("the certificate of {} ({}) could not be read: {}", name, place, type(exc).__name__)
    return tuple(out)


def run_check(ctx: AppContext) -> None:
    ctx.certificates = read(ctx)
    now = datetime.now(UTC)
    for c in ctx.certificates:
        logger.debug("certificate of {} {}: {} days left", c.place, c.name, (c.not_after - now).days)
