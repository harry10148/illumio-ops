"""Alert evaluation over what each collection cycle brought: events, flow growth, detections, system state."""
import json
from datetime import timedelta
from pathlib import Path

import pytest

from illumio_ops.domain.flows import normalize_flow
from illumio_ops.domain.values import DataOrigin, IngestSource
from illumio_ops.pce.events import EventsPage
from illumio_ops.services.alerts import evaluate
from illumio_ops.services.alerts.evaluate import (
    evaluate_events,
    evaluate_lateral,
    evaluate_system,
    evaluate_traffic,
)
from illumio_ops.services.collect import events as ev
from illumio_ops.services.collect.events import run_events_cycle
from illumio_ops.store import alerts as store
from illumio_ops.store.flowdb import analysis, ingest_state, workloads
from illumio_ops.store.flowdb.analysis import DetectionWrite
from illumio_ops.store.flowdb.flows import upsert_flows
from tests.services.collect.conftest import (
    NOW,
    PCE,
    configured_ctx,
    minutes,
    raw_flow,
)

TAMPER = json.loads((Path(__file__).resolve().parents[2] / "fixtures" / "pce" / "events_tamper.json").read_text())


def _ts(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


class Pce:
    """Feeds run_events_cycle; each collect() call returns what was queued since the last."""

    def __init__(self, monkeypatch):
        self.items: list[dict] = []
        monkeypatch.setattr(ev, "fetch_events", lambda client, **kw: EventsPage(items=list(self.items), capped=False))

    def event(self, i, event_type, at, **extra):
        self.items.append({"href": f"/orgs/1/events/{i}", "event_type": event_type, "timestamp": _ts(at),
                           "status": extra.pop("status", "success"), "severity": extra.pop("severity", "info"),
                           "created_by": extra.pop("created_by", {"user": {"username": "admin"}}), **extra})


@pytest.fixture
def ctx(tmp_path):
    c = configured_ctx(tmp_path)
    with c.flows().connect() as conn:  # a traffic collection has succeeded (a first evaluation waits for one)
        ingest_state.mark_ok(conn, IngestSource.TRAFFIC, NOW - minutes(30), watermark=NOW - minutes(30), rows=0)
    return c


@pytest.fixture
def pce(monkeypatch):
    return Pce(monkeypatch)


def _alerts(ctx):
    with ctx.db() as conn:
        rows, _ = store.list_alerts(conn, pce_url=PCE["url"], org_id=PCE["org_id"], since=NOW - timedelta(days=30),
                                    limit=100, offset=0)
        return rows


def _collect_and_evaluate(ctx, pce, at):
    run_events_cycle(ctx, now=at)
    return evaluate_events(ctx, now=at)


# ── events ──

def test_first_run_does_not_alert_history(ctx, pce):
    pce.event(1, "rule_set.create", NOW - minutes(2))
    r = _collect_and_evaluate(ctx, pce, NOW)
    assert r.evaluated == 0 and _alerts(ctx) == []
    with ctx.db() as conn:
        assert store.eval_watermark(conn, "events", pce_url=PCE["url"], org_id=PCE["org_id"]) == "1"


def test_first_run_after_a_failed_collection_does_not_alert_the_cold_start(ctx, pce, monkeypatch):
    """The first collection failed: the evaluation must not start its watermark on the empty store, or the next
    cycle's 24-hour cold start is alerted on as new (review)."""
    def down(client, **kw):
        raise OSError("PCE unreachable")
    with monkeypatch.context() as m:
        m.setattr(ev, "fetch_events", down)
        try:
            run_events_cycle(ctx, now=NOW)
        except OSError:
            pass
        evaluate_events(ctx, now=NOW)
    pce.event(1, "rule_set.create", NOW - timedelta(hours=20))
    _collect_and_evaluate(ctx, pce, NOW + minutes(10))
    assert _alerts(ctx) == []
    pce.event(2, "rule_set.create", NOW + minutes(11))
    _collect_and_evaluate(ctx, pce, NOW + minutes(12))
    assert len(_alerts(ctx)) == 1


def test_backfill_events_not_evaluated(ctx, pce):
    from illumio_ops.domain.events import normalize_event
    from illumio_ops.store.flowdb.events import upsert_events
    _collect_and_evaluate(ctx, pce, NOW)
    with ctx.flows().connect() as conn:
        upsert_events(conn, [normalize_event({"href": "/orgs/1/events/b", "event_type": "rule_set.create",
                                              "timestamp": _ts(NOW - timedelta(days=3))})],
                      origin=DataOrigin.BACKFILL, now=NOW)
    assert evaluate_events(ctx, now=NOW + minutes(5)).evaluated == 0 and _alerts(ctx) == []


def test_event_id_not_reused_after_retention(ctx, pce):
    """The newest row deleted by retention gave its id to the next event, which the watermark had passed (review:
    a late old event as the highest id, removed, then a live one evaluated=0)."""
    _collect_and_evaluate(ctx, pce, NOW)
    pce.event(1, "rule_set.create", NOW + minutes(1))
    pce.event(2, "rule_set.update", NOW - timedelta(days=89))  # arrives late, stored last
    _collect_and_evaluate(ctx, pce, NOW + minutes(2))
    with ctx.flows().connect() as conn:
        top = conn.execute("SELECT max(id) FROM events").fetchone()[0]
        conn.execute("DELETE FROM events WHERE id = ?", (top,))  # retention
        conn.commit()
    pce.items.clear()
    pce.event(3, "rule_set.delete", NOW + minutes(3))
    assert _collect_and_evaluate(ctx, pce, NOW + minutes(4)).evaluated == 1


def test_pce_switch_during_evaluation_records_nothing(ctx, pce, monkeypatch):
    """The PCE changed between reading the events and recording them: nothing is recorded under either PCE, and
    the watermark stays (review: B's events were recorded as A's)."""
    _collect_and_evaluate(ctx, pce, NOW)
    pce.event(2, "rule_set.create", NOW + minutes(1))
    run_events_cycle(ctx, now=NOW + minutes(2))
    real = evaluate.events_after

    def switching(c, after, *, limit):
        rows = real(c, after, limit=limit)
        c.settings.update(c.settings.current().revision, lambda d: d["pce"].update({"url": "https://other.example"}))
        return rows
    monkeypatch.setattr(evaluate, "events_after", switching)
    evaluate_events(ctx, now=NOW + minutes(2))
    with ctx.db() as conn:
        assert conn.execute("SELECT count(*) FROM alerts").fetchone()[0] == 0
        assert store.eval_watermark(conn, "events", pce_url=PCE["url"], org_id=PCE["org_id"]) == "0"


def test_pce_reset_starts_alert_evaluation_over(ctx, pce):
    """A -> B -> A without an evaluation for B: A's old cursor must not survive the cleared store (review)."""
    from illumio_ops.services.collect.reset import reset_for_new_pce
    _collect_and_evaluate(ctx, pce, NOW)
    reset_for_new_pce(ctx, now=NOW + minutes(1))
    with ctx.db() as conn:
        assert store.eval_watermark(conn, "events", pce_url=PCE["url"], org_id=PCE["org_id"]) is None


def test_immediate_event_alert_recorded_with_evidence(ctx, pce):
    _collect_and_evaluate(ctx, pce, NOW)
    pce.event(2, "rule_set.create", NOW + minutes(3))
    r = _collect_and_evaluate(ctx, pce, NOW + minutes(5))
    [a] = _alerts(ctx)
    assert r.fired == 1 and a["pack_key"] == "rule_ruleset_change" and a["subject_key"] == "rule_set.create"
    evidence = json.loads(a["evidence_json"])
    assert evidence["kind"] == "event" and evidence["segment"]["filter"]["event_types"] == ["rule_set.create"]
    with ctx.db() as conn:
        assert [d["status"] for d in store.deliveries(conn, [a["id"]])] == ["no_channel"]


def test_count_rule_window(ctx, pce):
    _collect_and_evaluate(ctx, pce, NOW)
    for i in range(4):
        pce.event(10 + i, "user.sign_in", NOW + minutes(1 + i), status="failure")
    _collect_and_evaluate(ctx, pce, NOW + minutes(5))
    assert _alerts(ctx) == []
    pce.event(20, "user.sign_in", NOW + minutes(6), status="failure")
    _collect_and_evaluate(ctx, pce, NOW + minutes(7))
    [a] = _alerts(ctx)
    assert a["pack_key"] == "rule_login_failed" and json.loads(a["facts_json"])["matches"] == 5


def _refused(address, key="1ce1"):
    return {"status": "failure", "created_by": {"system": {}}, "notifications": [{"info": {
        "api_endpoint": "/api/v2/orgs/1/events", "api_method": "GET", "src_ip": address, "api_key_id": key}}]}


def test_an_alert_about_no_host_says_where_its_requests_came_from(ctx, pce):
    """.135, 2026-12-23: "5 request.authentication_failed events in 10 minutes", and nowhere whose."""
    _collect_and_evaluate(ctx, pce, NOW)
    for i, address in enumerate(["203.0.113.7", "203.0.113.7", "192.0.2.1"]):
        pce.event(10 + i, "request.authentication_failed", NOW + minutes(1 + i), **_refused(address))
    _collect_and_evaluate(ctx, pce, NOW + minutes(5))
    assert _alerts(ctx) == []
    for i in range(2):
        pce.event(20 + i, "request.authentication_failed", NOW + minutes(6 + i), **_refused("203.0.113.7"))
    pce.event(30, "request.authentication_failed", NOW - minutes(8), **_refused("198.51.100.1"))  # before the period
    _collect_and_evaluate(ctx, pce, NOW + minutes(8))
    [a] = _alerts(ctx)
    p = json.loads(a["params_json"])
    # all five of the period, the three collected earlier with the two that fired it
    assert [(c["address"], c["count"]) for c in p["callers"]] == [("203.0.113.7", 4), ("192.0.2.1", 1)]
    assert p["callers"][0]["api_keys"] == ["1ce1"] and p["callers_more"] == 0


def test_a_change_says_where_it_was_made_from_and_a_hosts_event_names_the_host(ctx, pce):
    _collect_and_evaluate(ctx, pce, NOW)
    pce.event(2, "rule_set.create", NOW + minutes(1), action={"src_ip": "192.0.2.5", "info": {"api_key_id": "77"}})
    pce.event(3, "agent.suspend", NOW + minutes(1), action={"src_ip": "10.0.0.9"},
              created_by={"ven": {"href": "/orgs/1/vens/v", "hostname": "web-01"}})
    _with_host(ctx, "/orgs/1/vens/v")
    _collect_and_evaluate(ctx, pce, NOW + minutes(5))
    said = {a["pack_key"]: json.loads(a["params_json"]) for a in _alerts(ctx)}
    assert said["rule_ruleset_change"]["callers"][0]["address"] == "192.0.2.5"
    assert "callers" not in said["rule_agent_suspend"] and said["rule_agent_suspend"]["hosts"]


def _fail_once(monkeypatch, nth):
    """Make the nth alert write of the run fail once, as a full disk or a locked database would."""
    real, calls = store.insert_alert, []

    def flaky(conn, **kw):
        calls.append(1)
        if len(calls) == nth:
            raise OSError("disk I/O error")
        return real(conn, **kw)
    monkeypatch.setattr(evaluate.store, "insert_alert", flaky)


def test_failed_alert_write_is_retried_not_swallowed_by_cooldown(ctx, pce, monkeypatch):
    """The cooldown was saved before the alert was written: a failed write left the next try suppressed, no
    alert at all (review)."""
    _collect_and_evaluate(ctx, pce, NOW)
    pce.event(2, "rule_set.create", NOW + minutes(1))
    _fail_once(monkeypatch, 1)
    with pytest.raises(OSError):
        _collect_and_evaluate(ctx, pce, NOW + minutes(2))
    r = evaluate_events(ctx, now=NOW + minutes(3))
    assert (r.fired, r.suppressed) == (1, 0) and len(_alerts(ctx)) == 1


def test_retried_batch_does_not_repeat_its_alerts(ctx, pce, monkeypatch):
    """A batch is recorded whole or not at all: on retry, the alerts written before the failure are not written
    again (a lateral rule's cooldown is 0, so nothing else would stop them)."""
    def no_cooldown(d):
        for r in d["alerts"]["rules"]:
            if r["pack_key"] == "rule_ruleset_change":
                r["cooldown_minutes"] = 0
    ctx.settings.update(ctx.settings.current().revision, no_cooldown)
    _collect_and_evaluate(ctx, pce, NOW)
    pce.event(2, "rule_set.create", NOW + minutes(1))
    pce.event(3, "rule_set.delete", NOW + minutes(1))
    _fail_once(monkeypatch, 2)
    with pytest.raises(OSError):
        _collect_and_evaluate(ctx, pce, NOW + minutes(2))
    evaluate_events(ctx, now=NOW + minutes(3))
    assert sorted(a["subject_key"] for a in _alerts(ctx)) == ["rule_set.create", "rule_set.delete"]


def test_cooldown_suppresses_and_counts(ctx, pce):
    _collect_and_evaluate(ctx, pce, NOW)
    pce.event(2, "rule_set.create", NOW + minutes(1))
    _collect_and_evaluate(ctx, pce, NOW + minutes(2))
    pce.event(3, "rule_set.update", NOW + minutes(3))  # same rule, no host: per event type
    pce.event(4, "rule_set.create", NOW + minutes(3))
    r = _collect_and_evaluate(ctx, pce, NOW + minutes(4))
    assert (r.fired, r.suppressed) == (1, 1) and len(_alerts(ctx)) == 2


def _with_host(ctx, ven_href, href="/orgs/1/workloads/w-9"):
    with ctx.flows().connect() as conn:
        workloads.replace_inventory(conn, [workloads.WorkloadRow(
            href=href, hostname="h9", name=None, managed=1, enforcement_mode=None, visibility_level=None, os_id=None,
            ven_version=None, ven_href=ven_href, label_set=None, online=1, risk_exposure=None, risk_percent=None,
            risk_updated_at=None, fetched_at="x")])


def test_tamper_with_known_cause_grouped_not_sent(ctx, pce):
    from illumio_ops.services.analysis.tamper import add_annotation
    _collect_and_evaluate(ctx, pce, NOW)
    raw = json.loads(json.dumps(TAMPER[0]))
    raw["timestamp"] = _ts(NOW + minutes(1))
    _with_host(ctx, raw["created_by"]["ven"]["href"])
    add_annotation(ctx, host_href="/orgs/1/workloads/w-9", pattern=None, process=None, reason="NetBird", by="t")
    pce.items.append(raw)
    _collect_and_evaluate(ctx, pce, NOW + minutes(2))
    [a] = _alerts(ctx)
    params = json.loads(a["params_json"])
    assert a["grouped_annotation"] is not None and a["subject_key"] == "/orgs/1/workloads/w-9"
    assert params["pattern"] == "too_few" and "classification" in params
    with ctx.db() as conn:
        assert [d["status"] for d in store.deliveries(conn, [a["id"]])] == ["grouped"]


def test_tamper_known_cause_only_groups_its_own_host(ctx, pce):
    """A batch with tampering on two hosts, one with a known cause: only that host's alert is grouped (review:
    both were, from the first host's reading)."""
    from illumio_ops.services.analysis.tamper import add_annotation
    _collect_and_evaluate(ctx, pce, NOW)
    a_raw, b_raw = json.loads(json.dumps(TAMPER[0])), json.loads(json.dumps(TAMPER[0]))
    b_raw["href"] = "/orgs/1/events/b-1"
    b_raw["created_by"]["ven"]["href"] = "/orgs/1/vens/v-b"
    for raw in (a_raw, b_raw):
        raw["timestamp"] = _ts(NOW + minutes(1))
    with ctx.flows().connect() as conn:
        workloads.replace_inventory(conn, [workloads.WorkloadRow(
            href=href, hostname=name, name=None, managed=1, enforcement_mode=None, visibility_level=None,
            os_id=None, ven_version=None, ven_href=ven, label_set=None, online=1, risk_exposure=None,
            risk_percent=None, risk_updated_at=None, fetched_at="x")
            for href, name, ven in (("/orgs/1/workloads/w-9", "h9", a_raw["created_by"]["ven"]["href"]),
                                    ("/orgs/1/workloads/w-8", "h8", "/orgs/1/vens/v-b"))])
    add_annotation(ctx, host_href="/orgs/1/workloads/w-9", pattern=None, process=None, reason="NetBird", by="t")
    pce.items += [a_raw, b_raw]
    _collect_and_evaluate(ctx, pce, NOW + minutes(2))
    grouped = {a["subject_key"]: a["grouped_annotation"] for a in _alerts(ctx)}
    assert grouped["/orgs/1/workloads/w-9"] is not None and grouped["/orgs/1/workloads/w-8"] is None


def test_late_event_marked_late(ctx, pce):
    _collect_and_evaluate(ctx, pce, NOW)
    pce.event(2, "rule_set.create", NOW - timedelta(hours=5))
    _collect_and_evaluate(ctx, pce, NOW + minutes(5))
    assert [a["late"] for a in _alerts(ctx)] == [1]


def test_event_batches_capped(ctx, pce, monkeypatch):
    _collect_and_evaluate(ctx, pce, NOW)
    for i in range(5):
        pce.event(30 + i, "rule_set.create", NOW + minutes(1))
    monkeypatch.setattr(evaluate, "EVENT_BATCH", 2)
    monkeypatch.setattr(evaluate, "EVENT_BATCHES", 1)
    assert _collect_and_evaluate(ctx, pce, NOW + minutes(2)).evaluated == 2
    assert evaluate_events(ctx, now=NOW + minutes(3)).evaluated == 2


def test_first_run_after_switch_starts_now(ctx, pce):
    from illumio_ops.services.collect.reset import reset_for_new_pce
    for i in range(3):
        pce.event(i, "user.login", NOW - minutes(1))
    _collect_and_evaluate(ctx, pce, NOW)  # PCE A: watermark at id 3
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["pce"].update({"url": "https://b.example:8443"}))
    reset_for_new_pce(ctx, now=NOW)
    pce.items = []
    pce.event(50, "rule_set.create", NOW + minutes(1))  # PCE B's store starts at id 1
    r = _collect_and_evaluate(ctx, pce, NOW + minutes(2))
    assert r.evaluated == 0  # a first run for B, though id 1 is below A's watermark 3
    pce.event(51, "rule_set.create", NOW + minutes(3))
    assert _collect_and_evaluate(ctx, pce, NOW + minutes(4)).fired == 1


