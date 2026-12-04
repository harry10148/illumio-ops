import json
from pathlib import Path

import pytest
import responses

from illumio_ops.domain.values import DeploymentType, ProbeName
from illumio_ops.pce.client import PceClient
from illumio_ops.pce.health import (
    NOTE_CHARS,
    health_status_from_body,
    pce_probe_category,
    probe_pce,
)

from .conftest import BASE, pce_settings

NOOP, HEALTH, NODE = (f"{BASE}/api/v2/{p}" for p in ("noop", "health", "node_available"))


@pytest.mark.parametrize(("status", "expected"), [
    (200, "ok"), (204, "ok"), (401, "auth_failed"), (403, "authorization_failed"),
    (429, "rate_limited"), (500, "server_error"), (0, "transport_error"), (404, "http_error"),
])
def test_pce_probe_category(status, expected):
    assert pce_probe_category(status) == expected


def test_health_status_from_body_list_picks_worst():
    assert health_status_from_body('[{"status":"normal"},{"status":"degraded"},{"status":"warning"}]') == "degraded"
    assert health_status_from_body('{"status":" Normal "}') == "normal"
    assert health_status_from_body("not json") == ""
    assert health_status_from_body("[]") == ""


def _client():
    return PceClient(pce_settings())


@responses.activate
def test_noop_401_stops_with_auth_failed():
    responses.add(responses.GET, NOOP, status=401)
    res = probe_pce(_client(), DeploymentType.ON_PREM)
    assert [(r.name, r.ok, r.status, r.category) for r in res] == [(ProbeName.NOOP, False, 401, "auth_failed")]


@responses.activate
def test_saas_probes_only_noop():
    responses.add(responses.GET, NOOP, status=204)
    res = probe_pce(_client(), DeploymentType.SAAS)
    assert [(r.name, r.ok) for r in res] == [(ProbeName.NOOP, True)]
    assert len(responses.calls) == 1


@responses.activate
def test_on_prem_all_healthy_including_node_available_202():
    responses.add(responses.GET, NOOP, status=204)
    responses.add(responses.GET, HEALTH, json=[{"status": "normal"}])
    responses.add(responses.GET, NODE, status=202)
    res = probe_pce(_client(), DeploymentType.ON_PREM)
    assert [(r.name, r.ok, r.category) for r in res] == [
        (ProbeName.NOOP, True, "ok"), (ProbeName.HEALTH, True, "ok"), (ProbeName.NODE_AVAILABLE, True, "ok")]


@responses.activate
def test_health_200_degraded_is_not_ok_and_stops():
    responses.add(responses.GET, NOOP, status=204)
    responses.add(responses.GET, HEALTH, json={"status": "degraded"})
    res = probe_pce(_client(), DeploymentType.ON_PREM)
    assert [(r.name, r.ok, r.category) for r in res][-1] == (ProbeName.HEALTH, False, "degraded")
    assert len(res) == 2


@responses.activate
def test_health_unparseable_body_is_unknown_not_healthy():
    responses.add(responses.GET, NOOP, status=204)
    responses.add(responses.GET, HEALTH, body=b"<html>")
    res = probe_pce(_client(), DeploymentType.ON_PREM)
    assert (res[-1].name, res[-1].ok, res[-1].category) == (ProbeName.HEALTH, False, "health_unknown")


@responses.activate
def test_health_204_is_endpoint_invalid():
    responses.add(responses.GET, NOOP, status=204)
    responses.add(responses.GET, HEALTH, status=204)
    res = probe_pce(_client(), DeploymentType.ON_PREM)
    assert (res[-1].ok, res[-1].category) == (False, "http_error")


@responses.activate
def test_node_available_404_fails():
    responses.add(responses.GET, NOOP, status=204)
    responses.add(responses.GET, HEALTH, json={"status": "normal"})
    responses.add(responses.GET, NODE, status=404)
    res = probe_pce(_client(), DeploymentType.ON_PREM)
    assert (res[-1].name, res[-1].ok, res[-1].status, res[-1].category) == (ProbeName.NODE_AVAILABLE, False, 404, "http_error")


def test_transport_error_becomes_probe_result():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    c = PceClient(pce_settings(url=f"http://127.0.0.1:{port}"))
    res = probe_pce(c, DeploymentType.ON_PREM)
    assert [(r.name, r.ok, r.status, r.category) for r in res] == [(ProbeName.NOOP, False, None, "refused")]
    assert res[0].detail_key


