"""Alerts API: the list and detail of the current PCE's alerts, their evidence, notes and policy explanation."""
from datetime import UTC, datetime, timedelta

from illumio_ops.domain.alerting import Confidence, Trigger
from illumio_ops.domain.filter import FilterSpec
from illumio_ops.domain.segment import FlowSegment
from illumio_ops.domain.values import AlertRuleType, SegmentView, Severity
from illumio_ops.services.alerts import views
from illumio_ops.store import alerts as store

from .conftest import LOCAL, csrf, login, post

NOW = datetime.now(UTC).replace(microsecond=0)


def seed(ctx, *, pce_url=None, rule_type=AlertRuleType.SYSTEM, subject="disk_low", evidence=None, severity=Severity.HIGH,
         at=None):
    url = ctx.settings.current().pce.url if pce_url is None else pce_url
    t = Trigger(rule_id="a" * 32, rule_type=rule_type, subject_key=subject, severity=severity, first_seen=NOW,
                last_seen=NOW, late=False, message_key="alert_system_disk_low",
                params={"free": "1 GB", "warn": "10 GB"}, facts={"free_bytes": 1}, evidence=evidence,
                confidence=Confidence())
    with ctx.db() as conn:
        return store.insert_alert(conn, pce_url=url, org_id=ctx.settings.current().pce.org_id, rule_name="",
                                  pack_key="rule_system_disk_low", trigger=t, at=at or NOW, channels=["line"], hold=None)


def get(client, url):
    return client.get(url, environ_overrides=LOCAL)


def test_list_filters_and_pages(client, ctx):
    login(client)
    for i in range(3):
        seed(ctx, severity=Severity.HIGH if i else Severity.LOW, at=NOW - timedelta(minutes=i))
    seed(ctx, at=NOW - timedelta(days=40))  # outside the default 7 days
    data = get(client, "/api/alerts").get_json()["data"]
    assert data["total"] == 3 and len(data["items"]) == 3
    first = data["items"][0]
    assert first["rule_name"] == "Disk space low" and first["summary"].startswith("Disk space is low")
    assert first["deliveries"] == [{"about": "alert", "channel": "line", "status": "pending", "attempts": 0, "last_error": None,
                                    "sent_at": None}]
    high = get(client, "/api/alerts?severity=high&days=7").get_json()["data"]
    assert high["total"] == 2
    month = get(client, "/api/alerts?days=90").get_json()["data"]
    assert month["total"] == 4


def test_get_other_pce_alert_404(client, ctx):
    login(client)
    other = seed(ctx, pce_url="https://other.example:8443")
    assert get(client, f"/api/alerts/{other}").status_code == 404
    mine = seed(ctx)
    d = get(client, f"/api/alerts/{mine}").get_json()["data"]
    assert d["id"] == mine and d["facts"] == {"free_bytes": 1} and d["notes"] == [] and d["evidence_kind"] is None


def test_evidence_limit_hit_reported(client, ctx, monkeypatch):
    from illumio_ops.domain.flows import normalize_flow
    from illumio_ops.domain.values import DataOrigin
    from illumio_ops.store.flowdb.flows import upsert_flows
    from tests.services.collect.conftest import raw_flow
    login(client)
    with ctx.flows().connect() as conn:
        upsert_flows(conn, [normalize_flow(raw_flow(i, NOW - timedelta(minutes=5), NOW - timedelta(minutes=1)))
                            for i in range(3)], origin=DataOrigin.INGEST, now=NOW)
    seg = FlowSegment(filter=FilterSpec(start=NOW - timedelta(hours=1), end=NOW), view=SegmentView.DETAIL, limit=200)
    a = seed(ctx, rule_type=AlertRuleType.TRAFFIC, evidence=seg)
    monkeypatch.setattr(views, "EVIDENCE_LIMIT", 2)
    e = get(client, f"/api/alerts/{a}/evidence").get_json()["data"]
    assert e["kind"] == "flow" and len(e["rows"]) == 2 and e["limit_hit"] is True and "coverage" in e


