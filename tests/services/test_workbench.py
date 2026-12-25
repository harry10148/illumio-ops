"""Workbench service (P6a): every number through the one segment entry (run_segment / the rankings), dimension tops
as one-level rankings, an alert's evidence as the starting conditions."""
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from illumio_ops.domain.filter import EndpointFilter, FlowCondition
from illumio_ops.domain.segment import FlowSegment, GroupBy
from illumio_ops.domain.values import (
    DataOrigin,
    SegmentDimension,
    SegmentMetric,
    SegmentView,
)
from illumio_ops.services import workbench
from illumio_ops.services.analysis.segments import run_segment
from illumio_ops.store.flowdb.flows import upsert_flows
from tests.services.collect.conftest import configured_ctx
from tests.services.reports.test_audit import _write, event
from tests.services.reports.test_findings import flow

NOW = datetime(2026, 10, 27, 1, tzinfo=UTC)
START, END = datetime(2026, 10, 21, tzinfo=UTC), datetime(2026, 10, 27, tzinfo=UTC)


@pytest.fixture
def ctx(tmp_path):
    c = configured_ctx(tmp_path, mode="full")
    flows = [flow(src="a", dst="db", port=445), flow(src="a", dst="db", port=445), flow(src="b", dst="db", port=3389),
             *(flow(src=f"h{i}", dst="web", port=443) for i in range(12))]
    with c.flows().connect() as conn:
        upsert_flows(conn, flows, origin=DataOrigin.INGEST, now=NOW)
    _write(c, [event("user.sign_in", datetime(2026, 10, 22, tzinfo=UTC), user="alice"),
               event("rule_set.update", datetime(2026, 10, 23, tzinfo=UTC), user="bob")])
    return c


def _flows(**kw):
    return workbench.FlowRequest(**{"mode": "flows", "condition": FlowCondition(), "start": START, "end": END,
                                    "view": SegmentView.DETAIL, **kw})


def test_run_detail_and_ranking_match_run_segment(ctx):
    req = _flows(view=SegmentView.RANKING, group_by=(GroupBy(dimension=SegmentDimension.DST_HOST),))
    got = workbench.run(ctx, req, now=NOW).result
    direct = run_segment(ctx, FlowSegment(filter=FlowCondition().within(START, END), view=SegmentView.RANKING,
                                          group_by=req.group_by, limit=req.limit), now=NOW)
    assert [(r.keys, r.value) for r in got.ranking] == [(r.keys, r.value) for r in direct.ranking]
    detail = workbench.run(ctx, _flows(condition=FlowCondition(dst=EndpointFilter(hrefs=("/orgs/1/workloads/db",)))),
                           now=NOW).result
    assert len(detail.detail) == 3


def test_dimension_top_ten(ctx):
    top = workbench.dimension(ctx, _flows(), SegmentDimension.SRC_HOST, now=NOW)
    assert len(top.rows) == 10 and top.limit_hit
    by_dst = workbench.dimension(ctx, _flows(metric=SegmentMetric.CONNECTIONS), SegmentDimension.DST_HOST, now=NOW)
    assert by_dst.rows[0].value == 12


def test_host_rankings_keep_all_three_flow_states(ctx):
    managed = flow(src="managed", dst="x", conns=100_000)
    unmanaged = flow(src="unmanaged", dst="x", conns=100_000)
    object.__setattr__(unmanaged, "src_managed", False)
    address = flow(unmanaged_src=True, dst="x", conns=100_000)
    for f in (managed, unmanaged, address):
        object.__setattr__(f, "first_detected", END - timedelta(minutes=3))
        object.__setattr__(f, "last_detected", END - timedelta(minutes=2))
    with ctx.flows().connect() as conn:
        conn.execute("DELETE FROM flows")
        upsert_flows(conn, [managed, unmanaged, address], origin=DataOrigin.INGEST, now=NOW)
    top = workbench.dimension(ctx, _flows(metric=SegmentMetric.CONNECTIONS), SegmentDimension.SRC_HOST, now=NOW)
    states = {r.keys[0]: r.managed[0] for r in top.rows}
    assert states.get("/orgs/1/workloads/managed") is True, states
    assert states["/orgs/1/workloads/unmanaged"] is False
    assert states[address.src_ip and f"ip:{address.src_ip}"] is False

    ranking = workbench.run(ctx, _flows(metric=SegmentMetric.CONNECTIONS, view=SegmentView.RANKING,
        group_by=(GroupBy(dimension=SegmentDimension.SRC_HOST),)), now=NOW).result.ranking
    assert {r.keys[0]: r.managed[0] for r in ranking} == states