DB_MONITOR = "The following required service(s) are not running in the cluster: database_monitor"


@responses.activate
def test_bad_health_keeps_what_the_pce_says_about_it():
    # lab 2026-11-08: /health said critical for under two minutes and the alert could not say why
    responses.add(responses.GET, NOOP, status=204)
    responses.add(responses.GET, HEALTH, json=[
        {"status": "critical", "notifications": [{"status": "warning", "token": "metrics", "message": DB_MONITOR}]},
        {"status": "normal", "notifications": [{"status": "warning", "message": "x" * 1000}] * 9}])
    res = probe_pce(_client(), DeploymentType.ON_PREM)
    assert res[-1].category == "critical"
    assert res[-1].notes[0] == DB_MONITOR
    assert len(res[-1].notes) == 2 and len(res[-1].notes[1]) == NOTE_CHARS  # repeats once, cut to a bound


@responses.activate
def test_healthy_or_other_failures_carry_no_notes():
    responses.add(responses.GET, NOOP, status=204)
    responses.add(responses.GET, HEALTH, json=[{"status": "normal", "notifications": [{"message": "fyi"}]}])
    responses.add(responses.GET, NODE, status=200)
    assert all(r.notes == () for r in probe_pce(_client(), DeploymentType.ON_PREM))


# lab 2026-12-04: the PCE said `warning` for hours, with no notification; only a node's memory (82%) was not normal.
LAB_WARNING = [{"status": "warning", "notifications": [], "nodes": [{
    "hostname": "pce", "ip_address": "172.16.15.130",
    "cpu": {"status": "normal", "percent": 28}, "memory": {"status": "warning", "percent": 82},
    "disk": [{"location": "disk", "value": {"status": "normal", "percent": 21}}],
    "services": {"status": "normal", "running": ["agent_service"]},
    "metrics": [{"metric": "Disk Latency", "entries": [{"values": [
        {"status": "normal", "name": "policy_disk_latency_milliseconds", "value": 0, "unit": "millisecond"}]}]}]}]}]


@responses.activate
def test_health_warning_below_the_resource_limit_passes_and_says_why():
    responses.add(responses.GET, NOOP, status=204)
    responses.add(responses.GET, HEALTH, json=LAB_WARNING)
    responses.add(responses.GET, NODE, status=200)
    res = probe_pce(_client(), DeploymentType.ON_PREM)
    assert [(r.name, r.ok, r.category) for r in res] == [
        (ProbeName.NOOP, True, "ok"), (ProbeName.HEALTH, True, "resource_warning"),
        (ProbeName.NODE_AVAILABLE, True, "ok")]
    assert res[1].detail_key == "probe_health_resource_warning"
    assert res[1].notes == ("pce memory warning 82%",)


@responses.activate
def test_critical_health_lists_every_non_normal_reading_after_the_notifications():
    body = [{"status": "critical", "notifications": [{"message": DB_MONITOR}], "nodes": [{
        "hostname": "core0", "cpu": {"status": "critical", "percent": 99},
        "disk": [{"location": "/var", "value": {"status": "warning", "percent": 91}}],
        "services": {"status": "critical", "running": ["a"], "not_running": ["database_monitor", "web_server"]},
        "metrics": [{"metric": "Disk Latency", "entries": [{"values": [
            {"status": "critical", "name": "traffic_disk_latency_milliseconds", "value": 900, "unit": "millisecond"}]}]}]}]}]
    responses.add(responses.GET, NOOP, status=204)
    responses.add(responses.GET, HEALTH, json=body)
    res = probe_pce(_client(), DeploymentType.ON_PREM)
    assert (res[-1].ok, res[-1].category) == (False, "critical")
    assert res[-1].notes == (
        DB_MONITOR, "core0 cpu critical 99%", "core0 disk /var warning 91%",
        "core0 services not_running: database_monitor, web_server",
        "core0 Disk Latency: traffic_disk_latency_milliseconds critical (900 millisecond)")


