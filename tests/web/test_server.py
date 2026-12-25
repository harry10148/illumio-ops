"""The real cheroot server: refused peers get a TCP reset before TLS or HTTP."""
import http.client
import socket
import ssl
import subprocess
import sys
import threading
import time

import pytest
from flask import Flask, request

from illumio_ops import tls
from illumio_ops.web.server import serve
from tests.test_tls import _tls


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
def run_server(tmp_path):
    started = []

    def start(allowed, use_tls=False):
        app = Flask("t")
        app.add_url_rule("/x", "x", lambda: "hello")
        app.add_url_rule("/size", "size", lambda: str(len(request.get_data())), methods=["POST"])
        port = _free_port()
        ctx = None
        if use_tls:
            cert, key = tls.ensure_self_signed(tmp_path, _tls())
            ctx = tls.build_ssl_context(_tls())
            ctx.load_cert_chain(cert, key)
        stop = threading.Event()
        th = threading.Thread(target=serve, args=(app, "127.0.0.1", port, ctx, stop),
                              kwargs={"peer_allowed": allowed}, daemon=True)
        th.start()
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.05)
        started.append((stop, th))
        return port

    yield start
    for stop, th in started:
        stop.set()
        th.join(timeout=10)


def _raw_exchange(port: int, payload: bytes) -> bytes:
    # Under load the server's RST can land before the client's connect() completes,
    # so a reset at connect time is the same outcome: no HTTP bytes.
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=3)
    except ConnectionResetError:
        return b""
    got = b""
    try:
        s.sendall(payload)
        while True:
            chunk = s.recv(4096)
            if not chunk:
                break
            got += chunk
    except (ConnectionResetError, BrokenPipeError):
        pass
    finally:
        s.close()
    return got