# ── flow growth ──

def _blocked(ctx, at, conns, *, src=1):
    raw = raw_flow(src, at - minutes(5), at)
    raw["policy_decision"] = "blocked"
    raw["num_connections"] = conns
    with ctx.flows().connect() as conn:
        upsert_flows(conn, [normalize_flow(raw)], origin=DataOrigin.INGEST, now=at, increments="cycle")
        ingest_state.add_coverage(conn, IngestSource.TRAFFIC, NOW - timedelta(days=1), at)
        ingest_state.mark_ok(conn, IngestSource.TRAFFIC, at, watermark=at, rows=1)


def test_traffic_rule_fires_on_growth(ctx):
    evaluate_traffic(ctx, now=NOW)  # first run
    _blocked(ctx, NOW + minutes(5), 30)
    r = evaluate_traffic(ctx, now=NOW + minutes(5))
    [a] = _alerts(ctx)
    assert r.fired == 1 and a["pack_key"] == "rule_high_blocked" and json.loads(a["facts_json"])["connections"] == 30
    assert json.loads(a["evidence_json"])["kind"] == "flow"
    _blocked(ctx, NOW + minutes(15), 40)  # grew by 10 only
    assert evaluate_traffic(ctx, now=NOW + minutes(15)).fired == 0


def test_traffic_rule_incomplete_with_gap(ctx):
    evaluate_traffic(ctx, now=NOW)
    _blocked(ctx, NOW + minutes(5), 30)
    with ctx.flows().connect() as conn:
        ingest_state.record_gap(conn, IngestSource.TRAFFIC, NOW, NOW + minutes(2), "failed", "x", NOW)
    r = evaluate_traffic(ctx, now=NOW + minutes(5))
    pack = next(rid for rid, st in r.statuses.items() if st == "incomplete")
    [a] = _alerts(ctx)
    assert a["rule_id"] == pack and json.loads(a["confidence_json"])["incomplete_gaps"]


