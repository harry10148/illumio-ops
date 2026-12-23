"""The dispatcher: one message per channel per run, retries with backoff, a channel cooling down after
repeated failures, and every outcome visible on the alert."""
from datetime import timedelta

import pytest

from illumio_ops.domain.alerting import Confidence, Trigger
from illumio_ops.domain.values import AlertRuleType, ChannelKind, Severity
from illumio_ops.services.alerts import dispatch
from illumio_ops.services.alerts.channels import SendResult
from illumio_ops.services.alerts.dispatch import run_dispatch, send_test
from illumio_ops.services.shell import status as shell_status
from illumio_ops.store import alerts as store
from tests.services.collect.conftest import NOW, PCE, configured_ctx, minutes


class FakeSend:
    def __init__(self):
        self.calls: list[tuple[ChannelKind, str]] = []
        self.result = SendResult(ok=True, error=None)

    def __call__(self, kind, cfg, rendered, *, timeout=10.0):
        self.calls.append((kind, rendered.text))
        return self.result


@pytest.fixture
def fake(monkeypatch):
    f = FakeSend()
    monkeypatch.setattr(dispatch, "send", f)
    return f


def enable(ctx, *names):
    def mutate(d):
        ch = d["alerts"]["channels"]
        if "line" in names:
            ch["line"].update(enabled=True, access_token="t", target_id="U1")
        if "webhook" in names:
            ch["webhook"].update(enabled=True, url="https://hook.example/x")
    ctx.settings.update(ctx.settings.current().revision, mutate)


def alert(ctx, i=1, channels=("line",)):
    t = Trigger(rule_id="a" * 32, rule_type=AlertRuleType.SYSTEM, subject_key=f"s{i}", severity=Severity.HIGH,
                first_seen=NOW, last_seen=NOW, late=False, message_key="alert_system_disk_low",
                params={"free": "1 GB", "warn": "10 GB"}, facts={}, evidence=None, confidence=Confidence())
    with ctx.db() as conn:
        return store.insert_alert(conn, pce_url=PCE["url"], org_id=PCE["org_id"], rule_name="disk", pack_key=None,
                                  trigger=t, at=NOW, channels=list(channels), hold=None)


def statuses(ctx, alert_id):
    with ctx.db() as conn:
        return [(d["channel"], d["status"], d["attempts"]) for d in store.deliveries(conn, [alert_id])]


@pytest.fixture
def ctx(tmp_path):
    return configured_ctx(tmp_path)


def test_batches_per_channel(ctx, fake):
    enable(ctx, "line", "webhook")
    ids = [alert(ctx, i, channels=("line", "webhook")) for i in range(3)]
    run_dispatch(ctx, now=NOW)
    assert sorted(k for k, _ in fake.calls) == [ChannelKind.LINE, ChannelKind.WEBHOOK]  # one message each
    assert all(s == ("line", "sent", 1) or s == ("webhook", "sent", 1) for i in ids for s in statuses(ctx, i))


def test_a_failed_delivery_is_retried_for_a_day(ctx, fake):
    enable(ctx, "line")
    a = alert(ctx)
    fake.result = SendResult(ok=False, error="status=500")
    run_dispatch(ctx, now=NOW)
    assert statuses(ctx, a) == [("line", "pending", 1)]
    run_dispatch(ctx, now=NOW + timedelta(seconds=30))  # not due yet (1 min backoff)
    assert len(fake.calls) == 1
    run_dispatch(ctx, now=NOW + minutes(1))
    assert statuses(ctx, a) == [("line", "pending", 2)]
    run_dispatch(ctx, now=NOW + minutes(6))
    assert statuses(ctx, a) == [("line", "pending", 3)]  # final until 6.27.0
    for m in range(7, 24 * 60 + 30):
        run_dispatch(ctx, now=NOW + minutes(m))
    [(_, status, attempts)] = statuses(ctx, a)
    assert status == "failed" and 90 < attempts < 100  # every 15 minutes, no storm
    with ctx.db() as conn:
        assert store.deliveries(conn, [a])[0]["last_error"] == "status=500"


@pytest.mark.parametrize("down", [8, 60, 600])
def test_alerts_of_an_outage_are_sent_soon_after_it(ctx, fake, down):
    enable(ctx, "line")
    ids = [alert(ctx, i) for i in range(3)]
    for m in range(down + 20):
        fake.result = SendResult(ok=m >= down, error=None if m >= down else "timeout")
        run_dispatch(ctx, now=NOW + minutes(m))
    assert all(statuses(ctx, i)[0][1] == "sent" for i in ids)


