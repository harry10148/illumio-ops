"""A detection about one connection waits until its records are told apart from a reply's (services/analysis/settle.py):
nothing alerts, lists or sends it before, and one that was a reply half is withdrawn with its alert."""
import json
from dataclasses import replace
from datetime import timedelta

import pytest

from illumio_ops.domain.flows import FlowRecord
from illumio_ops.domain.values import (
    DataOrigin,
    FlowDirection,
    IngestSource,
)
from illumio_ops.services.alerts.evaluate import evaluate_lateral
from illumio_ops.services.alerts.views import (
    AlertQuery,
    alert_detail,
    alert_evidence,
    evidence_segment,
    list_alerts,
)
from illumio_ops.services.analysis import settle as settling
from illumio_ops.services.analysis.settle import SETTLE, settle
from illumio_ops.services.siem import sources
from illumio_ops.store import alerts as alert_store
from illumio_ops.store.flowdb import analysis, ingest_state
from illumio_ops.store.flowdb.flows import upsert_flows
from tests.services.collect.conftest import NOW, configured_ctx, minutes

GATEWAY, NODE = "192.168.10.254", "172.16.15.122"  # the node reads the gateway's port 443
FP = f"pairport|ip:{GATEWAY}|ip:{NODE}|32681|6"


def _rec(src, dst, port, *, at, proto=6, client="flowlink", decision="unknown", until=None):
    return FlowRecord(direction=FlowDirection.OUTBOUND, src_ip=src, dst_ip=dst, src_href=None, dst_href=None,
                      src_hostname=None, dst_hostname=None, src_managed=False, dst_managed=False, src_mode=None,
                      dst_mode=None, src_labels=(), dst_labels=(), port=port, proto=proto, own_process=None, own_user=None,
                      windows_service=None, policy_decision=decision, first_detected=at, last_detected=until or at,
                      num_connections=1, bytes_in=None, bytes_out=None, state="snapshot", transmission=None,
                      network_href=None, client_type=client)


def _store(ctx, *records, now=NOW):
    with ctx.flows().connect() as conn:
        upsert_flows(conn, records, origin=DataOrigin.INGEST, now=now)


def _detect(ctx, *, at=NOW, seen=NOW, detector="new_pair_port", fp=FP, port=32681, waits=True, severity="medium"):
    segment = {"filter": {"start": seen.isoformat(), "end": (seen + timedelta(seconds=1)).isoformat(),
                          "src": {"ips": [GATEWAY]}, "dst": {"ips": [NODE]}, "ports": [{"port": port, "proto": 6}]},
               "view": "detail", "limit": 200}
    with ctx.flows().connect() as conn:
        analysis.upsert_detections(conn, [analysis.DetectionWrite(
            detector=detector, fingerprint=fp, subject_key=f"ip:{GATEWAY}", severity=severity, first_seen=seen,
            last_seen=seen, critical_asset=False, summary_json=json.dumps({"target": NODE, "port": port, "proto": 6}),
            segment_json=json.dumps(segment), confidence_json="{}", waits=waits,
            ends_json=json.dumps([["s", f"ip:{GATEWAY}", GATEWAY], ["t", f"ip:{NODE}", NODE]]))],
            dedup={detector: timedelta(days=30)}, late=False, at=at)


def _settle(ctx, at):
    return settle(ctx, generation=ctx.flows().generation, now=at)


def _live(ctx):
    with ctx.flows().connect() as conn:
        return analysis.detections_since(conn, NOW - timedelta(days=30), limit=50)


@pytest.fixture
def ctx(tmp_path):
    c = configured_ctx(tmp_path)
    with c.flows().connect() as conn:
        ingest_state.mark_ok(conn, IngestSource.TRAFFIC, NOW - minutes(30), watermark=NOW - minutes(30), rows=0)
        ingest_state.add_coverage(conn, IngestSource.TRAFFIC, NOW - timedelta(days=10), NOW + timedelta(days=1))
    # the node reads port 443 of the gateway every day: the gateway's service port
    _store(c, *[_rec(NODE, GATEWAY, 443, at=NOW - timedelta(days=d)) for d in (4, 3, 2, 1)])
    evaluate_lateral(c, now=NOW - minutes(1))  # the first evaluation only sets the start
    return c


def _mirror_arrives(ctx):
    _store(ctx, _rec(NODE, GATEWAY, 443, at=NOW - minutes(1), until=NOW + minutes(1)), now=NOW + minutes(5))