def test_lightweight_mode_collection_off(tmp_path):
    ctx = configured_ctx(tmp_path, mode="lightweight")
    r = evaluate_traffic(ctx, now=NOW)
    assert r.statuses and set(r.statuses.values()) == {"collection_off"}


def test_volume_no_byte_data_status(ctx):
    rule = {"id": "c" * 32, "name": "big", "pack_key": None, "enabled": True, "notify": True, "severity": "medium",
            "cooldown_minutes": 0, "throttle": None, "type": "volume", "condition": {}, "threshold_mb": 0.001,
            "window_minutes": 10}
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["alerts"]["rules"].append(rule))
    evaluate_traffic(ctx, now=NOW)
    _blocked(ctx, NOW + minutes(5), 30)
    assert evaluate_traffic(ctx, now=NOW + minutes(5)).statuses["c" * 32] == "no_data"


# ── lateral ──

def _detect(ctx, severity="medium", fp="fanout|h1", at=NOW, ends=(("s", "/orgs/1/workloads/h1", "10.0.0.1"),)):
    from illumio_ops.domain.filter import FilterSpec
    from illumio_ops.domain.segment import FlowSegment
    from illumio_ops.domain.values import SegmentView
    seg = FlowSegment(filter=FilterSpec(start=at - minutes(60), end=at), view=SegmentView.DETAIL, limit=200)
    with ctx.flows().connect() as conn:
        analysis.upsert_detections(conn, [DetectionWrite(
            detector="fanout", fingerprint=fp, subject_key="/orgs/1/workloads/h1", severity=severity,
            first_seen=at - minutes(30), last_seen=at, critical_asset=False,
            summary_json=json.dumps({"targets": 12, "window_minutes": 60}), segment_json=seg.model_dump_json(),
            confidence_json="{}", ends_json=json.dumps(ends))], dedup={"fanout": timedelta(hours=1)}, late=False, at=at)


