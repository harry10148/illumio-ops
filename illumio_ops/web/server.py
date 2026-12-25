"""cheroot server. Refused peers are dropped at accept time with a TCP reset: before the
TLS handshake and before cheroot parses or answers anything (including the
`100 Continue` it would send for `Expect: 100-continue`).

A connection is given to a worker once its client has sent something, and the worker does the TLS handshake (6.31.0).
cheroot does it in the loop that accepts connections: one client that connected and said nothing (a port scan, a load
balancer's check, a phone that lost its network) kept everybody else waiting for ten seconds, three of them for thirty."""
from __future__ import annotations

import re
import select
import socket
import ssl
import struct
import threading
import time
from collections.abc import Callable
from typing import Any

from cheroot import errors, wsgi
from cheroot.server import HTTPConnection
from cheroot.ssl.builtin import BuiltinSSLAdapter
from flask import Flask
from loguru import logger

_TLS_NOISE = ("SSLV3_ALERT", "UNEXPECTED_EOF_WHILE_READING")
# What a client may take over the TLS handshake, or over the head of a plain request, once it has begun: it holds one of
# the workers meanwhile.
SETUP_SECONDS = 5.0
# Idle connections kept open for the next request. A browser holds six, and cheroot's ten were used up by the second
# one: every answer after that closed its connection, and every request paid for a handshake.
KEPT_OPEN = 200
# Requests answered at once. More than may wait for something outside (contract.WAITING_AT_ONCE), or the pages that wait
# for nothing would find no worker while a slow PCE is being asked.
WORKERS = 24
_TLS_HANDSHAKE = b"\x16"  # the first byte a TLS client sends
_HEAD_BYTES, _DRAIN_BYTES = 8192, 65536
_HOST = re.compile(rb"([A-Za-z0-9.\-]{1,253}|\[[0-9A-Fa-f:.]{2,45}\])(:[0-9]{1,5})?")
_TARGET = re.compile(rb"/[\x21-\x7e]*")


class _FilteringListener:
    """Stands in for the listening socket; cheroot reads server.socket at every accept."""

    def __init__(self, inner: socket.socket, peer_allowed: Callable[[str], bool]) -> None:
        self._inner = inner
        self._peer_allowed = peer_allowed

    def accept(self) -> tuple[socket.socket, Any]:
        conn, addr = self._inner.accept()
        peer = addr[0] if isinstance(addr, tuple) else ""
        try:
            allowed = self._peer_allowed(peer)
        except Exception:  # noqa: BLE001 - an allowlist failure must fail closed, never crash the loop
            logger.exception("allowlist check failed; refusing the connection")
            allowed = False
        if allowed:
            return conn, addr
        logger.warning("refused a connection from a non-allowlisted address")
        try:
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        finally:
            conn.close()  # SO_LINGER 0: the kernel sends RST, not FIN
        raise TimeoutError("refused peer")  # cheroot treats a timeout as "no new connection"

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class _HardenedSSLAdapter(BuiltinSSLAdapter):
    """Use our pre-built context; BuiltinSSLAdapter.__init__ would build its own."""

    def __init__(self, ctx: ssl.SSLContext) -> None:
        super(BuiltinSSLAdapter, self).__init__("", "")
        self.context = ctx
        self._server_env: dict[str, str] = {}

    def wrap(self, sock: socket.socket) -> tuple[ssl.SSLSocket, dict[str, Any]]:
        """Called by the loop that accepts connections: nothing here waits for the client (see _Connection)."""
        try:
            return self.context.wrap_socket(sock, server_side=True, do_handshake_on_connect=False), {}
        except OSError as exc:  # gone again already
            raise errors.FatalSSLAlert(*exc.args) from exc


def _plain_answer(head: bytes) -> bytes | None:
    """What a client that speaks plain HTTP to the TLS port is told: a browser given the address without https:// is
    sent to the same address with it. None for what is not HTTP. cheroot's own answer never arrived (the failed
    handshake had taken the socket from it) and the browser said the connection was reset."""
    line, *rest = head.split(b"\r\n")
    parts = line.split(b" ")
    if len(parts) != 3 or not parts[2].startswith(b"HTTP/1."):
        return None
    method, target, _ = parts
    host = next((h[5:].strip() for h in rest if h[:5].lower() == b"host:"), b"")
    if method in (b"GET", b"HEAD") and _HOST.fullmatch(host) and _TARGET.fullmatch(target):
        # not a permanent one: a browser keeps those, and TLS can be turned off again
        first = b"307 Temporary Redirect\r\nLocation: https://" + host + target
    else:
        first = b"400 Bad Request"
    return b"HTTP/1.1 " + first + b"\r\nCache-Control: no-store\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"


