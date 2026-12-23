from __future__ import annotations

import socket

from illumio_ops.siem.transports._stream import StreamTransport


class SyslogTCPTransport(StreamTransport):
    def __init__(self, host: str, port: int, timeout: float = 10.0, framing: str = "lf") -> None:
        super().__init__(host, port, timeout, framing)

    def _open(self) -> socket.socket:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(self._timeout)
        try:
            s.connect((self._host, self._port))
        except Exception:
            s.close()  # don't leak the fd
            raise
        return s
