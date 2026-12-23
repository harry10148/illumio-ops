from __future__ import annotations

from abc import ABC, abstractmethod

# Seconds to wait for a connection. What does not answer by then is down for this run: the others have to go too.
CONNECT_TIMEOUT = 5.0


def bare_host(host: str) -> str:
    """An IPv6 address without the brackets it may be written in."""
    return host[1:-1] if host.startswith("[") and host.endswith("]") else host


class Transport(ABC):
    batches = False  # sends when the batch is finished: a refusal is then of the batch, not of the record just given
    each = False     # with batches: one by one for now

    @abstractmethod
    def send(self, payload: str) -> None:
        """Send payload string. Raises on unrecoverable error."""

    def send_record(self, payload: str, event_time: float | None = None) -> None:
        """Send one record. event_time: the record's own time, epoch seconds.

        Ignored by default (syslog carries the time in the header / CEF rt); a transport that sends the time
        separately (Splunk HEC's `time`) overrides this."""
        self.send(payload)

    def finish_batch(self) -> None:
        """Confirm the batch reached the peer (stream transports: graceful close, raising OSError on a reset)."""

    def close(self) -> None:
        """Optional teardown."""