def test_allowed_peer_gets_http(run_server):
    port = run_server(lambda ip: True)
    got = _raw_exchange(port, b"GET /x HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
    assert got.startswith(b"HTTP/1.1 200") and b"hello" in got
    assert b"Server: Web" in got  # no cheroot version banner


@pytest.mark.parametrize("payload", [
    b"GET /x HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n",
    b"POST /x HTTP/1.1\r\nHost: x\r\nExpect: 100-continue\r\nContent-Length: 2\r\n\r\n",
])
def test_refused_peer_gets_zero_http_bytes(run_server, payload):
    port = run_server(lambda ip: False)
    assert _raw_exchange(port, payload) == b""


def test_refused_peer_gets_no_tls_handshake(run_server):
    port = run_server(lambda ip: False, use_tls=True)
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with (pytest.raises((ssl.SSLError, ConnectionResetError, OSError)),
          socket.create_connection(("127.0.0.1", port), timeout=3) as raw,
          ctx.wrap_socket(raw, server_hostname="localhost")):
        pass


def test_allowed_peer_tls_works(run_server):
    port = run_server(lambda ip: True, use_tls=True)
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with socket.create_connection(("127.0.0.1", port), timeout=3) as raw, \
            ctx.wrap_socket(raw, server_hostname="localhost") as s:
        s.sendall(b"GET /x HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        assert s.recv(4096).startswith(b"HTTP/1.1 200")


def test_server_keeps_serving_after_refusals(run_server):
    state = {"refuse": False}  # a switch, not a countdown: late readiness probes must not consume it
    port = run_server(lambda ip: not state["refuse"])
    state["refuse"] = True
    request = b"GET /x HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n"
    assert _raw_exchange(port, request) == b""
    assert _raw_exchange(port, request) == b""
    state["refuse"] = False
    assert _raw_exchange(port, request).startswith(b"HTTP/1.1 200")


def _open(port: int, **kw) -> http.client.HTTPSConnection:
    return http.client.HTTPSConnection("127.0.0.1", port, context=ssl._create_unverified_context(), timeout=15, **kw)


def _ask(port: int, path: str = "/x") -> tuple[float, bytes]:
    c, start = _open(port), time.monotonic()
    c.request("GET", path)
    body = c.getresponse().read()
    c.close()
    return time.monotonic() - start, body


def test_clients_that_say_nothing_do_not_hold_up_the_others(run_server):
    """A port scan, a load balancer's check, a phone that lost its network: each of these held everybody for ten
    seconds, the time cheroot gives a TLS handshake in the loop that accepts connections."""
    port = run_server(lambda _ip: True, use_tls=True)
    silent = [socket.create_connection(("127.0.0.1", port), timeout=5) for _ in range(30)]
    begun = [socket.create_connection(("127.0.0.1", port), timeout=5) for _ in range(4)]
    for s in begun:
        s.sendall(b"\x16\x03\x01")  # the start of a handshake that never goes on: a worker's, not the loop's
    time.sleep(0.2)
    took, body = _ask(port)
    assert body == b"hello" and took < 3
    for s in (*silent, *begun):
        s.close()


def test_connections_a_browser_opened_ahead_do_not_hold_the_workers(run_server):
    port = run_server(lambda _ip: True, use_tls=True)
    ahead = []
    for _ in range(12):  # more than there are workers
        c = _open(port)
        c.connect()
        ahead.append(c)
    took, body = _ask(port)
    assert body == b"hello" and took < 3
    ahead[0].request("GET", "/x")  # and each of them still answers when it is used
    assert ahead[0].getresponse().read() == b"hello"
    for c in ahead:
        c.close()


def test_a_tls_connection_is_used_again_and_takes_a_large_body(run_server):
    port = run_server(lambda _ip: True, use_tls=True)
    c = _open(port)
    c.request("GET", "/x")
    first = c.getresponse()
    assert first.read() == b"hello" and first.getheader("Connection") != "close"
    sock = c.sock
    c.request("POST", "/size", body=b"a" * 3_000_000)
    assert c.getresponse().read() == b"3000000"
    assert c.sock is sock, "the connection was not kept"
    c.close()


def _plain(port: int, payload: bytes) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
        s.sendall(payload)
        got = b""
        while part := s.recv(4096):
            got += part
        return got


@pytest.mark.parametrize("method", [b"GET", b"HEAD"])
def test_plain_http_is_sent_to_the_same_address_over_tls(run_server, method):
    port = run_server(lambda _ip: True, use_tls=True)
    got = _plain(port, method + b" /alerts/7?a=b%20c HTTP/1.1\r\nHost: ops.example.com:5001\r\nAccept: */*\r\n\r\n")
    assert got.startswith(b"HTTP/1.1 307 ")
    assert b"\r\nLocation: https://ops.example.com:5001/alerts/7?a=b%20c\r\n" in got
    assert b"Cache-Control: no-store" in got  # and not a permanent one: TLS can be turned off again
    assert got.endswith(b"\r\n\r\n")


@pytest.mark.parametrize("request_", [
    b"POST /api/auth/login HTTP/1.1\r\nHost: ops:5001\r\nContent-Length: 20\r\n\r\n" + b"x" * 20,  # sent in clear: refused
    b"GET /x HTTP/1.1\r\n\r\n",                                            # names no host to send it to
    b"GET /x HTTP/1.1\r\nHost: a b\r\n\r\n",
    b"GET /x HTTP/1.1\r\nHost: evil.example/@ops\r\n\r\n",
    b"GET http://other.example/ HTTP/1.1\r\nHost: ops:5001\r\n\r\n",
])
def test_other_plain_requests_are_told_and_sent_nowhere(run_server, request_):
    port = run_server(lambda _ip: True, use_tls=True)
    got = _plain(port, request_)
    assert got.startswith(b"HTTP/1.1 400 ") and b"Location" not in got


def test_what_is_not_http_gets_no_answer(run_server):
    port = run_server(lambda _ip: True, use_tls=True)
    assert _raw_exchange(port, b"SSH-2.0-OpenSSH_9.6\r\n\r\n") == b""
    assert _ask(port)[1] == b"hello"


def test_a_refused_peer_is_not_sent_on_either(run_server):
    port = run_server(lambda _ip: False, use_tls=True)
    assert _raw_exchange(port, b"GET /x HTTP/1.1\r\nHost: ops:5001\r\n\r\n") == b""


@pytest.mark.parametrize("opening", [
    b"GET /x HTTP/1.1\r\nHost: ops:5001\r\n\r\n",   # answered at once, and it goes on sending
    b"GET /x HTTP/1.1\r\nX: ",                      # a head that never ends
    b"\x16\x03\x01\x7f\xff",                       # a handshake that never ends
])
def test_clients_that_keep_sending_give_the_workers_back(run_server, opening):
    """Nobody has signed in yet: more of these than there are workers, each dripping a byte every few milliseconds."""
    port = run_server(lambda _ip: True, use_tls=True)
    # from a process of their own: a thread of this one does not get to send often enough beside the server's
    code = ("import socket,sys,time\n"
            f"cs=[socket.create_connection(('127.0.0.1',{port}),timeout=5) for _ in range(12)]\n"
            f"[c.sendall({opening!r}) for c in cs]; print('on',flush=True)\n"
            "while cs:\n"
            "  for c in list(cs):\n"
            "    try: c.sendall(b'a')\n"
            "    except OSError: cs.remove(c)\n"
            "  time.sleep(0.002)\n")
    drip = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    assert drip.stdout is not None and drip.stdout.readline() == "on\n"
    time.sleep(0.3)
    try:
        took, body = _ask(port)
    finally:
        drip.kill()
        drip.wait()
    assert body == b"hello" and took < 9