def test_lateral_alert_on_new_detection(ctx):
    evaluate_lateral(ctx, now=NOW)
    _detect(ctx, at=NOW + minutes(1))
    assert evaluate_lateral(ctx, now=NOW + minutes(2)).fired == 1
    [a] = _alerts(ctx)
    assert a["message_key"] == "focus_title_fanout" and a["subject_key"] == "fanout|h1"


def test_lateral_realert_on_severity_rise_only(ctx):
    evaluate_lateral(ctx, now=NOW)
    _detect(ctx, at=NOW + minutes(1))
    evaluate_lateral(ctx, now=NOW + minutes(2))
    _detect(ctx, at=NOW + minutes(3))  # a repeat, same severity
    assert evaluate_lateral(ctx, now=NOW + minutes(4)).fired == 0
    _detect(ctx, severity="high", at=NOW + minutes(5))
    assert evaluate_lateral(ctx, now=NOW + minutes(6)).fired == 1
    assert [a["severity"] for a in _alerts(ctx)] == ["high", "medium"]


def _lateral_rules(ctx, **values):
    def change(d):
        for r in d["alerts"]["rules"]:
            if r["type"] == "lateral":
                r.update(values)
    ctx.settings.update(ctx.settings.current().revision, change)


SCAN = (("s", "ip:66.132.186.241", "66.132.186.241"), ("t", "ip:114.35.37.162", "114.35.37.162"))
EGRESS = (("s", "/orgs/1/workloads/h1", "10.0.0.1"), ("t", "ip:20.27.177.113", "20.27.177.113"))


