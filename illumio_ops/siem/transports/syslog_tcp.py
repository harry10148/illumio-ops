from __future__ import annotations

import socket

from illumio_ops.siem.transports._stream import StreamTransport


class SyslogTCPTransport(StreamTransport):
    def __init__(self, host: str, port: int, timeout: float = 10.0, framing: str = "lf") -> None:
        super().__init__(host, port, timeout, framing)

    def _open(self) -> socket.socket:
        return self._reach()