def test_note_add_requires_body(client, ctx):
    login(client)
    a = seed(ctx)
    assert post(client, f"/api/alerts/{a}/notes", {"body": ""}).status_code == 400
    r = post(client, f"/api/alerts/{a}/notes", {"body": "NetBird on dev, known"})
    notes = r.get_json()["data"]["notes"]
    assert notes[0]["body"] == "NetBird on dev, known" and notes[0]["created_by"] == "illumio"


def test_explain_only_for_traffic_alerts(client, ctx, monkeypatch):
    from illumio_ops.services.analysis.explain import PolicyExplanation
    login(client)
    system = seed(ctx)
    body = {"src_href": None, "src_ip": "10.0.0.1", "dst_href": "/orgs/1/workloads/w", "dst_ip": "10.0.0.2", "port": 22,
            "proto": 6}
    assert post(client, f"/api/alerts/{system}/explain", body).status_code == 400
    seg = FlowSegment(filter=FilterSpec(start=NOW - timedelta(hours=1), end=NOW), view=SegmentView.DETAIL, limit=200)
    flow = seed(ctx, rule_type=AlertRuleType.TRAFFIC, evidence=seg)
    seen = []
    monkeypatch.setattr(views, "explain_flow", lambda ctx, src, dst, port, proto: seen.append((src, dst, port)) or
                        PolicyExplanation(basis="active", source="none", allow=[], deny=[], override_deny=[],
                                          pce_status=None, pce_error=None, unresolved=["10.0.0.1"], partial=False))
    r = post(client, f"/api/alerts/{flow}/explain", body)
    assert r.status_code == 200 and r.get_json()["data"]["unresolved"] == ["10.0.0.1"] and seen[0][2] == 22


def test_console_link_by_deployment(client, ctx):
    login(client)
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["pce"].update(
        {"url": "https://pce.example:8443", "org_id": "1", "deployment_type": "on_prem"}))
    a = seed(ctx, subject="/orgs/1/workloads/0f6a3b2c-1111-2222-3333-444455556666")
    d = get(client, f"/api/alerts/{a}").get_json()["data"]
    assert d["console_link"] == "https://pce.example:8443"  # no undocumented deep link (P4 acceptance ruling)
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["pce"].update({"deployment_type": "saas"}))
    b = seed(ctx, subject="disk_low")
    assert get(client, f"/api/alerts/{b}").get_json()["data"]["console_link"] == "https://console.illum.io"


def test_alert_routes_need_csrf_and_login(client, ctx):
    a = seed(ctx)
    assert get(client, "/api/alerts").status_code == 401
    login(client)
    r = client.post(f"/api/alerts/{a}/notes", json={"body": "x"}, environ_overrides=LOCAL)
    assert r.status_code == 400 and r.get_json()["error"]["code"] == "csrf_error"
    assert csrf(client)


def _lateral(ctx):
    t = Trigger(rule_id="b" * 32, rule_type=AlertRuleType.LATERAL, subject_key="volume|/orgs/1/workloads/w1",
                severity=Severity.MEDIUM, first_seen=NOW, last_seen=NOW, late=False,
                message_key="focus_title_volume_surge",
                params={"detector": "volume_surge", "account": "/orgs/1/workloads/w1", "host": "w1",
                        "connections": 5000, "previous_max": 10},
                facts={"detection_id": 1}, evidence=None, confidence=Confidence())
    with ctx.db() as conn:
        return store.insert_alert(conn, pce_url=ctx.settings.current().pce.url,
                                  org_id=ctx.settings.current().pce.org_id, rule_name="", pack_key="rule_anomaly_volume",
                                  trigger=t, at=NOW, channels=[], hold=None)


def test_mark_known_rejects_non_lateral_alert(client, ctx):
    login(client)
    other = seed(ctx)
    r = post(client, f"/api/alerts/{other}/known", {"scope": "detection", "reason": "fine"})
    assert r.status_code == 400 and r.get_json()["error"]["code"] == "not_a_lateral_alert"
    assert post(client, "/api/alerts/999999/known", {"scope": "detection", "reason": "x"}).status_code == 404


