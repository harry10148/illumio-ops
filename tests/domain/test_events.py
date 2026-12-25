import json
from pathlib import Path

import pytest

from illumio_ops.domain.events import EventShapeError, normalize_event
from illumio_ops.domain.values import TamperClassification

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "pce" / "events_tamper.json"


@pytest.fixture(scope="module")
def raw():
    return json.loads(FIXTURE.read_text())


def test_tamper_classification_parsed(raw):
    kinds = [normalize_event(e).tamper_classification for e in raw]
    assert kinds == [TamperClassification.CONFIRMED, TamperClassification.CONFIRMED,
                     TamperClassification.SIGNAL, TamperClassification.SIGNAL]


def test_created_by_prefers_ven(raw):
    r = normalize_event(raw[0])
    assert r.created_by_kind == "ven"
    assert r.created_by_href and r.created_by_href.startswith("/orgs/1/vens/")
    assert r.created_by_name


def test_events_timestamps_are_aware_utc(raw):
    r = normalize_event(raw[0])
    assert r.timestamp.tzinfo is not None and r.timestamp.utcoffset().total_seconds() == 0


def test_unknown_classification_kept_as_text(raw):
    e = json.loads(json.dumps(raw[0]))
    e["notifications"][0]["info"]["event_classification"] = "suspected"
    assert normalize_event(e).tamper_classification == "suspected"


def test_non_tamper_event_has_no_classification(raw):
    e = json.loads(json.dumps(raw[0]))
    e["event_type"] = "user.sign_in"
    assert normalize_event(e).tamper_classification is None


def test_missing_href_or_timestamp_raises(raw):
    for key in ("href", "timestamp", "event_type"):
        e = json.loads(json.dumps(raw[0]))
        del e[key]
        with pytest.raises(EventShapeError):
            normalize_event(e)


def test_raw_json_is_kept(raw):
    assert json.loads(normalize_event(raw[2]).raw_json)["href"] == raw[2]["href"]


def test_event_hosts_three_shapes():
    from illumio_ops.domain.events import event_hosts
    agent = {"created_by": {"agent": {"href": "/orgs/1/agents/7", "hostname": "h1"},
                            "ven": {"href": "/orgs/1/vens/v-1", "hostname": "h1"}}}
    hosts = event_hosts(agent)
    assert hosts.ven_hrefs == frozenset({"/orgs/1/vens/v-1"}) and hosts.hostnames == frozenset({"h1"})
    offline = {"created_by": {"system": {}}, "resource_changes": [
        {"resource": {"workload": {"href": "/orgs/1/workloads/w-9", "hostname": "dev"}},
         "changes": {"online": {"before": True, "after": False}}}]}
    hosts = event_hosts(offline)
    assert hosts.workload_hrefs == frozenset({"/orgs/1/workloads/w-9"}) and hosts.hostnames == frozenset({"dev"})
    assert event_hosts({"created_by": {"user": {"username": "a"}}}) == event_hosts({})


def test_offline_precursor_only_on_online_to_offline():
    from illumio_ops.domain.events import precursor_of
    from illumio_ops.domain.values import PrecursorKind

    def offline(before, after):
        return {"event_type": "system_task.agent_offline_check", "created_by": {"system": {}}, "resource_changes": [
            {"resource": {"workload": {"href": "/orgs/1/workloads/w-9", "hostname": "dev"}},
             "changes": {"online": {"before": before, "after": after}}}]}
    kind, hosts, signal = precursor_of(offline(True, False))
    assert kind is PrecursorKind.OFFLINE and hosts.workload_hrefs == frozenset({"/orgs/1/workloads/w-9"}) and not signal
    assert precursor_of(offline(False, True)) is None
    tamper = {"event_type": "agent.tampering", "created_by": {"ven": {"href": "/orgs/1/vens/v-1", "hostname": "h"}},
              "notifications": [{"info": {"event_classification": "signal"}}]}
    assert precursor_of(tamper)[0] is PrecursorKind.TAMPER and precursor_of(tamper)[2] is True
    assert precursor_of({"event_type": "user.sign_in", "created_by": {"user": {}}}) is None


