import json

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
def test_health_warning_passes_and_says_why():
    responses.add(responses.GET, NOOP, status=204)
    responses.add(responses.GET, HEALTH, json=LAB_WARNING)
    responses.add(responses.GET, NODE, status=200)
    res = probe_pce(_client(), DeploymentType.ON_PREM)
    assert [(r.name, r.ok, r.category) for r in res] == [
        (ProbeName.NOOP, True, "ok"), (ProbeName.HEALTH, True, "warning"), (ProbeName.NODE_AVAILABLE, True, "ok")]
    assert res[1].detail_key == "probe_health_warning"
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