def test_known_list_and_delete(client, ctx):
    login(client)
    a = _lateral(ctx)
    r = post(client, f"/api/alerts/{a}/known", {"scope": "subject", "reason": "backup host"})
    assert r.status_code == 200
    [mark] = get(client, "/api/system/lateral/known").get_json()["data"]["items"]
    assert (mark["detector"], mark["subject_key"], mark["fingerprint"], mark["reason"], mark["created_by"]) == (
        "volume_surge", "/orgs/1/workloads/w1", None, "backup host", "illumio")
    r = post(client, f"/api/alerts/{a}/known", {"scope": "detection", "reason": "this one"})
    assert get(client, "/api/system/lateral/known").get_json()["data"]["items"][1]["fingerprint"] == \
        "volume|/orgs/1/workloads/w1"
    gone = client.delete(f"/api/system/lateral/known/{mark['id']}", environ_overrides=LOCAL,
                         headers={"X-CSRFToken": csrf(client)})
    assert gone.status_code == 200 and len(gone.get_json()["data"]["items"]) == 1
    missing = client.delete("/api/system/lateral/known/999999", environ_overrides=LOCAL,
                            headers={"X-CSRFToken": csrf(client)})
    assert missing.status_code == 404


def test_known_reason_required(client, ctx):
    login(client)
    a = _lateral(ctx)
    assert post(client, f"/api/alerts/{a}/known", {"scope": "detection", "reason": ""}).status_code == 400
    assert post(client, f"/api/alerts/{a}/known", {"scope": "everything", "reason": "x"}).status_code == 400


def test_category_and_unprocessed_from_the_query_string(client, ctx):
    login(client)
    seed(ctx)
    lateral = seed(ctx, rule_type=AlertRuleType.LATERAL)
    data = get(client, "/api/alerts?category=lateral&unprocessed=true").get_json()["data"]
    assert [i["id"] for i in data["items"]] == [lateral] and data["items"][0]["category"] == "lateral"
    assert data["counts"] == {"critical": 0, "high": 2, "medium": 0, "low": 0, "grouped": 0,
                              "withdrawn": 0}
    assert get(client, "/api/alerts?category=nope").status_code == 400
    for path in ("/api/alerts", "/api/alerts/by-host"):  # a time without its zone is refused, not compared
        assert get(client, f"{path}?new_after=2026-12-21T00:00:00").status_code == 400


def test_detail_says_what_to_do_next(client, ctx):
    """Parity audit 2026-11-06 A3: the detail page carries the alert's next steps (here the low-disk check)."""
    login(client)
    a = seed(ctx)
    d = get(client, f"/api/alerts/{a}").get_json()["data"]
    assert len(d["next_steps"]) == 1 and "retention" in d["next_steps"][0]


def test_marking_known_handles_the_marked_alert_too(client, ctx):
    """6.5.0 B5 (UI spec §5.1: unhandled = not marked known): the alert the operator marked leaves the unhandled
    count at once — it stayed there, and only later alerts about the detection were grouped."""
    login(client)
    a, b = _lateral(ctx), _lateral(ctx)
    url, org = ctx.settings.current().pce.url, ctx.settings.current().pce.org_id

    def state():
        with ctx.db() as conn:
            return {r["id"]: r["grouped_annotation"] for r in conn.execute("SELECT id, grouped_annotation FROM alerts")}
    assert state() == {a: None, b: None}
    r = post(client, f"/api/alerts/{a}/known", {"scope": "detection", "reason": "backup host"})
    assert r.status_code == 200
    [mark] = r.get_json()["data"]["items"]
    assert state() == {a: mark["id"], b: None}  # the marked one only: the other alert was not what the operator judged
    detail = get(client, f"/api/alerts/{a}").get_json()["data"]
    assert detail["grouped"] is True
    with ctx.db() as conn:
        _, total = store.list_alerts(conn, pce_url=url, org_id=org, since=NOW - timedelta(days=1), ungrouped_only=True,
                                     limit=10, offset=0)
    assert total == 1


