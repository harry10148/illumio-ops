"""The SIEM dispatcher (P7 Task 5): cursors, failures, the DLQ, PCE switches, the time budget."""
import json
from datetime import timedelta

from illumio_ops.domain.values import DataOrigin
from illumio_ops.services.collect.reset import reset_for_new_pce
from illumio_ops.services.siem import dispatch
from illumio_ops.services.siem.dispatch import run_siem
from illumio_ops.store import siem as store

from .conftest import (
    DEST,
    NOW,
    REFUSED,
    FakeTransport,
    add_events,
    configure,
    destination,
    http_error,
)


def run(ctx, transport, **kw):
    return run_siem(ctx, now=NOW, transport_factory=lambda d: transport, **kw)


def sent_ids(transport):
    return [json.loads(line)["pce_event_id"].rsplit("e", 1)[1] for line in transport.lines]


def test_a_new_destination_starts_after_what_is_stored(ctx):
    add_events(ctx, range(5))
    t = FakeTransport()
    assert run(ctx, t).destinations["graylog"]["audit"].started
    assert t.lines == []  # 90 days of history is not poured into the SIEM (spec §7)
    add_events(ctx, [5, 6])
    run(ctx, t)
    assert sent_ids(t) == ["5", "6"]


def test_backfilled_events_are_not_sent(ctx):
    run(ctx, FakeTransport())
    add_events(ctx, [1], origin=DataOrigin.BACKFILL)
    add_events(ctx, [2])
    t = FakeTransport()
    run(ctx, t)
    assert sent_ids(t) == ["2"]


def test_an_unreachable_destination_keeps_its_place_and_charges_only_the_head(ctx):
    run(ctx, FakeTransport())
    add_events(ctx, range(1, 6))
    t = FakeTransport(lambda n, line: REFUSED)
    r = run(ctx, t).destinations["graylog"]["audit"]
    assert r.unreachable and t.attempts == 1  # the rest of the batch is not tried
    with ctx.db() as conn:
        cur = store.get_cursor(conn, DEST, "audit")
    assert cur.head_attempts == 1 and cur.last_error
    ok = FakeTransport()
    run(ctx, ok)
    assert sent_ids(ok) == ["1", "2", "3", "4", "5"]


def test_a_record_that_always_fails_goes_to_the_dlq_after_max_retries(ctx):
    run(ctx, FakeTransport())
    add_events(ctx, [1, 2, 3])
    poison = FakeTransport(lambda n, line: REFUSED if "events/e2" in line else None)
    for _ in range(3):  # max_retries = 3: on the third, the next record goes through, so e2 is what fails
        run(ctx, poison)
    assert sent_ids(poison) == ["1", "3"]
    with ctx.db() as conn:
        [dead] = store.dlq_page(conn, destination_id=DEST, limit=10, offset=0)
        assert store.get_cursor(conn, DEST, "audit").head_attempts == 0
    assert dead.external_id == "audit:2" and dead.attempts == 3 and "events/e2" in dead.payload
    run(ctx, poison)
    assert sent_ids(poison) == ["1", "3"]


def test_a_refused_record_goes_to_the_dlq_and_the_batch_goes_on(ctx):
    run(ctx, FakeTransport())
    add_events(ctx, [1, 2, 3])
    t = FakeTransport(lambda n, line: http_error(400) if "events/e2" in line else None)
    r = run(ctx, t).destinations["graylog"]["audit"]
    assert sent_ids(t) == ["1", "3"] and r.quarantined == 1 and not r.unreachable


def test_rate_limits_and_timeouts_are_retried_not_refused(ctx):
    run(ctx, FakeTransport())
    add_events(ctx, [1])
    t = FakeTransport(lambda n, line: http_error(429))
    assert run(ctx, t).destinations["graylog"]["audit"].unreachable
    with ctx.db() as conn:
        assert store.dlq_count(conn, DEST) == 0


