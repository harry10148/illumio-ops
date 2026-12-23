"""TCP／TLS syslog transport 共用的連線存活偵測與 graceful close。

兩個在 loopback 實測過的遺失情境：

1. 對端已送 FIN（重啟、閒置逾時）後，第一個 sendall() 仍回報成功——資料進了
   本機 kernel buffer，對端 kernel 收到後回 RST 丟掉。送出前偵測對端是否已關閉，
   已關閉就先重連。
2. TLS 1.3 server 在握手後會送 session ticket。client 從不讀，close() 時接收
   buffer 裡還有未讀資料，kernel 就送 RST 而不是 FIN；對端 kernel 收到 RST 會
   丟掉它還沒交給應用程式的資料——也就是這一批的尾段。graceful close 先關寫端、
   把對端送來的東西讀乾淨，再關 socket。
"""
from __future__ import annotations

import select
import socket
import ssl
import threading
import time
from abc import abstractmethod

from loguru import logger

from illumio_ops.siem.transports.base import (
    CONNECT_TIMEOUT,
    Transport,
    bare_host,
)


def peer_closed(sock: socket.socket) -> bool:
    """對端是否已關閉連線（收到 FIN／RST）。不阻塞。"""
    return peer_state(sock) != "open"


def peer_state(sock: socket.socket) -> str:
    """"open"、"closed"（對端送 FIN：它關閉前收到的都讀完了）或 "reset"（有資料沒被讀走就關了）。不阻塞。

    可讀時把對端送來的資料讀掉（syslog server 不會送應用資料；TLS 的
    session ticket 由 ssl 模組在 recv 內部消化）。讀到 EOF 代表對端已關閉。
    """
    try:
        # poll, not select: select() refuses a descriptor numbered 1024 or above (FD_SETSIZE), and that refusal
        # read as "peer closed" — in a process holding that many files every send dropped a live connection.
        poller = select.poll()
        poller.register(sock, select.POLLIN)
        readable = poller.poll(0)
    except (OSError, ValueError):  # the socket is already closed on our side (fileno() is -1)
        return "reset"
    pending = sock.pending() if isinstance(sock, ssl.SSLSocket) else 0
    if not readable and not pending:
        return "open"
    previous_timeout = sock.gettimeout()
    sock.setblocking(False)
    try:
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                return "closed"
    except (ssl.SSLWantReadError, ssl.SSLWantWriteError, BlockingIOError, InterruptedError):
        return "open"
    except (ssl.SSLError, OSError):
        return "reset"
    finally:
        try:
            sock.settimeout(previous_timeout)
        except OSError:
            pass


def graceful_close(sock: socket.socket, linger_seconds: float = 2.0) -> None:
    """關寫端 → 讀到對端 EOF（或 linger 到期）→ close。

    對端在這段期間回 RST 代表這條連線上的資料不保證送達：拋出 OSError，
    呼叫端不得把這一批標成已送出。linger 到期而對端仍未關閉不算失敗——
    資料已交給 kernel，且接收 buffer 已讀乾淨，close() 會送 FIN 而非 RST。
    """
    try:
        # SSLSocket.shutdown() 會先拆掉 TLS 層再對底層 socket shutdown，之後的
        # recv 讀的是原始 bytes——這裡只需要把它們讀掉，不需要解密。
        sock.shutdown(socket.SHUT_WR)
        deadline = time.monotonic() + linger_seconds
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock.settimeout(remaining)
            try:
                chunk = sock.recv(4096)
            except TimeoutError:
                break
            if not chunk:
                break
    finally:
        try:
            sock.close()
        except OSError:
            pass


def frame_payload(payload: str, framing: str = "lf") -> bytes:
    """依 framing 把一筆訊息編成要送上 stream 的 bytes。

    lf：訊息 + 換行。octet_counting（RFC 6587 §3.4.1／RFC 5425 §4.3）：
    「位元組長度 + 空白 + 訊息」，訊息內含換行也不會被接收端切成兩筆。
    """
    data = payload.encode("utf-8")
    if framing == "octet_counting":
        return str(len(data)).encode("ascii") + b" " + data
    return data + b"\n"


class StreamTransport(Transport):
    """Syslog over a connection (TCP, TLS). One connection carries a batch, and finish_batch confirms it with a graceful
    close. A connection lost in the middle takes what it had not delivered with it: the batch is then reported as not
    confirmed, so that all of it is sent again (at least once). Until 6.27.0 the rest went over a new connection and the
    whole batch counted as sent: a receiver restarting during a batch of 100 kept 40."""

    def __init__(self, host: str, port: int, timeout: float, framing: str) -> None:
        self._host, self._port, self._timeout, self._framing = host, port, timeout, framing
        self._sock: socket.socket | None = None
        self._unconfirmed = 0  # records this connection carried
        self._lost: str | None = None  # a connection of this batch went with records it may not have delivered
        self._lock = threading.Lock()

    @abstractmethod
    def _open(self) -> socket.socket:
        """A connected socket, or an exception with nothing left open."""

    def _reach(self) -> socket.socket:
        """A TCP connection to the first of the host's addresses that answers, IPv4 or IPv6."""
        sock = socket.create_connection((bare_host(self._host), self._port), timeout=min(self._timeout, CONNECT_TIMEOUT))
        sock.settimeout(self._timeout)
        return sock

    def _connect(self) -> socket.socket:
        self._sock, self._unconfirmed = self._open(), 0
        return self._sock

    def send(self, payload: str) -> None:
        data = frame_payload(payload, self._framing)
        with self._lock:
            if self._sock is not None and (state := peer_state(self._sock)) != "open":
                # After the peer closed, the first sendall() still "succeeds" and the data is lost: reconnect first.
                logger.info("syslog peer {}:{} closed the connection ({}), reconnecting", self._host, self._port, state)
                if state == "closed" and self._unconfirmed:
                    try:  # closed after reading: what it had been sent before is confirmed the way a batch's end is
                        sock, self._sock = self._sock, None
                        graceful_close(sock)
                    except OSError as exc:
                        self._lose(f"{type(exc).__name__}: {exc}")
                else:
                    self._drop("the peer reset the connection")
            sock = self._sock or self._connect()
            try:
                sock.sendall(data)
            except OSError as exc:  # ssl.SSLError is one
                logger.warning("syslog connection to {}:{} lost, reconnecting", self._host, self._port)
                self._drop(f"{type(exc).__name__}: {exc}")
                self._connect().sendall(data)
            self._unconfirmed += 1

    def _drop(self, why: str) -> None:
        """Close a broken connection; what it carried may not have arrived (raises then)."""
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        self._sock = None
        if self._unconfirmed:
            self._lose(why)

    def _lose(self, why: str) -> None:
        self._unconfirmed = 0
        self._lost = f"connection lost during the batch ({why})"
        raise ConnectionResetError(self._lost)

    def finish_batch(self) -> None:
        """Confirm the batch reached the peer: graceful close, OSError when the peer resets or did during the batch."""
        with self._lock:
            lost, self._lost, self._unconfirmed = self._lost, None, 0
            sock, self._sock = self._sock, None
            if sock is not None:
                graceful_close(sock)
            if lost is not None:
                raise ConnectionResetError(lost)

    def close(self) -> None:
        with self._lock:
            sock, self._sock = self._sock, None
            if sock is not None:
                try:
                    graceful_close(sock)
                except OSError as exc:
                    logger.warning("syslog close was not graceful: {}", exc)