def test_default_lateral_rules_leave_the_internet_side_out(ctx):
    # User 2026-10-31: the exclusion is for alerts. The scan and the egress are detections (the lateral page shows
    # them) but no default rule alerts on them; an east-west one still alerts.
    evaluate_lateral(ctx, now=NOW)
    _detect(ctx, fp="fanout|scan", at=NOW + minutes(1), ends=SCAN)
    _detect(ctx, fp="fanout|egress", at=NOW + minutes(1), ends=EGRESS)
    _detect(ctx, fp="fanout|h1", at=NOW + minutes(1))
    assert evaluate_lateral(ctx, now=NOW + minutes(2)).fired == 1
    assert [a["subject_key"] for a in _alerts(ctx)] == ["fanout|h1"]


def test_a_rule_without_exclusion_alerts_on_the_internet_side(ctx):
    _lateral_rules(ctx, exclude=None)
    evaluate_lateral(ctx, now=NOW)
    _detect(ctx, fp="fanout|scan", at=NOW + minutes(1), ends=SCAN)
    assert evaluate_lateral(ctx, now=NOW + minutes(2)).fired == 1


def test_a_rule_leaves_out_an_address_range(ctx):
    _lateral_rules(ctx, exclude={"ips": ["10.0.0.0/24"]})
    evaluate_lateral(ctx, now=NOW)
    _detect(ctx, at=NOW + minutes(1))
    assert evaluate_lateral(ctx, now=NOW + minutes(2)).fired == 0


def test_lateral_alerts_when_a_detection_first_reaches_the_floor(ctx):
    """New at medium under a high floor: nothing; risen to high later: the rule's first alert for it (review: the
    rise was judged against an alert that never existed)."""
    _lateral_rules(ctx, min_severity="high")
    evaluate_lateral(ctx, now=NOW)
    _detect(ctx, at=NOW + minutes(1))
    assert evaluate_lateral(ctx, now=NOW + minutes(2)).fired == 0
    _detect(ctx, severity="high", at=NOW + minutes(3))
    assert evaluate_lateral(ctx, now=NOW + minutes(4)).fired == 1


def test_detection_older_than_alerting_does_not_alert_on_update(ctx):
    """A detection that existed before the first evaluation is history (spec §7): its next update, at the same
    severity, is not an alert (.106 after the fix-pass deploy: one did)."""
    _detect(ctx, at=NOW - minutes(5))
    evaluate_lateral(ctx, now=NOW)
    _detect(ctx, at=NOW + minutes(1))
    assert evaluate_lateral(ctx, now=NOW + minutes(2)).fired == 0
    _detect(ctx, severity="high", at=NOW + minutes(3))  # but a rise still alerts
    assert evaluate_lateral(ctx, now=NOW + minutes(4)).fired == 1


@pytest.mark.parametrize(("severity", "fired"), [("high", 1), ("critical", 1), ("medium", 0)])
def test_a_high_detection_still_going_alerts_a_rule_that_never_saw_it(ctx, severity, fired):
    """.106: an account on ten hosts' management ports since 12-01 said nothing to the rule 6.21.0 added for it."""
    _detect(ctx, severity=severity, at=NOW - minutes(10))
    evaluate_lateral(ctx, now=NOW)
    _detect(ctx, severity=severity, at=NOW + minutes(1))
    with ctx.flows().connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM detections").fetchone()[0] == 1  # the same one, seen again
    assert evaluate_lateral(ctx, now=NOW + minutes(2)).fired == fired
    _detect(ctx, severity=severity, at=NOW + minutes(3))
    assert evaluate_lateral(ctx, now=NOW + minutes(4)).fired == 0  # once


def test_a_high_detection_that_stopped_is_history(ctx):
    _detect(ctx, severity="high", at=NOW - timedelta(days=3))
    evaluate_lateral(ctx, now=NOW - timedelta(days=2))
    with ctx.flows().connect() as conn:  # changed since, though last seen days ago (a late pass)
        conn.execute("UPDATE detections SET updated_at = ?", (NOW.isoformat(timespec="milliseconds"),))
    assert evaluate_lateral(ctx, now=NOW + minutes(1)).fired == 0


def test_a_rule_can_send_only_from_a_severity(ctx):
    _lateral_rules(ctx, notify=True, notify_min_severity="high")
    evaluate_lateral(ctx, now=NOW)
    _detect(ctx, fp="fanout|a", at=NOW + minutes(1))
    _detect(ctx, fp="fanout|b", severity="high", at=NOW + minutes(1))
    evaluate_lateral(ctx, now=NOW + minutes(2))
    assert {(r["severity"], r["notify"]) for r in _alerts(ctx)} == {("medium", 0), ("high", 1)}


