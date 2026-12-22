"""6.22.0 (flow db 0025): a connection's decision is the stricter of the two its VENs reported, and an open connection's
snapshots carry no byte count."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from illumio_ops.domain.flows import FlowRecord, normalize_flow, strictest
from illumio_ops.domain.values import DataOrigin, FlowDirection
from illumio_ops.services.flowsource import pair_row
from illumio_ops.store.flowdb.db import FlowDb
from illumio_ops.store.flowdb.flows import mark_loaded_days, upsert_flows
from tests.services.collect.conftest import raw_flow

NOW = datetime(2026, 12, 21, 12, tzinfo=UTC)
IN, OUT = FlowDirection.INBOUND, FlowDirection.OUTBOUND


def _rec(direction, decision, *, at=NOW, client="server", boundary="", state="active", port=8080):
    return FlowRecord(direction=direction, src_ip="10.0.0.1", dst_ip="10.0.0.2", src_href="/orgs/1/workloads/n",
                      dst_href="/orgs/1/workloads/p", src_hostname="node", dst_hostname="pod", src_managed=True,
                      dst_managed=True, src_mode="selective", dst_mode="visibility_only", src_labels=(), dst_labels=(),
                      port=port, proto=6, own_process=None, own_user=None, windows_service=None,
                      policy_decision=decision, first_detected=at, last_detected=at + timedelta(minutes=1),
                      num_connections=5, bytes_in=None, bytes_out=None, state=state, transmission=None,
                      network_href=None, client_type=client, boundary_decision=boundary)


@pytest.fixture
def path(tmp_path):
    return tmp_path / "flows.sqlite"


def _primary(conn):
    return tuple(conn.execute("SELECT direction, policy_decision, boundary_decision FROM flows WHERE is_primary = 1").fetchone())


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_let_out_but_not_let_in_is_not_allowed(path, order):
    """.106: node -> pod, allowed by the node's VEN and potentially blocked by the pod's, counted as allowed."""
    recs = [_rec(OUT, "allowed"), _rec(IN, "potentially_blocked", boundary="blocked")]
    with FlowDb(path).connect() as c:
        for i in order:  # whichever end's record comes first
            upsert_flows(c, [recs[i]], origin=DataOrigin.INGEST, now=NOW)
        assert _primary(c) == ("outbound", "potentially_blocked", "blocked")  # and why, from the end that decided
        upsert_flows(c, [replace(recs[0], num_connections=9)], origin=DataOrigin.INGEST, now=NOW)  # read again
        assert _primary(c) == ("outbound", "potentially_blocked", "blocked")
        own = c.execute("SELECT COALESCE(own_decision, policy_decision) FROM flows ORDER BY direction DESC").fetchall()
        assert [r[0] for r in own] == ["allowed", "potentially_blocked"]


@pytest.mark.parametrize(("ends", "want"), [
    (("allowed", "allowed"), "allowed"), (("potentially_blocked", "allowed"), "potentially_blocked"),
    (("potentially_blocked", "blocked"), "blocked"), (("unknown", "allowed"), "allowed")])
def test_the_stricter_end_decides(ends, want):
    assert strictest([(d, "") for d in ends])[0] == want
    assert pair_row(_rec(OUT, ends[0]), _rec(IN, ends[1])).policy_decision == want  # read live as stored


def test_a_network_devices_record_decides_nothing(path):
    with FlowDb(path).connect() as c:
        upsert_flows(c, [_rec(OUT, "allowed"), replace(_rec(IN, "unknown", client="flowlink"))],
                     origin=DataOrigin.INGEST, now=NOW)
        assert _primary(c)[1] == "allowed"


def _as_before(c):
    """The flows table as 6.21.0 kept it: each row its own decision, a snapshot's bytes added up."""
    c.execute("UPDATE flows SET policy_decision = COALESCE(own_decision, policy_decision), "
              "boundary_decision = CASE WHEN own_decision IS NULL THEN boundary_decision ELSE own_boundary END, "
              "own_decision = NULL, own_boundary = NULL")
    c.execute("UPDATE flows SET bytes_in = 7, bytes_out = 7, own_bytes_in = 7, own_bytes_out = 7")


def _seed(c):
    upsert_flows(c, [_rec(OUT, "allowed"), _rec(IN, "potentially_blocked"), _rec(OUT, "allowed", port=443),
                     _rec(OUT, "allowed", port=22, state="snapshot")], origin=DataOrigin.INGEST, now=NOW)


def _read(c):
    return [tuple(r) for r in c.execute("SELECT port, policy_decision, bytes_in, own_bytes_out FROM flows "
                                        "WHERE is_primary = 1 ORDER BY port")]


WANT = [(22, "allowed", None, None), (443, "allowed", 7, 7), (8080, "potentially_blocked", 7, 7)]


def test_the_upgrade_puts_both_right(path):
    with FlowDb(path).connect() as c:
        _seed(c)
        _as_before(c)
        for column in ("own_decision", "own_boundary"):
            c.execute(f"ALTER TABLE flows DROP COLUMN {column}")
        c.execute("PRAGMA user_version = 24")
        c.commit()
    with FlowDb(path).connect() as c:
        assert _read(c) == WANT


def test_an_archived_day_read_back_is_put_right(path):
    with FlowDb(path).connect() as c:
        _seed(c)
        _as_before(c)
        mark_loaded_days(c, [NOW.date().isoformat()])
        assert _read(c) == WANT


def test_an_open_connections_snapshot_has_no_byte_count():
    raw = raw_flow(1, NOW, NOW) | {"dst_bi": 838_803_027_223, "dst_bo": 839_071_119_200}
    assert normalize_flow(raw | {"state": "snapshot"}).bytes_in is None
    closed = normalize_flow(raw | {"state": "closed"})
    assert (closed.bytes_in, closed.bytes_out) == (838_803_027_223, 839_071_119_200)