def test_what_waits_goes_as_soon_as_the_channel_takes_a_message(ctx, fake):
    enable(ctx, "line")
    old = alert(ctx, 1)
    fake.result = SendResult(ok=False, error="timeout")
    for m in (0, 1, 6):
        run_dispatch(ctx, now=NOW + minutes(m))  # the next try of `old` is at 21
    new = alert(ctx, 2)
    fake.result = SendResult(ok=True, error=None)
    run_dispatch(ctx, now=NOW + minutes(11))
    assert statuses(ctx, new)[0][1] == "sent" and statuses(ctx, old)[0][1] == "pending"
    run_dispatch(ctx, now=NOW + minutes(12))
    assert statuses(ctx, old)[0][1] == "sent"


def _refuses(fake, monkeypatch, bad):
    def send(kind, cfg, rendered, *, timeout=10.0):
        fake.calls.append((kind, rendered.text))
        no = bad(rendered.text)
        return SendResult(ok=not no, error="status=400" if no else None, refused=no)
    monkeypatch.setattr(dispatch, "send", send)


def _disk(ctx, i, free):
    with ctx.db() as conn:
        conn.execute("UPDATE alerts SET params_json = json_set(params_json, '$.free', ?) WHERE id = ?", (free, i))
        conn.commit()


def test_one_alert_the_receiver_will_not_take_does_not_hold_the_others(ctx, fake, monkeypatch):
    enable(ctx, "line")
    ids = [alert(ctx, i) for i in range(4)]
    _disk(ctx, ids[2], "POISON")
    _refuses(fake, monkeypatch, lambda text: "POISON" in text)
    for m in (0, 1, 6):
        run_dispatch(ctx, now=NOW + minutes(m))
    assert [statuses(ctx, i)[0][1] for i in ids] == ["sent", "sent", "failed", "sent"]


def test_a_channel_that_refuses_everything_is_wrong_itself_and_all_wait(ctx, fake, monkeypatch):
    enable(ctx, "line")
    ids = [alert(ctx, i) for i in range(3)]
    _refuses(fake, monkeypatch, lambda text: True)
    for m in range(30):
        run_dispatch(ctx, now=NOW + minutes(m))
    assert {statuses(ctx, i)[0][1] for i in ids} == {"pending"}


def test_an_error_in_one_channel_does_not_stop_the_next(ctx, fake, monkeypatch):
    enable(ctx, "line", "webhook")
    a = alert(ctx, channels=("line", "webhook"))

    def send(kind, cfg, rendered, *, timeout=10.0):
        if kind is ChannelKind.LINE:
            raise UnicodeEncodeError("ascii", "x", 0, 1, "no")
        return SendResult(ok=True, error=None)
    monkeypatch.setattr(dispatch, "send", send)
    run_dispatch(ctx, now=NOW)
    assert statuses(ctx, a) == [("line", "pending", 1), ("webhook", "sent", 1)]


def test_what_waits_for_a_channel_that_is_down_does_not_crowd_out_the_others(ctx, fake, monkeypatch):
    monkeypatch.setattr(dispatch, "DUE_LIMIT", 5)
    enable(ctx, "line", "webhook")
    for i in range(8):
        alert(ctx, i, channels=("line",))
    with ctx.db() as conn:
        store.save_channel_state(conn, "line", consecutive_failures=3, cooldown_until=NOW + minutes(5), last_error="x",
                                 last_ok_at=None)
    b = alert(ctx, 9, channels=("webhook",))
    run_dispatch(ctx, now=NOW)
    assert statuses(ctx, b) == [("webhook", "sent", 1)]


def test_a_recipient_refused_is_kept_on_the_delivery_and_the_channel(ctx, fake):
    enable(ctx, "line")
    a = alert(ctx)
    fake.result = SendResult(ok=True, error="bad@example.com")
    run_dispatch(ctx, now=NOW)
    with ctx.db() as conn:
        d, state = store.deliveries(conn, [a])[0], store.channel_state(conn)["line"]
    assert (d["status"], d["last_error"]) == ("sent", "bad@example.com")
    assert (state["consecutive_failures"], state["last_error"]) == (0, "bad@example.com")
    shell = shell_status(ctx)
    assert shell.channels_partial == [ChannelKind.LINE] and shell.channels_failing == []