def test_rise_held_by_cooldown_alerts_after_it(ctx):
    """A rise the cooldown held back is not marked seen: once the cooldown is over, the next update alerts
    (security review: the escalation was lost)."""
    _lateral_rules(ctx, cooldown_minutes=60)
    evaluate_lateral(ctx, now=NOW)
    _detect(ctx, at=NOW + minutes(1))
    assert evaluate_lateral(ctx, now=NOW + minutes(2)).fired == 1
    _detect(ctx, severity="high", at=NOW + minutes(3))
    assert evaluate_lateral(ctx, now=NOW + minutes(4)).suppressed == 1
    _detect(ctx, severity="high", at=NOW + minutes(70))
    assert evaluate_lateral(ctx, now=NOW + minutes(71)).fired == 1


def test_lateral_fixed_rule_severity_does_not_realert(ctx):
    """The rule's own severity is the alert's, not the detection's: a repeat is not a rise (review)."""
    _lateral_rules(ctx, severity="low")
    evaluate_lateral(ctx, now=NOW)
    _detect(ctx, severity="high", at=NOW + minutes(1))
    assert evaluate_lateral(ctx, now=NOW + minutes(2)).fired == 1
    _detect(ctx, severity="high", at=NOW + minutes(3))
    assert evaluate_lateral(ctx, now=NOW + minutes(4)).fired == 0


def test_concurrent_lateral_evaluations_alert_once(ctx, monkeypatch):
    """collect_traffic and collect_backfill both evaluate lateral rules; run together, both read the same
    watermark and each recorded the detection (review)."""
    import threading
    import time as _time
    evaluate_lateral(ctx, now=NOW)
    _detect(ctx, at=NOW + minutes(1))
    real = evaluate.analysis.detections_changed_since

    def slow(conn, mark, *, limit):
        rows = real(conn, mark, limit=limit)
        _time.sleep(0.3)
        return rows
    monkeypatch.setattr(evaluate.analysis, "detections_changed_since", slow)
    threads = [threading.Thread(target=evaluate_lateral, args=(ctx,), kwargs={"now": NOW + minutes(2)})
               for _ in range(2)]
    for t in threads:
        t.start()
        _time.sleep(0.05)
    for t in threads:
        t.join()
    assert len(_alerts(ctx)) == 1


def test_lateral_notify_false_recorded(ctx):
    def quiet(d):
        for r in d["alerts"]["rules"]:
            if r["type"] == "lateral":
                r["notify"] = False
    ctx.settings.update(ctx.settings.current().revision, quiet)
    evaluate_lateral(ctx, now=NOW)
    _detect(ctx, at=NOW + minutes(1))
    evaluate_lateral(ctx, now=NOW + minutes(2))
    [a] = _alerts(ctx)
    with ctx.db() as conn:
        assert [d["status"] for d in store.deliveries(conn, [a["id"]])] == ["not_notified"]


# ── system ──

def test_collection_failing_after_three(ctx):
    evaluate_system(ctx, now=NOW)
    with ctx.flows().connect() as conn:
        for _ in range(3):
            ingest_state.mark_failed(conn, IngestSource.TRAFFIC, NOW, "timeout")
    evaluate_system(ctx, now=NOW + minutes(1))
    assert [a["subject_key"] for a in _alerts(ctx)] == ["collection_failing:traffic"]


def test_data_loss_new_gap_once(ctx):
    evaluate_system(ctx, now=NOW)
    with ctx.flows().connect() as conn:
        ingest_state.record_gap(conn, IngestSource.EVENTS, NOW - minutes(30), NOW, "truncated", "cap", NOW)
    assert evaluate_system(ctx, now=NOW + minutes(1)).fired == 1
    assert evaluate_system(ctx, now=NOW + timedelta(hours=2)).fired == 0


def test_probe_only_run_does_not_skip_gaps(ctx):
    from illumio_ops.domain.values import SystemCheck
    evaluate_system(ctx, now=NOW)
    with ctx.flows().connect() as conn:
        ingest_state.record_gap(conn, IngestSource.EVENTS, NOW - minutes(30), NOW, "truncated", "x", NOW)
    evaluate_system(ctx, now=NOW + minutes(1), checks={SystemCheck.PCE_HEALTH})
    assert evaluate_system(ctx, now=NOW + minutes(2)).fired == 1


def test_job_failing_uses_consecutive(ctx):
    from illumio_ops.store.job_health import record_finish, record_start
    evaluate_system(ctx, now=NOW)
    with ctx.db() as conn:
        record_start(conn, "collect_traffic", NOW)
        for err in ("a", "b", None, "c", "d"):
            record_finish(conn, "collect_traffic", NOW, err)
    assert evaluate_system(ctx, now=NOW + minutes(1)).fired == 0  # 2 in a row after a success
    with ctx.db() as conn:
        record_finish(conn, "collect_traffic", NOW, "e")
    assert evaluate_system(ctx, now=NOW + minutes(2)).fired == 1


def test_pce_health_from_probe(ctx, monkeypatch):
    from datetime import UTC, datetime

    from illumio_ops.domain.values import ProbeName
    from illumio_ops.pce.health import ProbeResult
    from illumio_ops.services import pce_health
    now = datetime.now(UTC)
    monkeypatch.setattr(pce_health, "latest", lambda c: (now, [
        ProbeResult(ProbeName.HEALTH, False, 200, "critical", "probe_health_bad", ("database_monitor is down",))]))
    streak = iter([1, 2, 3])
    monkeypatch.setattr(pce_health, "failing_streak", lambda c: next(streak))
    assert evaluate_system(ctx, now=now).fired == 0  # one failed check is not reported
    evaluate_system(ctx, now=now)
    r = evaluate_system(ctx, now=now)
    assert r.fired == 0  # within the cooldown of the first run's alert
    rows = [x for x in _alerts(ctx) if x["subject_key"] == "pce_health"]
    assert len(rows) == 1
    params = json.loads(rows[0]["params_json"])
    assert params["failures"] == ["health"] and params["notes"] == ["database_monitor is down"]