def test_label_dimension_needs_key(ctx):
    with pytest.raises(ValidationError):
        workbench.dimension(ctx, _flows(), SegmentDimension.SRC_LABEL, now=NOW)
    top = workbench.dimension(ctx, _flows(), SegmentDimension.SRC_LABEL, label_key="app", now=NOW)
    assert top.rows[0].keys == ["Web"]


def test_event_dimensions_only(ctx):
    req = workbench.EventRequest(mode="events", start=START, end=END, view=SegmentView.DETAIL)
    top = workbench.dimension(ctx, req, SegmentDimension.EVENT_TYPE, now=NOW)
    assert {tuple(r.keys) for r in top.rows} == {("user.sign_in",), ("rule_set.update",)}
    with pytest.raises(ValidationError):
        workbench.dimension(ctx, req, SegmentDimension.SRC_HOST, now=NOW)
    assert len(workbench.run(ctx, req, now=NOW).result.detail) == 2


def test_period_capped_30_days():
    with pytest.raises(ValidationError):
        _flows(start=END - timedelta(days=31))


def test_predicted_block_not_here():
    """P6e: the predicted-block view is its own explicit action."""
    with pytest.raises(ValidationError):
        _flows(view=SegmentView.PREDICTED_BLOCK)


def test_from_alert_carries_segment(ctx, monkeypatch):
    seg = FlowSegment(filter=FlowCondition(dst=EndpointFilter(hrefs=("/orgs/1/workloads/db",))).within(START, END),
                      view=SegmentView.DETAIL, limit=50)
    monkeypatch.setattr(workbench, "evidence_segment", lambda ctx, alert_id: ("flow", seg.model_dump(mode="json")))
    req = workbench.from_alert(ctx, 7)
    assert isinstance(req, workbench.FlowRequest)
    assert (req.start, req.end, req.condition) == (START, END, seg.filter.condition())
    monkeypatch.setattr(workbench, "evidence_segment", lambda ctx, alert_id: None)
    assert workbench.from_alert(ctx, 8) is None


def test_meta_lists_label_keys(ctx):
    m = workbench.meta(ctx)
    assert m.max_days == 30 and m.default_days == 1 and m.mode == "full"


def test_lightweight_reuses_pull(tmp_path, monkeypatch):
    """Review Focus 3: the first query pulls the period, the next clicks read the held pull, and the answer says so."""
    from illumio_ops.services import workbench_store
    from illumio_ops.services.ondemand import OnDemandResult
    c = configured_ctx(tmp_path, mode="lightweight")
    opened = []

    def fake_open(ctx, *, start, end, spec=None, now=None, wanted=None):
        opened.append((start, end))
        return OnDemandResult(ctx=ctx, rows=7, windows=1, truncated=[], earliest=start, capped_total=False,
                              unread_from=None), lambda: None
    monkeypatch.setattr(workbench_store, "open_period", fake_open)
    workbench_store.drop()
    try:
        got = workbench.run(c, _flows(), now=NOW)
        top = workbench.dimension(c, _flows(), SegmentDimension.SRC_HOST, now=NOW)
        assert got.pulled is not None and got.pulled.rows == 7 and top.pulled is not None and len(opened) == 1
    finally:
        workbench_store.drop()


def test_host_without_hostname_named_from_inventory(ctx):
    """Lab acceptance 2026-10-30: flows the PCE sends without a hostname showed a workload href; the inventory's
    hostname (or name) is shown instead."""
    from illumio_ops.store.flowdb import workloads
    with ctx.flows().connect() as conn:
        upsert_flows(conn, [flow(src="x", dst="nohost", port=22)], origin=DataOrigin.INGEST, now=NOW)
        conn.execute("UPDATE flows SET dst_hostname = NULL WHERE dst_key = '/orgs/1/workloads/nohost'")
        workloads.replace_inventory(conn, [workloads.WorkloadRow(
            href="/orgs/1/workloads/nohost", hostname=None, name="k8s-node02", managed=1, enforcement_mode=None,
            visibility_level=None, os_id=None, ven_version=None, ven_href=None, label_set=None, online=1,
            risk_exposure=None, risk_percent=None, risk_updated_at=None, fetched_at="x")])
        conn.commit()
    top = workbench.dimension(ctx, _flows(), SegmentDimension.DST_HOST, now=NOW)
    assert {r.keys[0]: r.display[0] for r in top.rows}["/orgs/1/workloads/nohost"] == "k8s-node02"
    ranked = workbench.run(ctx, _flows(view=SegmentView.RANKING, group_by=(GroupBy(dimension=SegmentDimension.DST_HOST),)),
                           now=NOW).result.ranking
    assert {r.keys[0]: r.display[0] for r in ranked}["/orgs/1/workloads/nohost"] == "k8s-node02"


