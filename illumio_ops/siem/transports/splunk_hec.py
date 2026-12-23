from __future__ import annotations

import json
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from illumio_ops.siem.transports.base import CONNECT_TIMEOUT, Transport, bare_host

# One POST carries many events (Splunk reads them one after another). Splunk Cloud takes 1 MB; well under it.
BATCH_BYTES = 512 * 1024


class SplunkHECTransport(Transport):
    """Events are gathered and sent together: with a POST each, 20 ms of distance held a destination to 47 a second
    (6.28.0). finish_batch sends what is left. each=True goes back to one POST an event, to tell which one Splunk
    refuses."""
    batches = True

    def __init__(self, endpoint: str, token: str, verify_tls: bool = True, sourcetype: str = "illumio_ops",
                 timeout: float = 10.0, ca_bundle: str | None = None) -> None:
        self._endpoint = endpoint.rstrip("/") + "/services/collector/event"
        self._token = token
        self._verify: bool | str = ca_bundle if (verify_tls and ca_bundle) else verify_tls
        self._sourcetype = sourcetype
        self._timeout = timeout
        self._session: requests.Session | None = self._build_session()
        self._waiting: list[bytes] = []
        self._size = 0
        self.each = False

    def _build_session(self) -> requests.Session:
        s = requests.Session()
        # POST is resent automatically only when it surely was not taken: 429 and 503 (HEC queue full). A connect
        # failure is the next run's: three tries of ten seconds each used up the time of every destination after this
        # one. Retry-After is not waited for either: it can ask for an hour.
        retry = Retry(total=2, connect=0, read=0, status=2, backoff_factor=0.5, status_forcelist=[429, 503],
                      allowed_methods=["POST"], respect_retry_after_header=False)
        adapter = HTTPAdapter(max_retries=retry)
        s.mount("https://", adapter)
        s.mount("http://", adapter)
        s.headers.update({"Authorization": f"Splunk {self._token}", "Content-Type": "application/json"})
        return s

    def send(self, payload: str) -> None:
        self.send_record(payload)

    def send_record(self, payload: str, event_time: float | None = None) -> None:
        event_data: Any
        try:
            event_data = json.loads(payload)
        except (ValueError, TypeError):
            event_data = payload  # CEF and other non-JSON formats stay as string
        body: dict[str, Any] = {"event": event_data, "sourcetype": self._sourcetype}
        # /services/collector/event takes no time from the content: without `time` a backlog or a DLQ resend
        # lands at the time it was received.
        if event_time is not None:
            body["time"] = round(float(event_time), 3)
        event = json.dumps(body, ensure_ascii=False).encode("utf-8")
        if self._waiting and self._size + len(event) > BATCH_BYTES:
            self._flush()
        self._waiting.append(event)
        self._size += len(event)
        if self.each:
            self._flush()

    def _flush(self) -> None:
        if not self._waiting:
            return
        data, self._waiting, self._size = b"\n".join(self._waiting), [], 0
        if self._session is None:
            self._session = self._build_session()
        resp = self._session.post(self._endpoint, data=data, verify=self._verify,
                                  timeout=(CONNECT_TIMEOUT, self._timeout))
        resp.raise_for_status()

    def finish_batch(self) -> None:
        self._flush()

    def close(self) -> None:
        self._waiting, self._size = [], 0  # not confirmed: they are sent again
        if self._session is not None:
            try:
                self._session.close()
            finally:
                self._session = None


def hec_endpoint(host: str, port: int) -> str:
    name = bare_host(host)
    return f"https://[{name}]:{port}" if ":" in name else f"https://{name}:{port}"