def test_a_reply_half_is_withdrawn_before_anything_says_it(ctx):
    _store(ctx, _rec(GATEWAY, NODE, 32681, at=NOW))
    _detect(ctx)
    assert _settle(ctx, NOW) == 0 and _live(ctx) == []
    assert evaluate_lateral(ctx, now=NOW).fired == 0
    _mirror_arrives(ctx)
    assert _settle(ctx, NOW + SETTLE) == 1 and _live(ctx) == []
    assert evaluate_lateral(ctx, now=NOW + SETTLE).fired == 0


def test_a_connection_only_flow_ingest_saw_alerts_once_it_waited(ctx):
    _store(ctx, _rec(GATEWAY, NODE, 32681, at=NOW))
    _detect(ctx)
    _detect(ctx, at=NOW + minutes(5))  # found again meanwhile: the wait is from the first time
    _settle(ctx, NOW + minutes(5))
    assert evaluate_lateral(ctx, now=NOW + minutes(5)).fired == 0
    assert _settle(ctx, NOW + SETTLE) == 0
    assert evaluate_lateral(ctx, now=NOW + SETTLE).fired == 1  # new to the rules, though older than their last look
    _detect(ctx, at=NOW + minutes(20))
    _settle(ctx, NOW + minutes(20))
    assert evaluate_lateral(ctx, now=NOW + minutes(20)).fired == 0  # once


def test_a_connection_a_ven_saw_does_not_wait(ctx):
    _store(ctx, _rec(GATEWAY, NODE, 32681, at=NOW, client="server", decision="potentially_blocked"))
    _detect(ctx)
    _settle(ctx, NOW)
    assert evaluate_lateral(ctx, now=NOW).fired == 1


def test_a_detection_about_many_connections_does_not_wait(ctx):
    _detect(ctx, detector="fanout", fp=f"fanout|ip:{GATEWAY}", waits=False)
    _settle(ctx, NOW)
    assert evaluate_lateral(ctx, now=NOW).fired == 1


def test_what_waits_is_let_through_when_its_records_are_gone(ctx):
    _detect(ctx)  # no record at all: nothing says it was a reply
    assert _settle(ctx, NOW + SETTLE) == 0 and len(_live(ctx)) == 1


def test_the_same_connection_found_after_a_withdrawal_is_a_detection_of_its_own(ctx):
    _store(ctx, _rec(GATEWAY, NODE, 32681, at=NOW))
    _detect(ctx)
    _mirror_arrives(ctx)
    _settle(ctx, NOW + SETTLE)
    later = NOW + timedelta(hours=3)
    _store(ctx, _rec(GATEWAY, NODE, 32681, at=later, client="server", decision="potentially_blocked"), now=later)
    _detect(ctx, at=later, seen=later)
    _settle(ctx, later)
    assert [r["first_seen"] for r in _live(ctx)] == [_live(ctx)[0]["last_seen"]] and evaluate_lateral(ctx, now=later).fired == 1


def _alerted_before_the_upgrade(ctx):
    """As 6.20 left it: alerted at once, its records flagged echoes afterwards."""
    _store(ctx, _rec(GATEWAY, NODE, 32681, at=NOW))
    _detect(ctx, waits=False)
    assert evaluate_lateral(ctx, now=NOW).fired == 1
    _mirror_arrives(ctx)
    return list_alerts(ctx, AlertQuery(), now=NOW + minutes(6)).items[0].id


def test_an_alert_of_a_reply_half_is_withdrawn_and_counted_nowhere(ctx):
    alert_id = _alerted_before_the_upgrade(ctx)
    at = NOW + timedelta(days=1)
    assert _settle(ctx, at) == 1
    stands = list_alerts(ctx, AlertQuery(new_after=NOW - timedelta(days=1)), now=at)
    assert (stands.items, stands.new, stands.counts.medium, stands.counts.withdrawn) == ([], 0, 0, 1)
    gone = list_alerts(ctx, AlertQuery(withdrawn=True, group=True), now=at)
    assert [i.id for i in gone.items] == [alert_id] and gone.items[0].withdrawn
    assert alert_detail(ctx, alert_id).withdrawn


