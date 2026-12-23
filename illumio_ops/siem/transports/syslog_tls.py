from __future__ import annotations

import ssl

from loguru import logger

from illumio_ops.siem.transports._stream import StreamTransport
from illumio_ops.siem.transports.base import bare_host


class SyslogTLSTransport(StreamTransport):
    def __init__(self, host: str, port: int, tls_verify: bool = True, ca_bundle: str | None = None,
                 timeout: float = 10.0, framing: str = "lf") -> None:
        super().__init__(host, port, timeout, framing)
        self._tls_verify = tls_verify
        self._ca_bundle = ca_bundle

    def _open(self) -> ssl.SSLSocket:
        if self._ca_bundle:
            # Trust the operator's bundle only: cafile makes create_default_context skip the system store, whereas
            # load_verify_locations on a default context would add it on top of every public CA.
            ctx = ssl.create_default_context(cafile=self._ca_bundle)
        else:
            ctx = ssl.create_default_context()
        if not self._tls_verify:
            logger.warning("TLS verification disabled — plaintext risk")
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        raw = self._reach()
        try:
            return ctx.wrap_socket(raw, server_hostname=bare_host(self._host))
        except Exception:
            raw.close()
            raise
