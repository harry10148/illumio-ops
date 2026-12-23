"""What each source sends, the status page's states, the test send, the backlog check (P7 Task 5)."""
import json
from dataclasses import replace
from datetime import timedelta

from illumio_ops.domain.alerting import SiemFact, SystemFacts, evaluate_system
from illumio_ops.domain.alertpack import system_rule
from illumio_ops.domain.flows import normalize_flow
from illumio_ops.domain.values import DataOrigin, Language
from illumio_ops.services.alerts.evaluate import evaluate_system as evaluate_stored
from illumio_ops.services.alerts.messages import alert_view, summary
from illumio_ops.services.siem.dispatch import run_siem
from illumio_ops.services.siem.status import siem_status
from illumio_ops.services.siem.tester import send_test
from illumio_ops.settings.schema import SiemDestination
from illumio_ops.store import siem as store
from illumio_ops.store.flowdb import analysis
from illumio_ops.store.flowdb.flows import upsert_flows
from tests.store.test_alert_store import insert as insert_alert
from tests.store.test_analysis_store import DEDUP, _det
from tests.store.test_siem_sources import FIXTURE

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


def run(ctx, transport):
    return run_siem(ctx, now=NOW, transport_factory=lambda d: transport)


def test_only_alerts_that_notify_of_this_pce_are_sent(ctx):
    from illumio_ops.domain.values import DeliveryStatus
    configure(ctx, destination(sources=["findings"]))
    run(ctx, FakeTransport())
    pce = ("https://pce.test:8443", "1")
    with ctx.db() as conn:
        sent = insert_alert(conn, pce)
        insert_alert(conn, pce, hold=DeliveryStatus.NOT_NOTIFIED)  # an upgraded install's new default rule
        insert_alert(conn, ("https://other.test:8443", "1"))
    t = FakeTransport()
    run(ctx, t)
    lines = [json.loads(x) for x in t.lines]
    assert [x["id"] for x in lines] == [sent] and lines[0]["kind"] == "alert"
    assert lines[0]["signature"] == "alert.system" and lines[0]["severity"] == "high" and lines[0]["summary"]


def test_a_detection_is_sent_once_with_its_text_and_host(ctx):
    configure(ctx, destination(sources=["findings"], format="cef"))
    run(ctx, FakeTransport())
    with ctx.flows().connect() as conn:
        analysis.upsert_detections(conn, [_det("fanout|w1", seen=NOW)], dedup=DEDUP, late=False, at=NOW)
        conn.commit()
    t = FakeTransport()
    run(ctx, t)
    [line] = t.lines
    assert "|detection.fanout|" in line and "cat=illumio_ops_detection" in line and "externalId=detection:" in line
    with ctx.flows().connect() as conn:  # the same detection seen again updates its row: not sent again
        analysis.upsert_detections(conn, [_det("fanout|w1", seen=NOW + timedelta(minutes=5), severity="high")],
                                   dedup=DEDUP, late=False, at=NOW + timedelta(minutes=5))
        conn.commit()
    run(ctx, t)
    assert len(t.lines) == 1


def _log_flows(ctx):
    recs = [normalize_flow(r) for r in json.loads(FIXTURE.read_text())]
    with ctx.flows().connect() as conn:
        upsert_flows(conn, recs, origin=DataOrigin.INGEST, now=NOW, increments="cycle", log_new_connections=True)
        conn.commit()
        return [dict(r) for r in conn.execute("SELECT * FROM new_connection_log ORDER BY id")]


def test_new_connections_follow_the_decision_filter_and_carry_no_counts(ctx):
    configure(ctx, destination(sources=["new_connections"], new_connection_decisions=["blocked"]))
    run(ctx, FakeTransport())
    log = _log_flows(ctx)
    t = FakeTransport()
    run(ctx, t)
    lines = [json.loads(x) for x in t.lines]
    assert len(lines) == sum(1 for r in log if r["decision"] == "blocked")
    assert all(x["decision"] == "blocked" and x["kind"] == "new_connection" for x in lines)
    assert all("count" not in json.dumps(x) and "bytes" not in json.dumps(x) for x in lines)


def test_lightweight_says_the_traffic_sources_need_alert_mode(ctx):
    configure(ctx, destination(sources=["audit", "findings", "new_connections"]))
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["collection"].update({"mode": "lightweight"}))
    run(ctx, FakeTransport())
    view = siem_status(ctx)
    states = {s.source: s.state for s in view.destinations[0].sources}
    assert view.lightweight
    assert states == {"audit": "ok", "alerts": "ok", "detections": "needs_alert_mode",
                      "new_connections": "needs_alert_mode"}


def test_new_connections_wait_for_a_full_baseline(ctx):
    configure(ctx, destination(sources=["new_connections"]))
    assert siem_status(ctx).destinations[0].sources[0].state == "baseline_building"


