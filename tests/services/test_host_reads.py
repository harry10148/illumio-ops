"""What a host page and an alert's page read of the flows: right, and without a pass over the whole table (.106: the
host page took 34 seconds, 31 of them asking whether six hosts have a VEN)."""
import json
from datetime import UTC, datetime, timedelta

import pytest

from illumio_ops.domain.filter import FilterSpec
from illumio_ops.domain.flows import normalize_flow
from illumio_ops.domain.values import AlertRuleType, DataOrigin
from illumio_ops.services.alerts import views
from illumio_ops.services.flowsource import latest_host_managed, query_flows
from illumio_ops.store.flowdb import workloads
from illumio_ops.store.flowdb.flows import upsert_flows
from tests.services.alerts.test_alert_console import _alert as _raised
from tests.services.collect.conftest import configured_ctx, raw_flow
from tests.services.test_host_baseline import _wl

NOW = datetime(2026, 11, 3, 12, tzinfo=UTC)


@pytest.fixture
def ctx(tmp_path):
    return configured_ctx(tmp_path, mode="full")


def _flow(ctx, i, at, *, src, dst, src_managed=True, dst_managed=True, first=None):
    raw = raw_flow(i, first or at - timedelta(minutes=1), at)
    raw["src"]["workload"].update(href=src, hostname="s", managed=src_managed)
    raw["dst"]["workload"].update(href=dst, hostname="d", managed=dst_managed)
    with ctx.flows().connect() as conn:
        upsert_flows(conn, [normalize_flow(raw)], origin=DataOrigin.INGEST, now=NOW)


def _href(n):
    return f"/orgs/1/workloads/{n}"


def test_a_hosts_ven_flag_is_the_inventorys_then_its_newest_flows(ctx):
    with ctx.flows().connect() as conn:
        workloads.replace_inventory(conn, [_wl(_href("held"), "held")])
        conn.commit()
    _flow(ctx, 1, NOW - timedelta(days=1), src=_href("held"), dst=_href("printer"), src_managed=False, dst_managed=False)
    _flow(ctx, 2, NOW - timedelta(days=40), src=_href("gone"), dst=_href("changed"), dst_managed=False)
    _flow(ctx, 3, NOW - timedelta(days=30), src=_href("x"), dst=_href("changed"), dst_managed=True)
    asked = {_href(n) for n in ("held", "printer", "gone", "changed", "never")}
    assert latest_host_managed(ctx, asked) == {_href("held"): True, _href("printer"): False, _href("gone"): True,
                                               _href("changed"): True}
    assert latest_host_managed(ctx, set()) == {}


def _alert(ctx, start, end):
    segment = {"filter": {"start": start.isoformat(), "end": end.isoformat()}, "view": "detail", "limit": 100}
    alert_id = _raised(ctx, rule_type=AlertRuleType.TRAFFIC, at=end)
    with ctx.db() as conn:
        conn.execute("UPDATE alerts SET evidence_json = ? WHERE id = ?",
                     (json.dumps({"kind": "flow", "segment": segment}), alert_id))
        conn.commit()
    return alert_id


def test_an_old_windows_connections_are_all_found_also_those_still_seen_since(ctx):
    """The window of an old alert is read to a day past its end, and the records spanning days on their own."""
    at = NOW - timedelta(days=20)
    window = (at - timedelta(minutes=5), at + timedelta(minutes=5))
    _flow(ctx, 1, at, src=_href("a"), dst=_href("short"))
    _flow(ctx, 2, at + timedelta(days=9), first=at - timedelta(minutes=2), src=_href("a"), dst=_href("long"))
    _flow(ctx, 3, at + timedelta(days=9), src=_href("a"), dst=_href("later"))  # not of the window
    _flow(ctx, 4, at + timedelta(days=9), first=at + timedelta(days=2), src=_href("a"), dst=_href("later2"))
    got = views.alert_evidence(ctx, _alert(ctx, *window), now=NOW)
    assert [r["dst_href"] for r in got.rows] == [_href("long"), _href("short")] and got.note is None  # newest first
    spec = FilterSpec(start=window[0], end=window[1])
    for order in ("last_detected_desc", "connections_desc"):
        q = query_flows(ctx, spec, limit=1, order=order, now=NOW)
        assert len(q.rows) == 1 and q.limit_hit  # one more was there: said


def test_only_a_record_that_spans_days_is_looked_for_past_the_window(ctx):
    with ctx.flows().connect() as conn:
        plan = [r[3] for r in conn.execute(
            "EXPLAIN QUERY PLAN SELECT id FROM flows f WHERE f.is_primary = 1 AND f.last_detected >= ? AND "
            "f.first_detected <= ? AND f.last_detected > ? AND substr(f.last_detected, 1, 10) > "
            "substr(f.first_detected, 1, 10) ORDER BY f.last_detected DESC LIMIT 5", ("a", "b", "c"))]
    assert plan == ["SEARCH f USING INDEX ix_flows_long (last_detected>?)"]