def test_a_full_dlq_stops_the_destination_where_it_is(ctx):
    configure(ctx, destination(), dlq_max_per_dest=100)
    run(ctx, FakeTransport())
    with ctx.db() as conn:
        for i in range(100):
            store.quarantine(conn, destination_id=DEST, source="audit", record_id=-i, external_id=f"x:{i}",
                             event_time=None, payload="p", sent_as="[]", error="e", attempts=1, at=NOW)
    add_events(ctx, [1, 2])
    t = FakeTransport(lambda n, line: http_error(400) if "events/e1" in line else None)
    r = run(ctx, t).destinations["graylog"]["audit"]
    assert r.dlq_full and t.lines == []
    with ctx.db() as conn:
        assert store.get_cursor(conn, DEST, "audit").last_id < 1 + 1000  # did not move past e1
    with ctx.db() as conn:
        store.dlq_purge(conn, DEST)
    run(ctx, t)
    assert sent_ids(t) == ["2"]


def test_an_unconfirmed_batch_is_sent_again(ctx):
    run(ctx, FakeTransport())
    add_events(ctx, [1, 2])
    run(ctx, FakeTransport(unconfirmed=True))
    t = FakeTransport()
    run(ctx, t)
    assert sent_ids(t) == ["1", "2"]  # at least once


def test_after_a_pce_switch_the_first_new_event_is_sent(ctx):
    run(ctx, FakeTransport())
    add_events(ctx, range(1, 50))
    run(ctx, FakeTransport())
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["pce"].update({"url": "https://other.test:8443"}))
    reset_for_new_pce(ctx, now=NOW)  # the flow store is recreated: event ids start again at 1
    t = FakeTransport()
    run(ctx, t)  # starts after what the new store holds (nothing)
    add_events(ctx, [100])
    run(ctx, t)
    assert sent_ids(t) == ["100"]


def test_the_time_budget_ends_the_run(ctx):
    configure(ctx, destination(batch_size=1))
    run(ctx, FakeTransport())
    add_events(ctx, range(1, 11))
    ticks = iter(range(100))
    t = FakeTransport()
    run_siem(ctx, now=NOW, transport_factory=lambda d: t, budget_seconds=12, clock=lambda: next(ticks))
    assert 0 < len(t.lines) < 10


def test_no_flow_store_connection_is_open_while_sending(ctx):
    run(ctx, FakeTransport())
    add_events(ctx, [1, 2])
    fdb = ctx.flows()
    seen = []

    def check(n, line):
        seen.append(sum(1 for c in fdb._open if not c.closed))
    run(ctx, FakeTransport(check))
    assert seen == [0, 0]


def test_a_disabled_destination_or_siem_off_sends_nothing(ctx):
    configure(ctx, destination(enabled=False))
    add_events(ctx, [1])
    assert run(ctx, FakeTransport()).destinations == {}
    configure(ctx, destination(), enabled=False)
    assert run(ctx, FakeTransport()).destinations == {}


def test_one_run_at_a_time(ctx):
    assert dispatch._RUN_LOCK.acquire(blocking=False)
    try:
        assert run(ctx, FakeTransport()).skipped
    finally:
        dispatch._RUN_LOCK.release()


def test_masked_destination_sends_no_admin_email(ctx):
    configure(ctx, destination(mask_pii=True))
    run(ctx, FakeTransport())
    add_events(ctx, [1])
    t = FakeTransport()
    run(ctx, t)
    assert "admin@lab.local" not in t.lines[0] and "[REDACTED]" in t.lines[0]


def test_retention_counts_what_it_deletes_before_a_destination_sent_it(ctx):
    from illumio_ops.services.collect.retention import run_retention
    run(ctx, FakeTransport())
    add_events(ctx, [1, 2, 3])
    run_retention(ctx, now=NOW + timedelta(days=400))  # every event older than event_days
    with ctx.db() as conn:
        assert store.get_cursor(conn, DEST, "audit").dropped == 3


def test_a_destination_down_for_long_moves_nothing_to_the_dlq(ctx):
    """Every record fails: the destination is down, not a record — nothing trickles into the DLQ however long it is
    down (5.x moved the head record there every max_retries ticks)."""
    run(ctx, FakeTransport())
    add_events(ctx, [1, 2, 3])
    down = FakeTransport(lambda n, line: REFUSED)
    for _ in range(12):
        run(ctx, down)
    with ctx.db() as conn:
        assert store.dlq_count(conn, DEST) == 0
        assert store.get_cursor(conn, DEST, "audit").last_id < 1 + 1000
    up = FakeTransport()
    run(ctx, up)
    assert sent_ids(up) == ["1", "2", "3"]


