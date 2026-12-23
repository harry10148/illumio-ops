import pytest
import requests
import responses as responses_lib


@responses_lib.activate
def test_hec_sends_post_with_token():
    from illumio_ops.siem.transports.splunk_hec import SplunkHECTransport
    responses_lib.add(
        responses_lib.POST,
        "https://splunk.example.com/services/collector/event",
        json={"text": "Success", "code": 0},
        status=200,
    )
    tr = SplunkHECTransport("https://splunk.example.com", token="mytoken", verify_tls=False)
    tr.send("test event payload")
    tr.finish_batch()
    assert len(responses_lib.calls) == 1
    assert "Splunk mytoken" in responses_lib.calls[0].request.headers["Authorization"]


@responses_lib.activate
def test_hec_raises_on_400():
    from illumio_ops.siem.transports.splunk_hec import SplunkHECTransport
    responses_lib.add(
        responses_lib.POST,
        "https://splunk.example.com/services/collector/event",
        json={"text": "Invalid token", "code": 4},
        status=400,
    )
    tr = SplunkHECTransport("https://splunk.example.com", token="bad", verify_tls=False)
    with pytest.raises(requests.HTTPError):
        tr.send("payload")
        tr.finish_batch()


@responses_lib.activate
def test_hec_retries_on_503():
    from illumio_ops.siem.transports.splunk_hec import SplunkHECTransport
    # First two attempts fail with 503, third succeeds
    for _ in range(2):
        responses_lib.add(
            responses_lib.POST,
            "https://splunk.example.com/services/collector/event",
            status=503,
        )
    responses_lib.add(
        responses_lib.POST,
        "https://splunk.example.com/services/collector/event",
        json={"text": "Success", "code": 0},
        status=200,
    )
    tr = SplunkHECTransport("https://splunk.example.com", token="tok", verify_tls=False)
    tr.send("retry payload")
    tr.finish_batch()
    assert len(responses_lib.calls) == 3


@responses_lib.activate
def test_hec_send_record_carries_event_time():
    """沒帶 time 時 Splunk 以收到時間為事件時間；send_record 必須帶上記錄時間。"""
    import json as _json

    from illumio_ops.siem.transports.splunk_hec import SplunkHECTransport
    responses_lib.add(responses_lib.POST,
                      "https://splunk.example.com/services/collector/event",
                      json={"text": "Success", "code": 0}, status=200)
    tr = SplunkHECTransport("https://splunk.example.com", token="t", verify_tls=False)
    tr.send_record('{"a": 1}', event_time=1757559845.123)
    tr.finish_batch()
    body = _json.loads(responses_lib.calls[0].request.body)
    assert body["time"] == 1757559845.123
    assert body["event"] == {"a": 1}


def test_hec_uses_ca_bundle_when_verifying():
    """tls_ca_bundle 舊版沒有傳進 HEC：私有 CA 簽發的 Splunk 只能關掉驗證。"""
    from illumio_ops.siem.transports.splunk_hec import SplunkHECTransport
    tr = SplunkHECTransport("https://splunk.example.com", token="t",
                            verify_tls=True, ca_bundle="/etc/ssl/private-ca.pem")
    assert tr._verify == "/etc/ssl/private-ca.pem"
    off = SplunkHECTransport("https://splunk.example.com", token="t",
                             verify_tls=False, ca_bundle="/etc/ssl/private-ca.pem")
    assert off._verify is False


def test_hec_retries_only_when_event_was_not_accepted():
    """500/502/504 與讀取逾時時事件可能已進 Splunk，urllib3 不得自動重送（會重複）。"""
    from illumio_ops.siem.transports.splunk_hec import SplunkHECTransport
    tr = SplunkHECTransport("https://splunk.example.com", token="t", verify_tls=False)
    retry = tr._session.get_adapter("https://splunk.example.com").max_retries
    assert set(retry.status_forcelist) == {429, 503}
    assert retry.read == 0




# ── many events in a POST, and time kept for the others (6.28.0) ──

@responses_lib.activate
def test_hec_sends_a_batch_as_one_post():
    import json as _json

    from illumio_ops.siem.transports.splunk_hec import BATCH_BYTES, SplunkHECTransport
    responses_lib.add(responses_lib.POST, "https://splunk.example.com/services/collector/event", json={"code": 0}, status=200)
    tr = SplunkHECTransport("https://splunk.example.com", token="t", verify_tls=False)
    for i in range(300):
        tr.send_record(_json.dumps({"n": i, "名": "值"}), event_time=1.0)
    assert len(responses_lib.calls) == 0
    tr.finish_batch()
    [call] = responses_lib.calls
    assert [_json.loads(x)["event"]["n"] for x in call.request.body.decode().split("\n")] == list(range(300))
    for _ in range(3):  # what does not fit in one POST is sent as it fills up
        tr.send_record("x" * (BATCH_BYTES // 2 + 1))
    tr.finish_batch()
    assert len(responses_lib.calls) == 4


def test_a_splunk_that_does_not_answer_costs_seconds_not_the_whole_run(monkeypatch):
    from illumio_ops.siem.transports.splunk_hec import SplunkHECTransport
    tr = SplunkHECTransport("https://splunk.example.com", token="t")
    retry = tr._session.get_adapter("https://x").max_retries
    assert (retry.connect, retry.respect_retry_after_header) == (0, False)
    seen = {}

    def post(url, **kw):
        seen.update(kw)
        raise requests.ConnectTimeout("no answer")
    monkeypatch.setattr(tr._session, "post", post)
    tr.send("x")
    with pytest.raises(OSError):
        tr.finish_batch()
    assert seen["timeout"][0] <= 5


@pytest.mark.parametrize(("host", "url"), [("::1", "https://[::1]:8088"), ("[::1]", "https://[::1]:8088"),
                                           ("splunk.example", "https://splunk.example:8088")])
def test_hec_address(host, url):
    from illumio_ops.siem.transports.splunk_hec import hec_endpoint
    assert hec_endpoint(host, 8088) == url