def _answer_plain(sock: socket.socket) -> None:
    """Reads the request's head and answers it, on the connection under the TLS that was never set up. Both reads end
    at their time and size whatever the client does: it holds a worker, and nobody has signed in yet."""
    raw = socket.socket

    def read(until: float, limit: int) -> bytes:
        left = until - time.monotonic()
        if left <= 0:
            raise TimeoutError("the client is still sending")
        sock.settimeout(left)
        return raw.recv(sock, limit)

    head, until = b"", time.monotonic() + SETUP_SECONDS
    while b"\r\n\r\n" not in head and len(head) < _HEAD_BYTES and (more := read(until, _HEAD_BYTES - len(head))):
        head += more
    answer = _plain_answer(head)
    if answer is None:
        return
    sock.settimeout(SETUP_SECONDS)
    raw.sendall(sock, answer)
    raw.shutdown(sock, socket.SHUT_WR)
    # Closed with something of the client's unread, the answer could be lost to a reset.
    drained, until = 0, time.monotonic() + 1
    while drained < _DRAIN_BYTES and (more := read(until, _HEAD_BYTES)):
        drained += len(more)


def _waiting(sock: ssl.SSLSocket) -> bool:
    """Whether something from the client can be read now."""
    poll = select.poll()
    poll.register(sock, select.POLLIN)
    return sock.pending() > 0 or bool(poll.poll(0))


class _Connection(HTTPConnection):
    secured = False

    def communicate(self) -> bool:
        if self.server.ssl_adapter is not None and not self.secured:
            if not self._secure():
                return False
            if not _waiting(self.socket):
                return True  # a browser opens connections ahead of use: this one waits without a worker
        return bool(super().communicate())  # type: ignore[no-untyped-call]

    def _secure(self) -> bool:
        sock = self.socket
        try:
            sock.settimeout(SETUP_SECONDS)
            first = socket.socket.recv(sock, 1, socket.MSG_PEEK)
            if first != _TLS_HANDSHAKE:
                if first:
                    _answer_plain(sock)
                return False
            sock.do_handshake()
            sock.settimeout(self.server.timeout)
        except OSError as exc:  # ssl.SSLError is one
            self.server.error_log(f"Client {self.remote_addr} lost while TLS was set up: {exc}")
            return False
        self.ssl_env = self.server.ssl_adapter.get_environ(sock)
        self.secured = True
        return True


class _Server(wsgi.Server):
    ConnectionClass = _Connection

    def process_conn(self, conn: _Connection) -> None:
        """A new connection waits for its client's first bytes among the idle ones, not in a worker's hands."""
        if conn.last_used is None:
            self._connections.put(conn)  # type: ignore[attr-defined]  # cheroot's connection manager
        else:
            super().process_conn(conn)

    def error_log(self, msg: str = "", level: int = 20, traceback: bool = False) -> None:
        if not any(k in str(msg) for k in _TLS_NOISE):  # handshake noise from scanners and closed tabs
            super().error_log(msg, level, traceback)


def serve(app: Flask, host: str, port: int, ssl_ctx: ssl.SSLContext | None, stop: threading.Event, *,
          peer_allowed: Callable[[str], bool] = lambda _ip: True) -> None:
    server = _Server((host, port), app, numthreads=WORKERS)
    server.server_name = "Web"  # no cheroot version in the Server header (5.x L-13)
    server.keep_alive_conn_limit = KEPT_OPEN
    if ssl_ctx is not None:
        server.ssl_adapter = _HardenedSSLAdapter(ssl_ctx)
    server.prepare()
    server.socket = _FilteringListener(server.socket, peer_allowed)

    def stopper() -> None:
        stop.wait()
        server.stop()

    threading.Thread(target=stopper, name="server-stopper", daemon=True).start()
    logger.info("serving on {}:{} ({})", host, port, "https" if ssl_ctx else "http")
    try:
        server.serve()
    finally:
        stop.set()
        server.stop()