def test_a_lone_record_that_always_fails_still_reaches_the_dlq(ctx):
    """Nothing after it to probe with, but the destination took a record within the hour: after STUCK_FACTOR ×
    max_retries attempts it goes anyway, so one record cannot hold a destination forever (P7 security review)."""
    from illumio_ops.services.siem.dispatch import STUCK_FACTOR
    from illumio_ops.services.siem.status import siem_status
    run(ctx, FakeTransport())
    add_events(ctx, [0])
    run(ctx, FakeTransport())  # the destination is up: it took e0
    add_events(ctx, [1])
    bad = FakeTransport(lambda n, line: REFUSED)
    for _ in range(3 * STUCK_FACTOR - 1):
        run(ctx, bad)
    src = siem_status(ctx).destinations[0].sources[0]
    assert src.state == "failing" and src.head_attempts == 3 * STUCK_FACTOR - 1
    with ctx.db() as conn:
        assert store.dlq_count(conn, DEST) == 0
    run(ctx, bad)
    with ctx.db() as conn:
        assert store.dlq_count(conn, DEST) == 1


def test_a_lone_record_waits_while_the_destination_has_sent_nothing_lately(ctx):
    """No later record and no recent success: it may as well be an outage — nothing goes to the DLQ."""
    from illumio_ops.services.siem.dispatch import STUCK_FACTOR
    run(ctx, FakeTransport())
    add_events(ctx, [1])
    bad = FakeTransport(lambda n, line: REFUSED)
    for _ in range(3 * STUCK_FACTOR + 5):
        run(ctx, bad)
    with ctx.db() as conn:
        assert store.dlq_count(conn, DEST) == 0


def test_two_consecutive_records_that_always_fail_do_not_hold_the_destination(ctx):
    run(ctx, FakeTransport())
    add_events(ctx, [1, 2, 3, 4])
    poison = FakeTransport(lambda n, line: REFUSED if "events/e1" in line or "events/e2" in line else None)
    for _ in range(8):
        run(ctx, poison)
    with ctx.db() as conn:
        dead = sorted(d.external_id for d in store.dlq_page(conn, destination_id=DEST, limit=10, offset=0))
    assert dead == ["audit:1", "audit:2"]
    assert set(sent_ids(poison)) == {"3", "4"}  # e3 may go twice (it was the probe): at least once


def test_a_hard_cap_moves_the_head_even_when_nothing_can_tell(ctx):
    from illumio_ops.services.siem.dispatch import HARD_FACTOR
    run(ctx, FakeTransport())
    add_events(ctx, [1])
    bad = FakeTransport(lambda n, line: REFUSED)
    for _ in range(3 * HARD_FACTOR):
        run(ctx, bad)
    with ctx.db() as conn:
        assert store.dlq_count(conn, DEST) == 1


# ── destinations that gather a batch, and one that is down beside others (6.28.0) ──

class Gathering(FakeTransport):
    """Sends when the batch is finished, as HEC does: `fail` judges each POST's lines."""
    batches = True

    def __init__(self, fail):
        super().__init__()
        self.refuse, self.waiting, self.posts, self.each = fail, [], 0, False

    def send(self, payload):
        self.waiting.append(payload)
        if self.each:
            self.finish_batch()

    def finish_batch(self):
        lines, self.waiting = self.waiting, []
        if not lines:
            return
        self.posts += 1
        exc = next((e for e in map(self.refuse, lines) if e is not None), None)
        if exc is not None:
            raise exc
        self.lines += lines


def test_a_batch_goes_in_one_post_and_a_refused_record_alone_goes_to_the_dlq(ctx):
    run(ctx, FakeTransport())
    add_events(ctx, range(1, 9))
    t = Gathering(lambda line: http_error(400) if "events/e5" in line else None)
    r = run(ctx, t).destinations["graylog"]["audit"]
    assert sent_ids(t) == ["1", "2", "3", "4", "6", "7", "8"] and (r.sent, r.quarantined) == (7, 1)
    add_events(ctx, [10, 11, 12])
    before = t.posts
    run(ctx, t)
    assert t.posts == before + 1  # back to one POST a batch