def test_each_alert_sent_on_its_own_keeps_its_own_outcome(ctx, fake, monkeypatch):
    enable(ctx, "line")
    ids = [alert(ctx, i) for i in range(4)]
    for i, free in zip(ids, ("GOOD", "PARTIAL", "SLOW", "POISON"), strict=True):
        _disk(ctx, i, free)

    def send(kind, cfg, rendered, *, timeout=10.0):
        said = [w for w in ("GOOD", "PARTIAL", "SLOW", "POISON") if w in rendered.text]
        return (SendResult(False, "status=413", refused=True) if len(said) > 1 or said == ["POISON"]
                else SendResult(False, "status=429") if said == ["SLOW"]
                else SendResult(True, "bad@example.com" if said == ["PARTIAL"] else None))
    monkeypatch.setattr(dispatch, "send", send)
    for m in (0, 1, 6):
        run = run_dispatch(ctx, now=NOW + minutes(m))
    assert (run.sent, run.failed) == (2, 2)
    with ctx.db() as conn:
        got = [store.deliveries(conn, [i])[0] for i in ids]
        assert store.channel_state(conn)["line"]["last_error"] == "bad@example.com"
    assert [(d["status"], d["last_error"]) for d in got] == [
        ("sent", None), ("sent", "bad@example.com"), ("pending", "status=429"), ("failed", "status=413")]
    assert got[2]["next_attempt_at"] == (NOW + minutes(21)).isoformat()


def test_a_test_a_recipient_does_not_get_keeps_saying_so(ctx, fake):
    enable(ctx, "line")
    with ctx.db() as conn:
        store.save_channel_state(conn, "line", consecutive_failures=0, cooldown_until=None, last_error="bad@example.com",
                                 last_ok_at=NOW)
    fake.result = SendResult(ok=True, error="bad@example.com")
    send_test(ctx, ChannelKind.LINE)
    assert shell_status(ctx).channels_partial == [ChannelKind.LINE]


def test_a_test_with_the_saved_settings_ends_the_channels_rest(ctx, fake):
    enable(ctx, "line")
    a = alert(ctx)
    fake.result = SendResult(ok=False, error="down")
    for m in (0, 1, 6):
        run_dispatch(ctx, now=NOW + minutes(m))
    assert shell_status(ctx).channels_failing == [ChannelKind.LINE]
    fake.result = SendResult(ok=True, error=None)
    assert send_test(ctx, ChannelKind.LINE).ok
    assert shell_status(ctx).channels_failing == []
    run_dispatch(ctx)
    assert statuses(ctx, a)[0][1] == "sent"


def test_channel_cooldown_does_not_consume_attempts(ctx, fake):
    enable(ctx, "line")
    ids = [alert(ctx, i) for i in range(3)]
    fake.result = SendResult(ok=False, error="down")
    for step in (0, 1, 6):  # three failed sends in a row: the channel cools down for 5 minutes
        run_dispatch(ctx, now=NOW + minutes(step))
    later = alert(ctx, 9)
    run_dispatch(ctx, now=NOW + minutes(7))
    assert statuses(ctx, later) == [("line", "pending", 0)] and len(fake.calls) == 3
    with ctx.db() as conn:
        assert store.channel_state(conn)["line"]["cooldown_until"] is not None
    fake.result = SendResult(ok=True, error=None)
    run_dispatch(ctx, now=NOW + minutes(12))
    assert statuses(ctx, later) == [("line", "sent", 1)] and ids


def test_no_enabled_channel_marks_undelivered(ctx, fake):
    a = alert(ctx, channels=())
    run_dispatch(ctx, now=NOW)
    assert statuses(ctx, a) == [("-", "no_channel", 0)] and fake.calls == []


def test_disabled_channel_pending_failed(ctx, fake):
    a = alert(ctx, channels=("line",))  # line was enabled when the alert fired, is off now
    run_dispatch(ctx, now=NOW)
    assert statuses(ctx, a) == [("line", "failed", 0)] and fake.calls == []
    with ctx.db() as conn:
        assert store.deliveries(conn, [a])[0]["last_error"] == "channel_disabled"


def test_send_test_writes_nothing(ctx, fake):
    enable(ctx, "line")
    r = send_test(ctx, ChannelKind.LINE)
    assert r.ok and len(fake.calls) == 1
    with ctx.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0] == 0
        assert store.channel_state(conn) == {}


def test_a_message_links_to_the_address_set_for_this_console(ctx, monkeypatch):
    from illumio_ops.services.alerts import dispatch
    enable(ctx, "line")
    seen = []
    monkeypatch.setattr(dispatch, "send", lambda kind, cfg, r, **kw: seen.append(r.text) or dispatch.SendResult(True, None))
    alert(ctx, 1)
    run_dispatch(ctx, now=NOW)
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["reports"].update(gui_external_url="https://ops.example"))
    second = alert(ctx, 2)
    run_dispatch(ctx, now=NOW)
    assert "https://ops.example" not in seen[0] and seen[1].endswith(f"https://ops.example/alerts/{second}")
