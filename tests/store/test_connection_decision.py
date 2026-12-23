"""6.22.0 (flow db 0025): a connection's decision is the stricter of the two its VENs reported, and an open connection's
snapshots carry no byte count."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from illumio_ops.domain.flows import FlowRecord, normalize_flow, strictest
from illumio_ops.domain.values import DataOrigin, FlowDirection
from illumio_ops.services.flowsource import pair_row
from illumio_ops.store.flowdb.db import FlowDb
from illumio_ops.store.flowdb.flows import mark_loaded_days, merge_loaded, upsert_flows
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
        _to_24(c)
    with FlowDb(path).connect() as c:
        assert _read(c) == WANT


def _to_24(c):
    for column in ("own_decision", "own_boundary"):
        c.execute(f"ALTER TABLE flows DROP COLUMN {column}")
    c.execute("DROP TABLE detection_rises")
    c.execute("PRAGMA user_version = 24")
    c.commit()


def test_the_upgrade_puts_the_newest_observations_decision_right_in_the_baseline(path):
    """The new connections report reads the baseline: it said Allowed beside the traffic report's Potentially Blocked."""
    with FlowDb(path).connect() as c:
        _seed(c)
        _as_before(c)
        c.execute("UPDATE connection_baseline SET last_decision = 'allowed'")
        c.execute("UPDATE connection_baseline SET last_decision = 'blocked', last_seen = '2026-12-22T00:00:00+00:00' "
                  "WHERE port = 443")
        first = c.execute("SELECT first_seen FROM connection_baseline ORDER BY port").fetchall()
        _to_24(c)
    with FlowDb(path).connect() as c:
        assert [tuple(r) for r in c.execute("SELECT port, last_decision FROM connection_baseline ORDER BY port")] == [
            (22, "allowed"), (443, "blocked"), (8080, "potentially_blocked")]
        assert c.execute("SELECT first_seen FROM connection_baseline ORDER BY port").fetchall() == first


def test_the_upgrade_leaves_a_newer_observations_decision(path):
    with FlowDb(path).connect() as c:
        _seed(c)
        _as_before(c)
        c.execute("UPDATE connection_baseline SET last_decision = 'allowed', last_seen = '2026-12-22T00:00:00+00:00'")
        _to_24(c)
    with FlowDb(path).connect() as c:
        assert {r[0] for r in c.execute("SELECT last_decision FROM connection_baseline")} == {"allowed"}


def test_a_connection_open_across_the_upgrade_counts_its_bytes_when_it_ends(path):
    snap = _rec(OUT, "allowed", port=22, state="snapshot")
    with FlowDb(path).connect() as c:
        upsert_flows(c, [snap], origin=DataOrigin.INGEST, now=NOW, increments="cycle")
        c.execute("UPDATE flows SET bytes_in = 9000, own_bytes_in = 9000, counted_bytes = 9000")
        c.execute("UPDATE flow_increments SET bytes = 9000")
        _to_24(c)
    with FlowDb(path).connect() as c:
        upsert_flows(c, [replace(snap, state="closed", bytes_in=300, bytes_out=20, num_connections=6)],
                     origin=DataOrigin.INGEST, now=NOW, increments="cycle")
        assert [r[0] for r in c.execute("SELECT bytes FROM flow_increments ORDER BY rowid")] == [None, 320]


@pytest.mark.parametrize(("closed", "still_open"), [(OUT, IN), (IN, OUT)])
def test_one_end_closed_and_the_other_a_snapshot_keeps_the_closed_ends_bytes(path, closed, still_open):
    with FlowDb(path).connect() as c:
        upsert_flows(c, [_rec(closed, "allowed", state="closed"), _rec(still_open, "allowed", state="snapshot")],
                     origin=DataOrigin.INGEST, now=NOW)
        c.execute("UPDATE flows SET own_bytes_in = CASE state WHEN 'closed' THEN 300 ELSE 9000 END, "
                  "bytes_in = 9000, counted_bytes = 9000")
        c.execute("UPDATE flows SET bytes_in = 300 WHERE is_primary = 0 AND state = 'closed'")
        _to_24(c)
    with FlowDb(path).connect() as c:
        assert c.execute("SELECT bytes_in FROM flows WHERE is_primary = 1").fetchone()[0] == 300
        assert {r[0] for r in c.execute("SELECT counted_bytes FROM flows")} == {300}


def test_an_archived_day_read_back_is_put_right(path):
    with FlowDb(path).connect() as c:
        _seed(c)
        _as_before(c)
        mark_loaded_days(c, [NOW.date().isoformat()])
        merge_loaded(c, [NOW.date().isoformat()])
        assert _read(c) == WANT


def test_two_ends_on_two_archived_days_stay_one_connection(path):
    """The inbound record ends before midnight, the outbound one after it: the days are loaded one by one."""
    night = datetime(2026, 12, 20, 23, 58, tzinfo=UTC)
    with FlowDb(path).connect() as c:
        upsert_flows(c, [_rec(IN, "potentially_blocked", at=night),
                         replace(_rec(OUT, "allowed", at=night), last_detected=night + timedelta(minutes=4))],
                     origin=DataOrigin.INGEST, now=NOW)
        _as_before(c)
        c.execute("CREATE TEMP TABLE kept AS SELECT * FROM flows WHERE direction = 'outbound'")
        c.execute("DELETE FROM flows WHERE direction = 'outbound'")
        mark_loaded_days(c, ["2026-12-20"])
        merge_loaded(c, ["2026-12-20"])
        # alone, it is not made a connection of its own: that is the primary's, of another day
        assert c.execute("SELECT is_primary FROM flows").fetchall()[0][0] == 0
        c.execute("INSERT INTO flows SELECT * FROM kept")
        mark_loaded_days(c, ["2026-12-21"])
        merge_loaded(c, ["2026-12-20", "2026-12-21"])
        assert [tuple(r) for r in c.execute("SELECT direction, policy_decision FROM flows WHERE is_primary = 1")] == [
            ("outbound", "potentially_blocked")]


def test_the_upgrade_has_the_changed_days_rolled_up_again(path):
    with FlowDb(path).connect() as c:
        _seed(c)
        upsert_flows(c, [_rec(OUT, "allowed", at=NOW - timedelta(days=3))], origin=DataOrigin.INGEST, now=NOW)
        _as_before(c)
        c.execute("UPDATE rollup_state SET dirty = 0, built_at = '2026-12-21T00:00:00+00:00'")
        _to_24(c)
    with FlowDb(path).connect() as c:
        assert [tuple(r) for r in c.execute("SELECT day, dirty FROM rollup_state ORDER BY day")] == [
            ("2026-12-18", 0), ("2026-12-21", 1)]


def test_an_open_connections_snapshot_has_no_byte_count():
    raw = raw_flow(1, NOW, NOW) | {"dst_bi": 838_803_027_223, "dst_bo": 839_071_119_200}
    assert normalize_flow(raw | {"state": "snapshot"}).bytes_in is None
    closed = normalize_flow(raw | {"state": "closed"})
    assert (closed.bytes_in, closed.bytes_out) == (838_803_027_223, 839_071_119_200)