# ── the hosts an alert is about (purpose-led UI spec §8) ──

def test_an_alert_lists_its_hosts_by_name_and_can_be_found_by_one(client, ctx):
    from dataclasses import replace

    from illumio_ops.domain.alert_devices import Device
    w = "/orgs/1/workloads/aaa"
    t = Trigger(rule_id="b" * 32, rule_type=AlertRuleType.LATERAL, subject_key=f"xenv|{w}|ip:10.0.0.9|22|6",
                severity=Severity.HIGH, first_seen=NOW, last_seen=NOW, late=False, message_key="alert_system_disk_low",
                params={"free": "1 GB", "warn": "10 GB"}, facts={}, evidence=None, confidence=Confidence())
    t = replace(t, devices=(Device(w, "source"), Device("ip:10.0.0.9", "destination")), devices_more=3)
    pce = ctx.settings.current().pce
    with ctx.db() as conn:
        about = store.insert_alert(conn, pce_url=pce.url, org_id=pce.org_id, rule_name="", pack_key="rule_lateral_cross_env",
                                   trigger=t, at=NOW, channels=["line"], hold=None)
    other = seed(ctx)  # stored with no host: an alert from before, or one about no host
    login(client)
    items = {i["id"]: i for i in get(client, "/api/alerts?days=3650").get_json()["data"]["items"]}
    assert [(d["key"], d["role"], d["managed"]) for d in items[about]["devices"]] == [
        (w, "source", True), ("ip:10.0.0.9", "destination", False)]
    assert items[about]["devices"][1]["name"] == "10.0.0.9" and items[about]["devices_more"] == 3
    assert items[about]["pack_key"] == "rule_lateral_cross_env"
    assert items[other]["devices"] == [] and items[other]["devices_more"] == 0
    only = get(client, "/api/alerts?days=3650&device=ip:10.0.0.9").get_json()["data"]
    assert [i["id"] for i in only["items"]] == [about] and only["total"] == 1
    assert get(client, f"/api/alerts/{about}").get_json()["data"]["devices"][0]["key"] == w


# ── new since the alerts page was last opened (purpose-led UI spec §6.1) ──

def test_the_list_marks_what_is_new_against_the_time_it_is_given(client, ctx):
    old = seed(ctx, at=NOW - timedelta(hours=5))
    new = seed(ctx, at=NOW - timedelta(hours=1))
    login(client)
    after = (NOW - timedelta(hours=2)).isoformat().replace("+00:00", "Z")
    data = get(client, f"/api/alerts?days=3650&new_after={after}").get_json()["data"]
    assert {i["id"]: i["is_new"] for i in data["items"]} == {old: False, new: True} and data["new"] == 1
    only = get(client, f"/api/alerts?days=3650&new_after={after}&only_new=true").get_json()["data"]
    assert [i["id"] for i in only["items"]] == [new] and only["total"] == 1
    plain = get(client, "/api/alerts?days=3650").get_json()["data"]
    assert not any(i["is_new"] for i in plain["items"]) and plain["new"] == 0


def test_opening_the_alerts_page_answers_when_it_was_last_opened(client, ctx):
    login(client)
    token = csrf(client)
    first = post(client, "/api/alerts/seen", {}, token).get_json()["data"]["previous"]
    second = post(client, "/api/alerts/seen", {}, token).get_json()["data"]["previous"]
    assert first < second  # the second call is told the time of the first
    assert client.post("/api/alerts/seen", json={}, environ_overrides=LOCAL).status_code in (400, 403)  # needs the token