def test_a_withdrawn_alert_shows_the_connection_it_was_the_reply_of(ctx):
    alert_id = _alerted_before_the_upgrade(ctx)
    _settle(ctx, NOW + SETTLE)
    ev = alert_evidence(ctx, alert_id, now=NOW + SETTLE)
    assert ev.note == "reply" and [(r["src_ip"], r["dst_ip"], r["port"]) for r in ev.rows] == [(NODE, GATEWAY, 443)]
    kind, segment = evidence_segment(ctx, alert_id)
    assert kind == "flow" and segment["filter"]["src"]["ips"] == [NODE]
    assert [(p["port"], p["proto"]) for p in segment["filter"]["ports"]] == [(None, 6)]


def test_the_alerts_are_told_again_when_a_run_stopped_in_between(ctx, monkeypatch):
    _alerted_before_the_upgrade(ctx)

    def stopped(*a, **kw):
        raise RuntimeError("stopped")
    with monkeypatch.context() as m:
        m.setattr(settling.alert_store, "withdraw_alerts", stopped)
        with pytest.raises(RuntimeError):
            _settle(ctx, NOW + SETTLE)
    assert list_alerts(ctx, AlertQuery(), now=NOW + SETTLE).counts.withdrawn == 0
    back = NOW + timedelta(days=5)  # however long it was down
    _settle(ctx, back)
    assert list_alerts(ctx, AlertQuery(), now=back).counts.withdrawn == 1
    with ctx.flows().connect() as conn:
        assert analysis.withdrawn_untold(conn) == []


def test_evidence_is_found_after_a_vens_record_took_the_connection_over(ctx):
    """.106 alert 1677: raised on the firewall's record of 17:30:19; the VEN's came with 17:33:08 and is the one kept."""
    _store(ctx, _rec(GATEWAY, NODE, 22, at=NOW))
    _detect(ctx, detector="new_admin_connection", fp=f"new|ip:{GATEWAY}|ip:{NODE}|22|6", port=22, waits=False)
    evaluate_lateral(ctx, now=NOW)
    alert_id = list_alerts(ctx, AlertQuery(), now=NOW).items[0].id
    assert alert_evidence(ctx, alert_id, now=NOW).note is None and len(alert_evidence(ctx, alert_id, now=NOW).rows) == 1
    ven = _rec(GATEWAY, NODE, 22, at=NOW + minutes(3), client="server", decision="potentially_blocked")
    _store(ctx, replace(ven, direction=FlowDirection.INBOUND), now=NOW + minutes(10))
    ev = alert_evidence(ctx, alert_id, now=NOW + minutes(10))
    assert ev.note == "nearby" and [r["policy_decision"] for r in ev.rows] == ["potentially_blocked"]


@pytest.mark.parametrize(("later", "note"), [(timedelta(hours=1), "missing"), (timedelta(days=400), "expired")])
def test_evidence_that_is_not_there_says_which_way(ctx, later, note):
    _detect(ctx, waits=False)
    evaluate_lateral(ctx, now=NOW)
    alert_id = list_alerts(ctx, AlertQuery(), now=NOW).items[0].id
    ev = alert_evidence(ctx, alert_id, now=NOW + later)
    assert ev.rows == [] and ev.note == note


def test_the_siem_waits_and_never_gets_a_withdrawn_one(ctx):
    dest = type("Dest", (), {"mask_pii": False})()

    def sent(after=0):
        return [r.record_id for r in sources._detections(ctx, ctx.settings.current(), after, 100, dest)]
    _store(ctx, _rec(GATEWAY, NODE, 32681, at=NOW))
    _detect(ctx)                                                                        # 1: a reply half, waiting
    _detect(ctx, detector="fanout", fp=f"fanout|ip:{GATEWAY}", waits=False)             # 2: could be sent
    _settle(ctx, NOW)
    assert sent() == []  # in id order: the cursor must not pass the one that waits
    _mirror_arrives(ctx)
    _settle(ctx, NOW + SETTLE)
    assert sent() == [2]


def test_another_protocol_on_the_same_port_says_nothing(ctx):
    _store(ctx, _rec(GATEWAY, NODE, 32681, at=NOW),
           _rec(GATEWAY, NODE, 32681, at=NOW, proto=17, client="server", decision="potentially_blocked"))
    _detect(ctx)
    _mirror_arrives(ctx)
    assert _settle(ctx, NOW) == 0 and _live(ctx) == []
    assert _settle(ctx, NOW + SETTLE) == 1


