import pytest
import responses

from illumio_ops.domain.values import ProbeName
from illumio_ops.pce.client import PceNotConfigured
from illumio_ops.services import pce_health
from tests.web.conftest import make_ctx

BASE = "https://pce.example.com:8443"


def _configure(ctx, **pce):
    values = {"url": BASE, "org_id": "1", "api_key": "k", "api_secret": "s"} | pce
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["pce"].update(values))


def test_probe_unconfigured_raises_and_writes_nothing(tmp_path):
    ctx = make_ctx(tmp_path)
    with pytest.raises(PceNotConfigured):
        pce_health.run_probe(ctx)
    assert pce_health.latest(ctx) is None


@responses.activate
def test_probe_writes_latest(tmp_path):
    ctx = make_ctx(tmp_path)
    _configure(ctx, deployment_type="saas")
    responses.add(responses.GET, f"{BASE}/api/v2/noop", status=204)
    results = pce_health.run_probe(ctx)
    assert [(r.name, r.ok) for r in results] == [(ProbeName.NOOP, True)]
    checked_at, stored = pce_health.latest(ctx)
    assert stored == results and checked_at.tzinfo is not None


@responses.activate
def test_second_probe_replaces_the_first(tmp_path):
    ctx = make_ctx(tmp_path)
    _configure(ctx, deployment_type="saas")
    responses.add(responses.GET, f"{BASE}/api/v2/noop", status=204)
    responses.add(responses.GET, f"{BASE}/api/v2/noop", status=401)
    pce_health.run_probe(ctx)
    pce_health.run_probe(ctx)
    _, stored = pce_health.latest(ctx)
    assert [(r.ok, r.category) for r in stored] == [(False, "auth_failed")]
    with ctx.db() as conn:
        assert conn.execute("SELECT count(*) FROM pce_probe").fetchone()[0] == 1


@responses.activate
def test_probe_of_previous_pce_is_not_written_after_switch(tmp_path):
    ctx = make_ctx(tmp_path)
    _configure(ctx, deployment_type="saas")

    def switch_while_answering(request):
        _configure(ctx, url="https://other.example.com:8443", org_id="2")
        return (204, {}, "")

    responses.add_callback(responses.GET, f"{BASE}/api/v2/noop", callback=switch_while_answering)
    pce_health.run_probe(ctx)
    assert pce_health.latest(ctx) is None


@responses.activate
def test_latest_ignores_result_of_other_pce(tmp_path):
    ctx = make_ctx(tmp_path)
    _configure(ctx, deployment_type="saas")
    responses.add(responses.GET, f"{BASE}/api/v2/noop", status=204)
    pce_health.run_probe(ctx)
    assert pce_health.latest(ctx) is not None
    _configure(ctx, org_id="2")  # same host, another organization
    assert pce_health.latest(ctx) is None


@responses.activate
def test_failing_probes_are_counted_until_one_passes(tmp_path):
    ctx = make_ctx(tmp_path)
    _configure(ctx, deployment_type="saas")
    for status in (401, 401, 204, 401, 401):
        responses.add(responses.GET, f"{BASE}/api/v2/noop", status=status)
    seen = []
    for _ in range(4):
        pce_health.run_probe(ctx)
        seen.append(pce_health.failing_streak(ctx))
    assert seen == [1, 2, 0, 1]
    _configure(ctx, org_id="2")  # another PCE: its count starts again
    assert pce_health.failing_streak(ctx) == 0
    pce_health.run_probe(ctx)
    assert pce_health.failing_streak(ctx) == 1


@responses.activate
def test_stored_result_keeps_the_pces_notes(tmp_path):
    ctx = make_ctx(tmp_path)
    _configure(ctx, deployment_type="on_prem")
    responses.add(responses.GET, f"{BASE}/api/v2/noop", status=204)
    responses.add(responses.GET, f"{BASE}/api/v2/health",
                  json=[{"status": "critical", "notifications": [{"message": "database_monitor is down"}]}])
    results = pce_health.run_probe(ctx)
    assert results[-1].notes == ("database_monitor is down",)
    assert pce_health.latest(ctx)[1] == results


@responses.activate
def test_a_pce_at_warning_below_the_resource_limit_starts_no_failing_streak_and_no_alert(tmp_path):
    # lab 2026-12-04: memory at 82% kept /health at `warning` for hours and raised an hourly HIGH alert.
    from datetime import UTC, datetime

    from illumio_ops.services.alerts.evaluate import evaluate_system
    ctx = make_ctx(tmp_path)
    _configure(ctx, deployment_type="on_prem")
    body = [{"status": "warning", "notifications": [],
             "nodes": [{"hostname": "pce", "cpu": {"status": "normal", "percent": 20},
                       "memory": {"status": "warning", "percent": 82}}]}]
    for _ in range(3):
        responses.add(responses.GET, f"{BASE}/api/v2/noop", status=204)
        responses.add(responses.GET, f"{BASE}/api/v2/health", json=body)
        responses.add(responses.GET, f"{BASE}/api/v2/node_available", status=200)
        pce_health.run_probe(ctx)
    assert pce_health.failing_streak(ctx) == 0
    _, stored = pce_health.latest(ctx)
    assert [(r.ok, r.category) for r in stored][1] == (True, "resource_warning")
    assert stored[1].notes == ("pce memory warning 82%",)
    assert evaluate_system(ctx, now=datetime.now(UTC)).fired == 0


@responses.activate
def test_a_pce_at_warning_at_the_resource_limit_is_alerted_after_two_checks(tmp_path):
    from datetime import UTC, datetime

    from illumio_ops.services.alerts.evaluate import evaluate_system
    ctx = make_ctx(tmp_path)
    _configure(ctx, deployment_type="on_prem")
    body = [{"status": "warning", "notifications": [], "nodes": [
        {"hostname": "pce", "cpu": {"status": "normal", "percent": 20}, "memory": {"status": "warning", "percent": 91}}]}]
    for _ in range(2):
        responses.add(responses.GET, f"{BASE}/api/v2/noop", status=204)
        responses.add(responses.GET, f"{BASE}/api/v2/health", json=body)
        pce_health.run_probe(ctx)
    assert pce_health.failing_streak(ctx) == 2
    assert evaluate_system(ctx, now=datetime.now(UTC)).fired == 1