def test_lateral_batches_do_not_skip_detections_sharing_an_update_time(ctx, monkeypatch):
    # One detection run stamps every row it writes with the same updated_at (44k rows at scale, P3 Task 15):
    # a watermark on updated_at alone skipped the rest of a batch cut inside that stamp.
    evaluate_lateral(ctx, now=NOW)
    for i in range(3):
        _detect(ctx, fp=f"fanout|h{i}", at=NOW + minutes(1))
    monkeypatch.setattr(evaluate, "DETECTION_BATCH", 1)
    assert evaluate_lateral(ctx, now=NOW + minutes(2)).fired == 3
    assert evaluate_lateral(ctx, now=NOW + minutes(3)).fired == 0


def test_traffic_and_lateral_wait_for_a_successful_collection(tmp_path):
    fresh = configured_ctx(tmp_path)
    evaluate_traffic(fresh, now=NOW)
    evaluate_lateral(fresh, now=NOW)
    with fresh.db() as conn:
        assert [store.eval_watermark(conn, src, pce_url=PCE["url"], org_id=PCE["org_id"])
                for src in ("traffic", "lateral")] == [None, None]


# ── known detections (spec §6.5.8: marked known, still recorded, not sent) ────

def _mark(ctx, *, fingerprint="fanout|h1", subject="/orgs/1/workloads/h1", pce_url=None, reason="nightly backup"):
    from illumio_ops.store import detection_annotations
    with ctx.db() as conn:
        return detection_annotations.add(conn, pce_url=pce_url or PCE["url"], org_id=PCE["org_id"], detector="fanout",
                                         subject_key=subject, fingerprint=fingerprint, reason=reason,
                                         created_by="illumio", at=NOW)


def test_known_detection_is_grouped(ctx):
    mark = _mark(ctx)
    evaluate_lateral(ctx, now=NOW)
    _detect(ctx, at=NOW + minutes(1))
    assert evaluate_lateral(ctx, now=NOW + minutes(2)).fired == 1
    [a] = _alerts(ctx)
    assert a["grouped_annotation"] == mark and a["notify"] == 0
    assert json.loads(a["params_json"])["known_reason"] == "nightly backup"


def test_known_subject_groups_every_detection_of_that_kind(ctx):
    _mark(ctx, fingerprint=None)
    evaluate_lateral(ctx, now=NOW)
    _detect(ctx, fp="fanout|h1-other", at=NOW + minutes(1))
    evaluate_lateral(ctx, now=NOW + minutes(2))
    [a] = _alerts(ctx)
    assert a["grouped_annotation"] is not None


def test_known_mark_of_other_fingerprint_or_pce_ignored(ctx):
    _mark(ctx, fingerprint="fanout|elsewhere")
    _mark(ctx, pce_url="https://other.example:8443")
    evaluate_lateral(ctx, now=NOW)
    _detect(ctx, at=NOW + minutes(1))
    evaluate_lateral(ctx, now=NOW + minutes(2))
    [a] = _alerts(ctx)
    assert a["grouped_annotation"] is None and a["notify"] == 1


# ── P8: an upgrade from 5.x continues where 5.x's event alerts stopped ──

def test_an_upgrade_alerts_the_events_after_where_5x_stopped(ctx, pce):
    # The migrator leaves the 5.x floor as the watermark: events after it were never evaluated (the service was down)
    with ctx.db() as conn:
        store.set_eval_watermark(conn, "events", "t:" + (NOW - minutes(30)).isoformat(), pce_url=PCE["url"],
                                 org_id=PCE["org_id"])
    pce.event(1, "rule_set.create", NOW - minutes(60))  # 5.x evaluated it
    pce.event(2, "rule_set.create", NOW - minutes(10))  # during the upgrade
    r = _collect_and_evaluate(ctx, pce, NOW)
    assert r.evaluated == 1 and len(_alerts(ctx)) == 1
    with ctx.db() as conn:
        assert store.eval_watermark(conn, "events", pce_url=PCE["url"], org_id=PCE["org_id"]) == "2"


def test_an_upgrade_floor_waits_for_the_first_events(ctx, pce):
    with ctx.db() as conn:
        store.set_eval_watermark(conn, "events", "t:" + (NOW - minutes(30)).isoformat(), pce_url=PCE["url"],
                                 org_id=PCE["org_id"])
    assert evaluate_events(ctx, now=NOW).evaluated == 0  # nothing collected yet: the floor stays
    with ctx.db() as conn:
        assert store.eval_watermark(conn, "events", pce_url=PCE["url"], org_id=PCE["org_id"]).startswith("t:")


# ── what the collection's rhythm must not hide (6.27.0) ──

@pytest.mark.parametrize("times,cycles", [
    ([1, 3, 5, 8, 10.5], [5, 10, 15, 20]),                    # five in nine and a half minutes, over three collections
    ([5, 5.2, 5.4, 5.6, 5.8, 6, 6.5, 7], [30, 35]),           # all collected after a half-hour outage
])
def test_a_count_rule_follows_the_events_not_the_collections(ctx, pce, times, cycles):
    _collect_and_evaluate(ctx, pce, NOW)
    left = list(enumerate(times, 1))
    for c in cycles:
        for i, t in [x for x in left if x[1] <= c]:
            pce.event(i, "user.sign_in", NOW + timedelta(minutes=t), status="failure")
            left.remove((i, t))
        _collect_and_evaluate(ctx, pce, NOW + minutes(c))
    [a] = [a for a in _alerts(ctx) if a["pack_key"] == "rule_login_failed"]
    assert json.loads(a["facts_json"])["matches"] >= 5