def test_many_waiting_do_not_strand_the_oldest(ctx, monkeypatch):
    """Review: a cap on the newest would leave the oldest waiting for ever, and the SIEM behind it."""
    monkeypatch.setattr(settling, "BATCH", 2)
    for i in range(6):
        _detect(ctx, at=NOW + minutes(3 * i), fp=f"pairport|ip:{GATEWAY}|ip:{NODE}|{20000 + i}|6", port=20000 + i)
    _settle(ctx, NOW + SETTLE)
    assert [r["fingerprint"].split("|")[3] for r in _live(ctx)] == ["20000"]


def test_a_release_is_seen_past_a_mark_another_job_moved_on(ctx):
    """Review: a run begun earlier and written later than another's must not release below the rules' last mark."""
    _store(ctx, _rec(GATEWAY, NODE, 32681, at=NOW))
    _detect(ctx)
    later = NOW + SETTLE + minutes(1)
    _detect(ctx, detector="fanout", fp=f"fanout|ip:{GATEWAY}", waits=False, at=later)
    assert evaluate_lateral(ctx, now=later).fired == 1
    _settle(ctx, NOW + SETTLE)
    assert evaluate_lateral(ctx, now=later + minutes(1)).fired == 1


def test_a_withdrawn_alert_is_out_of_the_rules_page_and_the_siems_loss_count(ctx):
    alert_id = _alerted_before_the_upgrade(ctx)
    pce = ctx.settings.current().pce

    def counted():
        with ctx.db() as conn:
            rules = alert_store.rule_summaries(conn, pce_url=pce.url, org_id=pce.org_id, now=NOW + minutes(20))
            return sum(r.fired_7d for r in rules.values()), alert_store.count_notified_alerts_before(
                conn, NOW + timedelta(days=1), pce_url=pce.url, org_id=pce.org_id, after_id=0)
    assert counted() == (1, 1)
    _settle(ctx, NOW + SETTLE)
    with ctx.db() as conn:
        assert counted() == (0, 0) and alert_store.get_alert(conn, alert_id, pce_url=pce.url, org_id=pce.org_id)
    with ctx.flows().connect() as conn:
        assert analysis.count_detections_before(conn, NOW + timedelta(days=1), after_id=0) == 0


def test_a_withdrawal_holds_no_notification_back(ctx):
    alert_id = _alerted_before_the_upgrade(ctx)
    with ctx.db() as conn:
        conn.execute("UPDATE alert_deliveries SET status = 'pending' WHERE alert_id = ?", (alert_id,))
        conn.commit()
    _settle(ctx, NOW + SETTLE)
    with ctx.db() as conn:
        assert [d["status"] for d in alert_store.deliveries(conn, [alert_id])] == ["pending"]


def test_a_finding_of_two_protocols_stands_while_one_is_real(ctx):
    """Review: a reversal seen on TCP and UDP kept the first one's protocol, and was judged by it alone."""
    fp = f"reverse|ip:{GATEWAY}|ip:{NODE}"
    _store(ctx, _rec(GATEWAY, NODE, 32681, at=NOW),
           _rec(GATEWAY, NODE, 514, at=NOW, proto=17, client="server", decision="potentially_blocked"))
    _detect(ctx, detector="direction_reversal", fp=fp)
    with ctx.flows().connect() as conn:
        seg = json.loads(conn.execute("SELECT segment_json FROM detections").fetchone()[0])
        seg["filter"]["ports"] = [{"port": 32681, "proto": 6}, {"port": 514, "proto": 17}]
        conn.execute("UPDATE detections SET segment_json = ?", (json.dumps(seg),))
        conn.commit()
    _mirror_arrives(ctx)
    assert _settle(ctx, NOW + SETTLE) == 0 and len(_live(ctx)) == 1


def test_two_runs_within_a_millisecond_are_told_apart(ctx):
    _detect(ctx, detector="fanout", fp="fanout|a", waits=False)
    with ctx.flows().connect() as conn:
        assert analysis.next_stamp(conn, NOW + timedelta(microseconds=400)) == NOW + timedelta(milliseconds=1)
        assert analysis.next_stamp(conn, NOW + minutes(1)) == NOW + minutes(1)


def test_a_withdrawn_alerts_evidence_keeps_to_its_protocol(ctx):
    alert_id = _alerted_before_the_upgrade(ctx)
    _store(ctx, _rec(NODE, GATEWAY, 53, at=NOW, proto=17), now=NOW + minutes(5))
    _settle(ctx, NOW + SETTLE)
    assert [r["port"] for r in alert_evidence(ctx, alert_id, now=NOW + SETTLE).rows] == [443]