def test_status_says_failing_and_dlq_full(ctx):
    from tests.services.siem.conftest import add_events
    configure(ctx, destination(), dlq_max_per_dest=100)
    run(ctx, FakeTransport())
    add_events(ctx, [1])
    run(ctx, FakeTransport(lambda n, line: REFUSED))
    [src] = siem_status(ctx).destinations[0].sources
    assert src.state == "failing" and src.pending == 1 and src.last_error
    with ctx.db() as conn:
        for i in range(100):
            store.quarantine(conn, destination_id=DEST, source="audit", record_id=-i, external_id=f"x:{i}",
                             event_time=None, payload="p", sent_as="[]", error="e", attempts=1, at=NOW)
        store.note_error(conn, DEST, "audit", "dlq_full", NOW + timedelta(seconds=1))
    view = siem_status(ctx)
    assert view.destinations[0].dlq == 100 and view.destinations[0].sources[0].state == "dlq_full"


def test_a_test_send_moves_no_cursor(ctx):
    run(ctx, FakeTransport())
    with ctx.db() as conn:
        before = store.cursors(conn)
    t = FakeTransport()
    r = send_test(ctx, SiemDestination.model_validate(destination()), now=NOW, transport_factory=lambda d: t)
    assert r.ok and t.lines == [r.line] and json.loads(r.line)["kind"] == "test"
    with ctx.db() as conn:
        assert store.cursors(conn) == before
    bad = send_test(ctx, SiemDestination.model_validate(destination()), now=NOW,
                    transport_factory=lambda d: FakeTransport(lambda n, line: REFUSED))
    assert not bad.ok and "refused" in bad.error.lower()


def test_the_backlog_check_fires_when_far_behind_or_the_dlq_is_full():
    rule = system_rule("rule_system_siem_backlog")
    facts = SystemFacts(probe=None, siem=(
        SiemFact("a" * 32, "graylog", pending=60_000, warn=50_000, dlq_full=False, failing=False, error=None),
        SiemFact("b" * 32, "splunk", pending=10, warn=50_000, dlq_full=True, failing=True, error="x"),
        SiemFact("c" * 32, "ok", pending=10, warn=50_000, dlq_full=False, failing=False, error=None)))
    fired = evaluate_system(rule, facts, now=NOW)
    assert sorted(t.subject_key for t in fired) == ["siem_backlog:" + "a" * 32, "siem_backlog:" + "b" * 32]


def test_an_upgraded_file_gets_the_backlog_check(tmp_path):
    from illumio_ops.settings.schema import default_settings
    from illumio_ops.settings.upgrade import upgrade
    from tests.settings.conftest import HASH, KEY
    d = default_settings(password_hash=HASH, secret_key=KEY).model_dump(mode="json")
    d["schema_version"] = 8
    del d["siem"]
    d["alerts"]["rules"] = [r for r in d["alerts"]["rules"] if r.get("pack_key") != "rule_system_siem_backlog"]
    out = upgrade(d)
    assert [r for r in out["alerts"]["rules"] if r.get("pack_key") == "rule_system_siem_backlog"]
    again = upgrade({**out, "schema_version": 8})  # already there: not added twice
    assert sum(r.get("pack_key") == "rule_system_siem_backlog" for r in again["alerts"]["rules"]) == 1


def test_a_masked_destination_gets_no_account_or_email_from_findings(ctx):
    from datetime import UTC, datetime

    from illumio_ops.domain.alerting import Confidence, Trigger
    from illumio_ops.domain.values import AlertRuleType, Severity
    from illumio_ops.store import alerts as alert_store
    configure(ctx, destination(sources=["findings"], mask_pii=True))
    run(ctx, FakeTransport())
    trig = Trigger(rule_id="r" * 32, rule_type=AlertRuleType.EVENT, subject_key="alice@corp.example",
                   severity=Severity.HIGH, first_seen=NOW, last_seen=NOW, late=False, message_key="alert_system_disk_low",
                   params={"free": "alice@corp.example", "warn": "x", "actors": ["alice@corp.example", "bob"]},
                   facts={"created_by": "alice@corp.example", "events": [{"user": {"username": "bob@corp.example"}}]},
                   evidence=None, confidence=Confidence())
    with ctx.db() as conn:
        alert_store.insert_alert(conn, pce_url="https://pce.test:8443", org_id="1", rule_name="r", pack_key=None,
                                 trigger=trig, at=datetime(2026, 10, 31, 8, 0, tzinfo=UTC), channels=["line"], hold=None)
        conn.commit()
    det = replace(_det("account_fanout|CORP\\alice", seen=NOW, detector="account_fanout"), subject_key="CORP\\alice")
    with ctx.flows().connect() as conn:
        analysis.upsert_detections(conn, [det], dedup={"account_fanout": timedelta(minutes=60)}, late=False, at=NOW)
        conn.commit()
    t = FakeTransport()
    run(ctx, t)
    assert len(t.lines) == 2
    for line in t.lines:
        assert "alice" not in line and "bob" not in line and "@corp" not in line, line
        assert "[REDACTED]" in line