def test_the_missed_heartbeats_check_names_its_ven_under_notifications():
    """Lab, 2026-11-15 (a VM's network card disconnected): created_by is the system, resource_changes is empty, and
    the host is under notifications[].info.ven — the alert the event raised named no host."""
    from illumio_ops.domain.events import event_hosts
    raw = {"href": "/orgs/1/events/a205", "event_type": "system_task.agent_missed_heartbeats_check",
           "created_by": {"system": {}}, "resource_changes": [],
           "notifications": [{"uuid": "5967", "notification_type": "agent.missed_heartbeats",
                              "info": {"severity": 4, "ven": {"href": "/orgs/1/vens/82f2", "hostname": "d-web2"},
                                       "agent": {"href": "/orgs/1/agents/1334", "name": None, "hostname": "d-web2"}}}]}
    hosts = event_hosts(raw)
    assert hosts.ven_hrefs == {"/orgs/1/vens/82f2"} and hosts.hostnames == {"d-web2"}
    assert hosts.entities == (("/orgs/1/vens/82f2", None, "d-web2"),) and hosts.workload_hrefs == frozenset()
    # two VENs in one check are two hosts; a notification without a ven adds none
    raw["notifications"].append({"info": {"ven": {"href": "/orgs/1/vens/9a", "hostname": "d-api"}}})
    raw["notifications"].append({"info": {"src_ip": "10.0.0.1"}})
    assert event_hosts(raw).hostnames == {"d-web2", "d-api"} and len(event_hosts(raw).entities) == 2


def _refused(address="203.0.113.7", key="1ce1d0c07585ed8c", path="/api/v2/orgs/1/workloads", method="GET"):
    """A refused API call as the PCE sends it (NFR, 2026-12-18): created_by the system, no action."""
    info = {"api_endpoint": path, "api_method": method, "src_ip": address}
    return {"event_type": "request.authentication_failed", "status": "failure", "created_by": {"system": {}}, "action": None,
            "notifications": [{"notification_type": "request.authentication_failed",
                               "info": info | ({"api_key_id": key} if key else {})}], "resource_changes": []}


def test_who_made_the_request_behind_an_event():
    from illumio_ops.domain.events import Caller, event_caller
    assert event_caller(_refused()) == Caller("203.0.113.7", None, "1ce1d0c07585ed8c", "GET /workloads")
    assert event_caller(_refused(key=None, path="/api/v2/users/login")).call == "GET /users/login"
    # a sign-in that failed: the name as it was typed (lab, 2026-12)
    sign_in = {"created_by": {"system": {}}, "action": {"api_endpoint": "/login/users/sign_in", "api_method": "POST", "src_ip": "192.0.2.9"},
               "notifications": [{"notification_type": "user.login_failed",
                                  "info": {"associated_user": {"supplied_username": "root@example.com"}}}]}
    assert event_caller(sign_in) == Caller("192.0.2.9", "root@example.com", None, "POST /login/users/sign_in")
    # a change through the API: the key is under action.info
    change = {"action": {"info": {"api_key_id": "15ef"}, "api_endpoint": "/api/v2/orgs/1/labels", "api_method": "POST", "src_ip": "192.0.2.3"}}
    assert event_caller(change) == Caller("192.0.2.3", None, "15ef", "POST /labels")
    # the PCE's own work has no address of its own to give, and the notification may have the caller's
    own = {"action": {"src_ip": "FILTERED"}, "notifications": [{"info": {"src_ip": "192.0.2.4"}}]}
    assert event_caller(own).address == "192.0.2.4" and event_caller({"action": {"src_ip": "FILTERED"}}) == Caller()
    zoned = {"action": {"src_ip": "fe80::1%call this\nnumber"}}
    assert event_caller(zoned).address == "fe80::1"
    for odd in ({}, {"action": "x", "notifications": "y"}, {"notifications": [None, {"info": 3}, {"info": {"src_ip": "evil.example"}}]}):
        assert event_caller(odd) == Caller()


def test_what_a_caller_typed_is_one_short_line_of_text():
    from illumio_ops.domain.events import event_caller
    typed = "a\nCall +886 now\u202e\x07 " + "x" * 200
    raw = {"notifications": [{"info": {"associated_user": {"supplied_username": typed}}}]}
    said = event_caller(raw).account
    assert said.startswith("a Call +886 now xxx") and said.isprintable() and len(said) == 80 and said.endswith("…")


def test_callers_are_named_by_address_the_busiest_first():
    from illumio_ops.domain.events import callers_of, event_caller
    calls = [_refused("203.0.113.7", path=f"/api/v2/orgs/1/{p}") for p in ("events", "workloads", "workloads")]
    calls += [_refused(f"192.0.2.{i}", key=None) for i in range(1, 5)]
    named, more = callers_of(event_caller(c) for c in calls)
    assert [c["address"] for c in named] == ["203.0.113.7", "192.0.2.1", "192.0.2.2"] and more == 2
    assert named[0] == {"address": "203.0.113.7", "count": 3, "accounts": [], "api_keys": ["1ce1d0c07585ed8c"],
                        "calls": ["GET /workloads", "GET /events"]}
    assert callers_of([event_caller({})]) == ([], 0)