def test_host_unknown_to_inventory_shown_by_address(ctx):
    """Lab acceptance 2026-10-30: some hosts are in neither the flows' hostnames nor the inventory (container or
    deleted workloads): their address is shown, never the href."""
    with ctx.flows().connect() as conn:
        upsert_flows(conn, [flow(src="x", dst="ghost", port=22)], origin=DataOrigin.INGEST, now=NOW)
        conn.execute("UPDATE flows SET dst_hostname = NULL WHERE dst_key = '/orgs/1/workloads/ghost'")
        ip = conn.execute("SELECT dst_ip FROM flows WHERE dst_key = '/orgs/1/workloads/ghost'").fetchone()[0]
        conn.commit()
    top = workbench.dimension(ctx, _flows(), SegmentDimension.DST_HOST, now=NOW)
    assert {r.keys[0]: r.display[0] for r in top.rows}["/orgs/1/workloads/ghost"] == ip


# ── final review (Codex, 2026-10-30) ─────────────────────────────────────────

def test_event_host_keyed_by_href_and_selectable(ctx):
    """#4: an event host's key is its workload href (the name is what is shown), so choosing it narrows to it."""
    from illumio_ops.store.flowdb import workloads
    href = "/orgs/1/workloads/web01"
    with ctx.flows().connect() as conn:
        workloads.replace_inventory(conn, [workloads.WorkloadRow(
            href=href, hostname="web01", name=None, managed=1, enforcement_mode=None, visibility_level=None,
            os_id=None, ven_version=None, ven_href="/orgs/1/vens/v1", label_set=None, online=1, risk_exposure=None,
            risk_percent=None, risk_updated_at=None, fetched_at="x")])
        conn.commit()
    _write(ctx, [event("agent.tampering", datetime(2026, 10, 24, tzinfo=UTC),
                       extra={"created_by": {"ven": {"href": "/orgs/1/vens/v1", "hostname": "web01"}}})])
    req = workbench.EventRequest(mode="events", start=START, end=END, view=SegmentView.DETAIL)
    top = workbench.dimension(ctx, req, SegmentDimension.EVENT_HOST, now=NOW)
    row = next(r for r in top.rows if r.keys[0] == href)
    assert row.display[0] == "web01"
    picked = req.model_copy(update={"host_hrefs": (href,)})
    assert len(workbench.run(ctx, picked, now=NOW).result.detail) == 1


def test_event_actors_exact(ctx):
    """#5 for events: choosing an actor is that actor, not every name containing it."""
    req = workbench.EventRequest(mode="events", start=START, end=END, view=SegmentView.DETAIL, actors=("alice",))
    assert [r.created_by_name for r in workbench.run(ctx, req, now=NOW).result.detail] == ["alice"]


def test_invalid_segment_refused_before_any_pull(tmp_path, monkeypatch):
    """#7: a ranking without a group is refused before the period is read from the PCE."""
    from illumio_ops.services import workbench_store
    c = configured_ctx(tmp_path, mode="lightweight")
    monkeypatch.setattr(workbench_store, "open_period", lambda *a, **k: pytest.fail("pulled"))
    with pytest.raises(ValidationError):
        workbench.run(c, _flows(view=SegmentView.RANKING, group_by=()), now=NOW)


def test_pce_switch_during_a_held_read_refused(tmp_path, monkeypatch):
    """#1: the PCE changes while a request reads the held pull: its answer is about the old PCE, so it is refused
    (full mode raises StaleGeneration the same way) and the held pull is dropped."""
    from illumio_ops.services import workbench_store
    from illumio_ops.services.ondemand import OnDemandResult
    from illumio_ops.store.flowdb.db import StaleGeneration
    c = configured_ctx(tmp_path, mode="lightweight")
    monkeypatch.setattr(workbench_store, "open_period", lambda ctx, **kw: (OnDemandResult(
        ctx=ctx, rows=1, windows=1, truncated=[], earliest=None, capped_total=False, unread_from=None), lambda: None))
    real = workbench.run_segment

    def switch_meanwhile(read, seg, *, now=None):
        out = real(read, seg, now=now)
        c.flows().generation += 1
        return out
    monkeypatch.setattr(workbench, "run_segment", switch_meanwhile)
    workbench_store.drop()
    try:
        with pytest.raises(StaleGeneration):
            workbench.run(c, _flows(), now=NOW)
    finally:
        workbench_store.drop()