def test_a_count_rule_does_not_add_up_what_lies_further_apart(ctx, pce):
    _collect_and_evaluate(ctx, pce, NOW)
    for i, t in enumerate([1, 4, 8, 12, 16, 20], 1):  # six, never five within ten minutes
        pce.event(i, "user.sign_in", NOW + minutes(t), status="failure")
    _collect_and_evaluate(ctx, pce, NOW + minutes(30))
    assert _alerts(ctx) == []


def test_a_second_persons_change_is_not_held_back_by_the_firsts(ctx, pce):
    _collect_and_evaluate(ctx, pce, NOW)
    for i, (t, who) in enumerate([(1, "alice"), (20, "mallory"), (30, "alice")], 1):
        pce.event(i, "sec_policy.create", NOW + minutes(t), created_by={"user": {"username": who}})
        _collect_and_evaluate(ctx, pce, NOW + minutes(t + 4))
    said = [(a["subject_key"], json.loads(a["params_json"])["actors"]) for a in reversed(_alerts(ctx))]
    assert said == [("sec_policy.create", ["alice"]), ("sec_policy.create", ["mallory"])]  # her second is within the hour


def _strikes(ctx, channel, n, error="timed out"):
    with ctx.db() as conn:
        store.save_channel_state(conn, channel, consecutive_failures=n, cooldown_until=None, last_error=error, last_ok_at=NOW)


def test_a_channel_that_does_not_send_is_reported_through_the_others(ctx):
    def on(d):
        d["alerts"]["channels"]["line"].update(enabled=True, access_token="t", target_id="U1")
        d["alerts"]["channels"]["webhook"].update(enabled=True, url="https://hook.example/x")
    ctx.settings.update(ctx.settings.current().revision, on)
    evaluate_system(ctx, now=NOW)
    _strikes(ctx, "line", 2)
    _strikes(ctx, "telegram", 9)  # not on
    assert evaluate_system(ctx, now=NOW + minutes(1)).fired == 0
    _strikes(ctx, "line", 3)
    assert evaluate_system(ctx, now=NOW + minutes(2)).fired == 1
    assert evaluate_system(ctx, now=NOW + timedelta(hours=3)).fired == 0  # every four hours
    [a] = _alerts(ctx)
    assert (a["pack_key"], a["subject_key"]) == ("rule_system_channel_failing", "channel_failing:line")
    from illumio_ops.domain.values import Language
    from illumio_ops.services.alerts.messages import alert_view, summary
    text = summary(alert_view(a), Language.EN)
    assert "LINE" in text and "3 times in a row: timed out" in text


def test_a_count_alert_speaks_only_of_the_events_of_its_period(ctx, pce, monkeypatch):
    """Five failures yesterday and one critical event today, collected together: the alert is about yesterday's."""
    asked = []
    real = evaluate.events_in_window
    monkeypatch.setattr(evaluate, "events_in_window",
                        lambda c, *, start, end, exact_types: asked.append(end - start) or real(c, start=start, end=end, exact_types=exact_types))
    _collect_and_evaluate(ctx, pce, NOW)
    for i in range(1, 6):
        pce.event(i, "user.sign_in", NOW - timedelta(hours=20) + minutes(i), status="failure", severity="info")
    pce.event(9, "user.sign_in", NOW + minutes(1), status="failure", severity="err")
    _collect_and_evaluate(ctx, pce, NOW + minutes(5))
    [a] = _alerts(ctx)
    facts = json.loads(a["facts_json"])
    assert (facts["matches"], facts["new_matches"], a["severity"], a["late"]) == (5, 5, "low", 1)
    assert a["last_seen"] < NOW.isoformat()
    assert max(asked) < timedelta(hours=1)  # not the twenty hours in between


def test_a_bigger_harmless_burst_does_not_hide_a_severe_one_in_the_same_batch(ctx, pce):
    """Eight harmless failures and, hours later, five severe ones, collected together (security review, 6.27.0)."""
    _collect_and_evaluate(ctx, pce, NOW)
    for i in range(1, 9):
        pce.event(i, "user.sign_in", NOW - timedelta(hours=20) + minutes(i), status="failure", severity="info")
    for i in range(11, 16):
        pce.event(i, "user.sign_in", NOW - minutes(20 - i), status="failure", severity="err")
    _collect_and_evaluate(ctx, pce, NOW + minutes(5))
    [a] = _alerts(ctx)
    facts = json.loads(a["facts_json"])
    assert (facts["matches"], facts["new_matches"], a["severity"], a["late"]) == (8, 13, "high", 0)


def test_a_job_that_does_not_end_is_reported(ctx):
    from illumio_ops.domain.values import Language
    from illumio_ops.services.alerts.messages import alert_view, summary
    from illumio_ops.store.job_health import record_finish, record_start
    evaluate_system(ctx, now=NOW)
    with ctx.db() as conn:
        for job in ("alerts_dispatch", "collect_backfill", "siem_dispatch"):
            record_start(conn, job, NOW)
        record_finish(conn, "siem_dispatch", NOW + minutes(1), None)
    assert evaluate_system(ctx, now=NOW + minutes(119)).fired == 0
    assert evaluate_system(ctx, now=NOW + minutes(121)).fired == 1  # a backfill may take a day
    [a] = _alerts(ctx)
    assert a["subject_key"] == "job_failing:alerts_dispatch:stuck"
    assert summary(alert_view(a), Language.EN).startswith("Background job Alert notifications has been running for 121 minutes")
