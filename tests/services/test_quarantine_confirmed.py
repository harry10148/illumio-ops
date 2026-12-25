"""Quarantine writes what was confirmed (6.31.0 operation review A42, A43): the hosts the person saw in the preview are
sent with the write, and a write to other hosts is refused; a host this tool released leaves the list until the
inventory is read again, and comes back when it is quarantined again."""
from datetime import UTC, datetime, timedelta

import pytest
import responses

from illumio_ops.services import quarantine
from illumio_ops.store import quarantine_actions
from illumio_ops.store.flowdb import labels as label_store
from illumio_ops.store.flowdb import workloads
from tests.e2e.test_fleet_e2e import _wl
from tests.services.test_quarantine import API, NOW, VIS, WL, _policy, _workload, ctx  # noqa: F401  (fixture)


@responses.activate
def test_a_write_to_other_hosts_than_the_confirmed_ones_is_refused(ctx):  # noqa: F811
    _policy()
    _workload(WL, [])
    responses.add(responses.PUT, f"{API}{WL}", status=204)
    # the person confirmed two hosts; the inventory now says only one of them can be quarantined
    with pytest.raises(quarantine.TargetsChanged):
        quarantine.apply(ctx, [WL, "/orgs/1/workloads/gone"], "Severe", by="admin", acknowledge_no_policy=False,
                         expect=[WL, "/orgs/1/workloads/gone"], now=NOW)
    assert not any(c.request.method == "PUT" for c in responses.calls)
    assert quarantine.history(ctx, WL) == []
    # the confirmed hosts are the ones it would go on: written
    out = quarantine.apply(ctx, [WL, "/orgs/1/workloads/gone"], "Severe", by="admin", acknowledge_no_policy=False,
                           expect=[WL], now=NOW)
    assert [(r.key, r.status) for r in out.results] == [(WL, "ok"), ("/orgs/1/workloads/gone", "skipped")]


def _held(c, read_at: datetime) -> None:
    w = "/orgs/1/workloads/"
    with c.flows().connect() as conn:
        severe = label_store.label_set_id(conn, (("Quarantine", "Severe"),))
        workloads.replace_inventory(conn, [_wl(w + "a", "a", "selective", severe, read_at)])
        conn.commit()


def _did(c, action: str, at: datetime, result: str = "ok") -> None:
    pce = c.settings.current().pce
    with c.db() as conn:
        quarantine_actions.add(conn, pce_url=pce.url, org_id=pce.org_id, at=at, by="illumio", action=action,
                               workload_href="/orgs/1/workloads/a", hostname="a", level="Severe" if action == "apply" else None,
                               previous_level=None, original_labels=[], result=result, detail=None)
        conn.commit()


def test_a_released_host_is_said_released_until_the_inventory_is_read_again(ctx):  # noqa: F811
    read = datetime.now(UTC) - timedelta(minutes=30)
    _held(ctx, read)
    _did(ctx, "apply", read - timedelta(days=1))
    [h] = quarantine.current(ctx).items
    assert h.released_at is None
    # released here after the inventory was read: the label the inventory shows is gone
    _did(ctx, "remove", read + timedelta(minutes=5))
    [h] = quarantine.current(ctx).items
    assert h.released_at is not None
    # a failed release later changes nothing
    _did(ctx, "remove", read + timedelta(minutes=6), result="failed")
    assert quarantine.current(ctx).items[0].released_at is not None
    # the inventory read again still holds the label: quarantined again since (another person, the PCE's console)
    _held(ctx, read + timedelta(minutes=20))
    [h] = quarantine.current(ctx).items
    assert h.released_at is None


def test_a_host_quarantined_again_by_this_tool_is_listed(ctx):  # noqa: F811
    read = datetime.now(UTC) - timedelta(minutes=30)
    _held(ctx, read)
    _did(ctx, "remove", read + timedelta(minutes=5))
    _did(ctx, "apply", read + timedelta(minutes=10))  # another administrator, before the inventory caught up
    [h] = quarantine.current(ctx).items
    assert h.released_at is None and h.applied_by == "illumio"