def test_the_list_says_where_on_the_host_page_each_alert_leads(client, ctx):
    """Purpose-led UI spec §6.3 — decided where the alert is read, so the list and the alert's own page agree, for a
    rule of the operator's own as for a built-in one."""
    from dataclasses import replace

    from illumio_ops.domain.alert_devices import Device
    pce = ctx.settings.current().pce
    w = "/orgs/1/workloads/aaa"

    def add(rule_type, pack_key, params):
        t = Trigger(rule_id="f" * 32, rule_type=rule_type, subject_key=w, severity=Severity.HIGH, first_seen=NOW,
                    last_seen=NOW, late=False, message_key="alert_system_disk_low",
                    params={"free": "1 GB", "warn": "10 GB", **params}, facts={}, evidence=None, confidence=Confidence())
        with ctx.db() as conn:
            return store.insert_alert(conn, pce_url=pce.url, org_id=pce.org_id, rule_name="mine", pack_key=pack_key,
                                      trigger=replace(t, devices=(Device(w, "subject"),)), at=NOW, channels=["line"], hold=None)
    want = {
        add(AlertRuleType.EVENT, "rule_agent_offline", {}): "status",
        add(AlertRuleType.EVENT, None, {"event_types": ["system_task.agent_missed_heartbeats_check"]}): "status",
        add(AlertRuleType.EVENT, None, {"event_types": ["agent.tampering"]}): "tamper",
        add(AlertRuleType.EVENT, None, {"event_types": ["user.sign_in"]}): None,
        add(AlertRuleType.LATERAL, "rule_lateral_cross_env", {}): "connections",
        add(AlertRuleType.TRAFFIC, None, {}): "connections",
        add(AlertRuleType.SYSTEM, "rule_system_disk_low", {}): None,
    }
    login(client)
    got = {i["id"]: i["host_section"] for i in get(client, "/api/alerts?days=3650").get_json()["data"]["items"]}
    assert got == want
    one = next(iter(want))
    assert get(client, f"/api/alerts/{one}").get_json()["data"]["host_section"] == want[one]


def test_one_hosts_alerts_say_since_when_hosts_are_recorded_and_how_the_host_is_shown(client, ctx):
    from dataclasses import replace
    from datetime import UTC

    from illumio_ops.domain.alert_devices import Device
    pce = ctx.settings.current().pce
    t = Trigger(rule_id="g" * 32, rule_type=AlertRuleType.EVENT, subject_key="ip:10.0.0.9", severity=Severity.HIGH,
                first_seen=NOW, last_seen=NOW, late=False, message_key="alert_system_disk_low",
                params={"free": "1 GB", "warn": "10 GB"}, facts={}, evidence=None, confidence=Confidence())
    with ctx.db() as conn:
        store.insert_alert(conn, pce_url=pce.url, org_id=pce.org_id, rule_name="", pack_key=None,
                           trigger=replace(t, devices=(Device("ip:10.0.0.9", "subject"),)), at=NOW, channels=["line"], hold=None)
    login(client)
    # NOW is before this database was made: an alert older than the moment hosts began to be recorded
    data = get(client, "/api/alerts?days=3650&device=ip:10.0.0.9").get_json()["data"]
    assert data["device_name"] == "10.0.0.9" and data["hosts_recorded_since"] is not None
    assert get(client, "/api/alerts?days=3650").get_json()["data"]["hosts_recorded_since"] is None  # not asked about a host
    with ctx.db() as conn:
        conn.execute("DELETE FROM alerts")
        conn.commit()
        store.insert_alert(conn, pce_url=pce.url, org_id=pce.org_id, rule_name="", pack_key=None,
                           trigger=replace(t, devices=(Device("ip:10.0.0.9", "subject"),)), at=datetime.now(UTC),
                           channels=["line"], hold=None)
    assert get(client, "/api/alerts?days=7&device=ip:10.0.0.9").get_json()["data"]["hosts_recorded_since"] is None  # nothing is older


def test_the_count_beside_only_new_follows_the_filters(client, ctx):
    seed(ctx, at=NOW - timedelta(hours=1))
    seed(ctx, at=NOW - timedelta(hours=1), rule_type=AlertRuleType.EVENT)
    login(client)
    after = (NOW - timedelta(hours=2)).isoformat().replace("+00:00", "Z")
    data = get(client, f"/api/alerts?days=3650&new_after={after}&type=event").get_json()["data"]
    assert (data["new"], data["new_matching"]) == (2, 1)