def test_a_gathered_batch_that_did_not_arrive_is_sent_again_whole(ctx):
    run(ctx, FakeTransport())
    add_events(ctx, [1, 2, 3])
    down = Gathering(lambda line: ConnectionError("no answer"))
    r = run(ctx, down).destinations["graylog"]["audit"]
    assert r.unreachable and r.sent == 0
    ok = Gathering(lambda line: None)
    run(ctx, ok)
    assert sent_ids(ok) == ["1", "2", "3"]


def test_an_expired_token_holds_a_gathering_destination(ctx):
    run(ctx, FakeTransport())
    add_events(ctx, [1, 2, 3])
    for _ in range(6):
        run(ctx, Gathering(lambda line: http_error(403)))
    with ctx.db() as conn:
        assert store.dlq_count(conn, DEST) == 0


def test_one_that_does_not_answer_goes_after_those_that_do(ctx):
    from datetime import UTC, datetime
    other = "e" * 32
    configure(ctx, destination(name="down"), destination(id=other, name="up"))
    run(ctx, FakeTransport())
    add_events(ctx, [1, 2])
    order, now = [], [0.0]

    def factory(d):
        def fail(n, line):
            order.append(d.name)
            if d.name == "down":
                now[0] += 100  # longer than the whole run
                return REFUSED
            return None
        return FakeTransport(fail)
    run_siem(ctx, now=datetime.now(UTC), transport_factory=factory, clock=lambda: now[0])
    order.clear()
    run_siem(ctx, now=datetime.now(UTC), transport_factory=factory, clock=lambda: now[0])
    assert order == ["up", "up", "down"]


def test_a_record_the_receiver_breaks_on_is_found_inside_its_batch(ctx):
    """A 500 for the whole POST: the first record of the batch must not be the one that is set aside."""
    run(ctx, FakeTransport())
    add_events(ctx, range(1, 7))
    sent = []
    for _ in range(12):  # max_retries is 3
        t = Gathering(lambda line: http_error(500) if "events/e4" in line else None)
        run(ctx, t)
        sent += sent_ids(t)
    assert sorted(set(sent)) == ["1", "2", "3", "5", "6"]
    with ctx.db() as conn:
        [dead] = store.dlq_page(conn, destination_id=DEST, limit=10, offset=0)
    assert dead.external_id == "audit:4"


def _breaks_the_contract(monkeypatch, which):
    from illumio_ops.siem.formatters.normalized_json import NormalizedJSONFormatter
    real = NormalizedJSONFormatter.format_event
    monkeypatch.setattr(NormalizedJSONFormatter, "format_event", lambda self, e: real(self, e).replace(
        '"suser"', '"sUser"') if e["href"].endswith(which) else real(self, e))


def test_a_record_set_aside_in_a_batch_that_does_not_arrive_is_set_aside_once(ctx, monkeypatch):
    _breaks_the_contract(monkeypatch, "/e3")
    run(ctx, FakeTransport())
    add_events(ctx, range(1, 6))
    for _ in range(5):
        run(ctx, Gathering(lambda line: ConnectionError("no answer")))
    ok = Gathering(lambda line: None)
    run(ctx, ok)
    assert sent_ids(ok) == ["1", "2", "4", "5"]
    with ctx.db() as conn:
        assert [d.external_id for d in store.dlq_page(conn, destination_id=DEST, limit=10, offset=0)] == ["audit:3"]


def test_a_probe_is_checked_like_any_line(ctx, monkeypatch):
    _breaks_the_contract(monkeypatch, "/e2")
    run(ctx, FakeTransport())
    add_events(ctx, [1, 2, 3])
    t = FakeTransport(lambda n, line: REFUSED if "events/e1" in line else None)
    for _ in range(4):
        run(ctx, t)
    assert not any("sUser" in line for line in t.lines) and sent_ids(t)[0] == "3"
    with ctx.db() as conn:
        assert sorted(d.external_id for d in store.dlq_page(conn, destination_id=DEST, limit=10, offset=0)) == ["audit:1", "audit:2"]
