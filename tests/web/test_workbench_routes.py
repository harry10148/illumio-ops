"""Workbench API (P6a): segments, dimension tops, an alert's evidence; signed in, CSRF on POST."""
from datetime import UTC, datetime

from illumio_ops.domain.values import DataOrigin
from illumio_ops.store.flowdb.flows import upsert_flows
from tests.services.reports.test_findings import flow

from .conftest import LOCAL, login, post

REQ = {"mode": "flows", "start": "2026-10-21T00:00:00Z", "end": "2026-10-27T00:00:00Z", "view": "detail"}


def _seed(ctx):
    def keep(d):
        # The flows and REQ are fixed days: the store keeps them whenever the test runs (past the default 35 days
        # the period was pulled from the PCE instead, and with none set the run answered 409 — from 2026-11-25).
        d["collection"].update(mode="full")
        d["collection"]["retention"].update(flow_days=3650, rollup_days=3650)
    ctx.settings.update(ctx.settings.current().revision, keep)
    with ctx.flows().connect() as conn:
        upsert_flows(conn, [flow(src="a", dst="db"), flow(src="b", dst="db")], origin=DataOrigin.INGEST,
                     now=datetime(2026, 10, 27, tzinfo=UTC))


def test_run_and_dimension(client, ctx):
    login(client)
    _seed(ctx)
    r = post(client, "/api/workbench/run", {"request": REQ})
    assert r.status_code == 200 and len(r.get_json()["data"]["result"]["detail"]) == 2
    d = post(client, "/api/workbench/dimension", {"request": REQ, "dimension": "src_host"})
    assert d.status_code == 200 and len(d.get_json()["data"]["rows"]) == 2


def test_dimension_of_the_other_source_refused(client, ctx):
    login(client)
    r = post(client, "/api/workbench/dimension", {"request": REQ, "dimension": "event_type"})
    assert r.status_code == 400 and r.get_json()["error"]["code"] == "invalid_input"


def test_period_over_30_days_refused(client):
    login(client)
    r = post(client, "/api/workbench/run", {"request": {**REQ, "start": "2026-09-01T00:00:00Z"}})
    assert r.status_code == 400


def test_from_alert_not_found(client):
    login(client)
    assert client.get("/api/workbench/from-alert/999", environ_overrides=LOCAL).status_code == 404


def test_meta_and_login(client):
    assert client.get("/api/workbench/meta", environ_overrides=LOCAL).status_code == 401
    login(client)
    assert client.get("/api/workbench/meta", environ_overrides=LOCAL).get_json()["data"]["max_days"] == 30


def test_run_needs_csrf(client):
    login(client)
    r = client.post("/api/workbench/run", json={"request": REQ}, environ_overrides=LOCAL)
    assert r.status_code in (400, 403)


def test_pce_switch_during_read_is_409(client, ctx, monkeypatch):
    """Final review #1: an answer read across a PCE switch is refused with its own code, not a 500."""
    from illumio_ops.services import workbench
    from illumio_ops.store.flowdb.db import StaleGeneration

    def stale(*a, **k):
        raise StaleGeneration("switched")
    login(client)
    monkeypatch.setattr(workbench, "run", stale)
    monkeypatch.setattr(workbench, "dimension", stale)
    for path, body in (("/api/workbench/run", {"request": REQ}),
                       ("/api/workbench/dimension", {"request": REQ, "dimension": "src_host"})):
        r = post(client, path, body)
        assert r.status_code == 409 and r.get_json()["error"]["code"] == "pce_switched"


def test_home_focus(client, ctx):
    """P6b: the focus list as stored; before the first hourly run it says so."""
    assert client.get("/api/home/focus", environ_overrides=LOCAL).status_code == 401
    login(client)
    data = client.get("/api/home/focus", environ_overrides=LOCAL).get_json()["data"]
    assert data["computed_at"] is None and data["items"] == []


def test_switch_not_cleared_is_409(client, ctx):
    """Final review #1: before a PCE switch is cleared the store holds the previous PCE's data: refused, not 500."""
    from illumio_ops.services.collect.guard import ensure_binding
    _seed(ctx)
    with ctx.flows().connect() as conn:
        ensure_binding(conn, ctx.settings.current().pce, datetime(2026, 10, 27, tzinfo=UTC))
        conn.commit()
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["pce"].update(url="https://pce-b.example:8443"))
    login(client)
    assert client.get("/api/home/focus", environ_overrides=LOCAL).status_code == 409
    assert post(client, "/api/workbench/run", {"request": REQ}).status_code == 409


def test_predicted_events_refused_and_pce_failure_said(client, monkeypatch):
    """P6e: the predicted-block view is flows only; a PCE that cannot recompute is said, not an empty table."""
    from datetime import UTC, datetime, timedelta

    from illumio_ops.pce.async_query import PceQueryError
    from illumio_ops.services import workbench as wb
    login(client)
    end = datetime.now(UTC)
    window = {"start": (end - timedelta(days=1)).isoformat(), "end": end.isoformat()}
    r = post(client, "/api/workbench/predicted", {"request": {"mode": "events", "view": "detail", **window}})
    assert r.status_code == 400

    def boom(*a, **kw):
        raise PceQueryError("update_rules", 500, "boom")
    monkeypatch.setattr(wb, "predict_blocks", boom)
    r = post(client, "/api/workbench/predicted", {"request": {"mode": "flows", "view": "detail", **window}})
    assert r.status_code == 502 and r.get_json()["error"]["code"] == "predicted_failed"



def test_a_tab_s_newer_query_stops_its_older_pull_and_is_said_superseded(client, ctx, monkeypatch):
    """6.31.0: once the tab named by X-Illumio-Ops-Tab asks for another period, its earlier query is no longer
    wanted; another tab's query of the same period still is. A query no longer wanted answers 409 superseded."""
    from illumio_ops.services import workbench as wb
    from illumio_ops.services.ondemand import Superseded

    from .conftest import csrf
    login(client)
    _seed(ctx)
    token = csrf(client)
    asked = []
    real = wb.run

    def spy(ctx, req, *, now=None, wanted=None):
        asked.append(wanted)
        return real(ctx, req, now=now)
    monkeypatch.setattr(wb, "run", spy)

    def ask(body, tab):
        return client.post("/api/workbench/run", json={"request": body}, environ_overrides=LOCAL,
                           headers={"X-CSRFToken": token, "X-Illumio-Ops-Tab": tab})
    first = ask(REQ, "tab-one")
    assert first.status_code == 200, first.get_json()
    assert ask(REQ, "tab-two").status_code == 200
    assert ask({**REQ, "start": "2026-10-20T00:00:00Z"}, "tab-one").status_code == 200
    one_old, two, one_new = asked
    assert not one_old() and two() and one_new()

    def gone(ctx, req, *, now=None, wanted=None):
        raise Superseded
    monkeypatch.setattr(wb, "run", gone)
    r = ask(REQ, "tab-one")
    assert r.status_code == 409 and r.get_json()["error"]["code"] == "superseded"