def test_an_unmasked_destination_keeps_the_account(ctx):
    configure(ctx, destination(sources=["findings"]))
    run(ctx, FakeTransport())
    det = replace(_det("account_fanout|CORP\\alice", seen=NOW, detector="account_fanout"), subject_key="CORP\\alice")
    with ctx.flows().connect() as conn:
        analysis.upsert_detections(conn, [det], dedup={"account_fanout": timedelta(minutes=60)}, late=False, at=NOW)
        conn.commit()
    t = FakeTransport()
    run(ctx, t)
    assert "alice" in t.lines[0]


# ── a destination that is down is said, however little waits for it (6.27.0) ──

def _system_alerts(ctx, at):
    return evaluate_stored(ctx, now=at).fired


def test_a_quiet_destination_that_is_down_is_reported_after_half_an_hour(ctx):
    run_siem(ctx, now=NOW, transport_factory=lambda d: FakeTransport())
    _system_alerts(ctx, NOW)
    add_events(ctx, [1, 2])
    fired = []
    for m in range(0, 40, 5):
        at = NOW + timedelta(minutes=m)
        run_siem(ctx, now=at, transport_factory=lambda d: FakeTransport(lambda n, line: REFUSED))
        if _system_alerts(ctx, at):
            fired.append(m)
    assert fired == [30]
    with ctx.db() as conn:
        row = conn.execute("SELECT * FROM alerts").fetchone()
    text = summary(alert_view(row), Language.EN)
    assert "2 records not sent" in text and "30 minutes" in text and "refused" in text and "warning" not in text
    # it takes them again: nothing is said an hour later, though the last error is still there to read
    later = NOW + timedelta(minutes=45)
    run_siem(ctx, now=later, transport_factory=lambda d: FakeTransport())
    s = siem_status(ctx, now=later).destinations[0].sources[0]
    assert (s.state, s.failing_since) == ("ok", None) and s.last_error
    assert _system_alerts(ctx, NOW + timedelta(hours=3)) == 0


def test_an_expired_token_holds_the_records_and_says_failing(ctx):
    run_siem(ctx, now=NOW, transport_factory=lambda d: FakeTransport())
    add_events(ctx, range(1, 21))
    for i in range(400):  # past every limit that sends a record nobody takes to the DLQ
        run_siem(ctx, now=NOW + timedelta(seconds=10 * i), transport_factory=lambda d: FakeTransport(lambda n, line: http_error(403)))
    d = siem_status(ctx, now=NOW + timedelta(hours=1)).destinations[0]
    assert (d.dlq, d.sources[0].state, d.sources[0].pending) == (0, "failing", 20)
    ok = FakeTransport()
    run_siem(ctx, now=NOW + timedelta(hours=2), transport_factory=lambda d: ok)
    assert len(ok.lines) == 20


def test_a_403_for_what_records_hold_does_not_hold_the_rest(ctx):
    """A proxy before the SIEM that objects to what an event holds: whoever can cause events, any number of them, could
    otherwise stop the forwarding (security review, 6.27.0)."""
    run_siem(ctx, now=NOW, transport_factory=lambda d: FakeTransport())
    add_events(ctx, range(1, 9))
    t = FakeTransport(lambda n, line: http_error(403) if any(f"events/e{i}" in line for i in range(2, 8)) else None)
    run_siem(ctx, now=NOW, transport_factory=lambda d: t)
    d = siem_status(ctx, now=NOW + timedelta(minutes=1)).destinations[0]
    assert (d.dlq, d.sources[0].state, d.sources[0].pending) == (6, "ok", 0)
    assert [("e1" in x, "connection check" in x, "e8" in x) for x in t.lines] == [
        (True, False, False), (False, True, False), (False, False, True)]  # one harmless line, not one a record


def test_hours_of_an_expired_token_are_not_held_against_the_record(ctx):
    run_siem(ctx, now=NOW, transport_factory=lambda d: FakeTransport())
    add_events(ctx, [1])
    for i in range(400):
        run_siem(ctx, now=NOW + timedelta(seconds=10 * i), transport_factory=lambda d: FakeTransport(lambda n, line: http_error(401)))
    run_siem(ctx, now=NOW + timedelta(hours=2), transport_factory=lambda d: FakeTransport(lambda n, line: http_error(503)))
    ok = FakeTransport()
    run_siem(ctx, now=NOW + timedelta(hours=3), transport_factory=lambda d: ok)
    assert len(ok.lines) == 1 and siem_status(ctx, now=NOW).destinations[0].dlq == 0


def test_every_record_refused_reads_failing_not_up_to_date(ctx):
    run_siem(ctx, now=NOW, transport_factory=lambda d: FakeTransport())
    add_events(ctx, [1, 2, 3])
    run_siem(ctx, now=NOW, transport_factory=lambda d: FakeTransport(lambda n, line: http_error(400)))
    d = siem_status(ctx, now=NOW).destinations[0]
    assert d.dlq == 3 and d.sources[0].state == "failing" and "400" in d.sources[0].last_error