def test_application_group_metrics_are_named_by_the_nodes_hostname():
    # The live /health keeps application metrics under groups → components → contents → cluster, by node IP.
    from illumio_ops.pce.health import MAX_NOTES, health_notes_from_body
    body = [{"status": "warning", "nodes": [{"hostname": "pce", "ip_address": "172.16.15.130"}], "groups": [
        {"group": None, "status": "warning"},
        {"group": "Application", "components": [{"section": "Collector Summary", "contents": [{"cluster": [
            {"node": "172.16.15.130", "metrics": [{"metric": "Flow Rate", "entries": [{"values": [
                {"status": "warning", "name": "collector_summaries_per_second", "value": 900, "unit": "flows"},
                {"status": "normal", "name": "other", "value": 1}]}]}]},
            {"node": "10.0.0.9", "metrics": [{"metric": "Failure Rate", "entries": [{"values": [
                {"status": "critical", "name": "collector_post_failure_count_per_hour", "value": 40}]}]}]}]}]}]}]}]
    assert health_notes_from_body(json.dumps(body)) == (
        "pce Flow Rate: collector_summaries_per_second warning (900 flows)",
        "10.0.0.9 Failure Rate: collector_post_failure_count_per_hour critical (40)")
    many = [{"status": "critical", "notifications": [{"message": f"m{i}"} for i in range(9)], "nodes": [], "groups": []}]
    assert len(health_notes_from_body(json.dumps(many))) == MAX_NOTES


def _warning(**node):
    base = {"hostname": "pce", "cpu": {"status": "normal", "percent": 28}, "memory": {"status": "normal", "percent": 50},
            "disk": [{"location": "disk", "value": {"status": "normal", "percent": 21}}],
            "services": {"status": "normal", "running": ["a"]}}
    return [{"status": "warning", "notifications": [], "nodes": [base | node], "groups": [{"group": None, "status": "warning"}]}]


@pytest.mark.parametrize(("body", "minor"), [
    (_warning(memory={"status": "warning", "percent": 89}), True),
    (_warning(cpu={"status": "warning", "percent": 85}, memory={"status": "warning", "percent": 82}), True),
    (_warning(disk=[{"location": "disk", "value": {"status": "warning", "percent": 89.9}}]), True),
    (_warning(memory={"status": "warning", "percent": 90}), False),  # at the limit: alerted
    (_warning(memory={"status": "warning", "percent": 82}, cpu={"status": "warning", "percent": 97}), False),
    (_warning(memory={"status": "warning"}), False),  # no percent: cannot be weighed
    (_warning(), False),  # nothing found: the cause is unknown
    (_warning(memory={"status": "warning", "percent": 82}, services={"status": "warning", "partial": ["x"]}), False),
    (_warning(memory={"status": "warning", "percent": 82},
              metrics=[{"metric": "Flow Rate", "entries": [{"values": [{"status": "warning", "name": "f"}]}]}]), False),
    ([_warning(memory={"status": "warning", "percent": 82})[0] | {"notifications": [{"message": "x"}]}], False),
    ([_warning(memory={"status": "warning", "percent": 82})[0] | {"network": {"replication": [
        {"type": "intracluster", "status": "warning", "details": {"lag": 45}}]}}], False),
])
def test_only_a_resource_reading_below_the_limit_makes_a_warning_minor(body, minor):
    from illumio_ops.pce.health import is_resource_warning
    assert is_resource_warning(json.dumps(body)) is minor


def test_a_node_without_its_readings_is_not_minor():
    # an unreachable node of a multi-node cluster carries no readings: the warning may be about it
    from illumio_ops.pce.health import is_resource_warning
    body = _warning(memory={"status": "warning", "percent": 82})
    body[0]["nodes"].append({"hostname": "core1"})
    assert not is_resource_warning(json.dumps(body))


@responses.activate
def test_health_warning_at_the_resource_limit_fails_with_the_reading():
    responses.add(responses.GET, NOOP, status=204)
    responses.add(responses.GET, HEALTH, json=_warning(memory={"status": "warning", "percent": 93}))
    res = probe_pce(_client(), DeploymentType.ON_PREM)
    assert (res[-1].name, res[-1].ok, res[-1].category, res[-1].detail_key) == (
        ProbeName.HEALTH, False, "warning", "probe_health_bad")
    assert res[-1].notes == ("pce memory warning 93%",)
    assert len(res) == 2


def test_the_words_name_the_limit_the_code_applies():
    from illumio_ops.pce.health import RESOURCE_ALERT_PERCENT
    for lang in ("en", "zh_TW"):
        words = json.loads((Path(__file__).resolve().parents[2] / "illumio_ops" / "i18n" / f"{lang}.json").read_text())
        for key in ("probe_health_resource_warning", "scn_sys_pce_health"):
            assert f"{RESOURCE_ALERT_PERCENT}%" in words[key], (lang, key)
