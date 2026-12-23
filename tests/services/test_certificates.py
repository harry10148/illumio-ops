"""Certificates about to expire are read from where they are served, and said in time (6.29.0)."""
import dataclasses
import socket
import ssl
import threading
from datetime import UTC, datetime, timedelta

import pytest

from illumio_ops import tls
from illumio_ops.domain.alerting import CertificateFact
from illumio_ops.domain.values import Language
from illumio_ops.services import certificates
from illumio_ops.services.alerts.evaluate import evaluate_system
from illumio_ops.services.alerts.messages import alert_view, summary
from tests.web.conftest import make_ctx

NOW = datetime(2026, 12, 23, 4, 0, tzinfo=UTC)


@pytest.fixture
def ctx(tmp_path):
    return make_ctx(tmp_path)


@pytest.fixture
def server(tmp_path):
    """Answers one TLS connection at a time; with STARTTLS first on the second port."""
    cert, key = tls.generate_self_signed(tmp_path / "srv", days=20, key_algorithm="ecdsa-p256")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    socks = [socket.create_server(("127.0.0.1", 0)) for _ in range(2)]

    def serve(sock, mail):
        while True:
            try:
                raw, _ = sock.accept()
            except OSError:
                return
            try:
                if mail:
                    f = raw.makefile("rwb", buffering=0)
                    f.write(b"220 mail\r\n")
                    f.readline()
                    f.write(b"250-mail\r\n250 STARTTLS\r\n")
                    f.readline()
                    f.write(b"220 go\r\n")
                with context.wrap_socket(raw, server_side=True) as s:
                    s.recv(1)
            except OSError:
                pass
    for sock, mail in zip(socks, (False, True), strict=True):
        threading.Thread(target=serve, args=(sock, mail), daemon=True).start()
    yield [s.getsockname()[1] for s in socks]
    for s in socks:
        s.close()


def test_the_dates_are_read_from_the_servers(ctx, server):
    tls_port, mail_port = server

    def on(d):
        d["pce"].update(url=f"https://127.0.0.1:{tls_port}", deployment_type="on_prem")
        d["alerts"]["channels"]["smtp"].update(enabled=True, host="127.0.0.1", port=mail_port, security="starttls",
                                               sender="a@b.example", recipients=["c@d.example"])
    ctx.settings.update(ctx.settings.current().revision, on)
    found = certificates.read(ctx)
    assert [(c.place, c.name) for c in found] == [("pce", "127.0.0.1"), ("smtp", "127.0.0.1")]
    assert all((c.not_after - datetime.now(UTC)).days == 19 for c in found)


def test_a_server_that_does_not_answer_is_left_out(ctx):
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
    ctx.settings.update(ctx.settings.current().revision,
                        lambda d: d["pce"].update(url=f"https://127.0.0.1:{port}", deployment_type="on_prem"))
    assert certificates.read(ctx) == ()


def test_the_own_certificate_is_the_one_in_use_not_the_file(ctx):
    path, _ = tls.generate_self_signed(ctx.paths.tls_dir, days=397, key_algorithm="ecdsa-p256")
    info = tls.cert_info(path)
    ctx.served_tls = ctx.settings.current().web.tls
    ctx.served_cert_expires = info.not_after
    assert [(c.place, c.renewed) for c in certificates.read(ctx)] == [("web", False)]
    ctx.served_cert_expires = info.not_after - timedelta(days=370)
    [c] = certificates.read(ctx)
    assert c.renewed and c.not_after == ctx.served_cert_expires


def test_it_is_said_at_each_stage(ctx):
    """Four weeks ahead, then at 14, 7 and 3 days, on the last day and once it is past; nothing before."""
    evaluate_system(ctx, now=NOW)
    end = NOW + timedelta(days=40)
    ctx.certificates = (CertificateFact("siem", "a" * 32, "Graylog", end),)
    fired = []
    for hour in range(0, 42 * 24, 6):
        at = NOW + timedelta(hours=hour)
        if evaluate_system(ctx, now=at).fired:
            fired.append((end - at).days)
    # weekly reminders fall between the stages: 28, 21, then 14, 7, 3, 0, past it
    assert fired == [28, 21, 14, 7, 3, 0, -1]


def test_the_sentence_names_the_certificate_and_the_date(ctx):
    evaluate_system(ctx, now=NOW)
    ctx.certificates = (CertificateFact("web", "web", "", NOW + timedelta(days=10, hours=1), renewed=True),)
    assert evaluate_system(ctx, now=NOW).fired == 1
    with ctx.db() as conn:
        [row] = conn.execute("SELECT * FROM alerts").fetchall()
        view = alert_view(row)
    assert summary(view, Language.EN) == ("The certificate of this product's web page has 10 days left (expires 2027-01-02). "
                                          "A new one is ready and is used once the service restarts.")
    past = dataclasses.replace(view, params={**view.params, "days": -1, "renewed": False}) if dataclasses.is_dataclass(view) \
        else view.model_copy(update={"params": {**view.params, "days": -1, "renewed": False}})
    assert summary(past, Language.ZH_TW) == "illumio-ops 網頁介面的憑證已在 2027-01-02 到期。"
