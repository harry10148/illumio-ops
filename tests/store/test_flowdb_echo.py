"""Echoes in the store: flagged, never a connection's primary row, so out of the rollups, the baselines and the
new-connection log; judged again when the record they mirror arrives later, and for days stored before 6.18.0."""
from datetime import UTC, datetime, timedelta

import pytest

from illumio_ops.domain.flows import FlowRecord
from illumio_ops.domain.values import DataOrigin, FlowDirection
from illumio_ops.store.flowdb.db import FlowDb
from illumio_ops.store.flowdb.flows import (
    judge_echo_backlog,
    mark_loaded_days,
    rebuild_rollup,
    upsert_flows,
)

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
MAIL, DNS = "172.22.1.254", "120.136.39.246"


def _rec(src, dst, port, *, at, state="snapshot", decision="unknown", direction=FlowDirection.INBOUND, proto=17):
    return FlowRecord(direction=direction, src_ip=src, dst_ip=dst, src_href=None, dst_href=None, src_hostname=None,
                      dst_hostname=None, src_managed=False, dst_managed=False, src_mode=None, dst_mode=None,
                      src_labels=(), dst_labels=(), port=port, proto=proto, own_process=None, own_user=None,
                      windows_service=None, policy_decision=decision, first_detected=at,
                      last_detected=at + timedelta(minutes=1), num_connections=1, bytes_in=None, bytes_out=None,
                      state=state, transmission=None, network_href=None)


def _forward(day):  # mail asks its DNS server every day: port 53 recurs on the server
    return _rec(MAIL, DNS, 53, at=NOW - timedelta(days=day), state="timed out", decision="potentially_blocked",
                direction=FlowDirection.OUTBOUND)


@pytest.fixture
def conn(tmp_path):
    c = FlowDb(tmp_path / "flows.sqlite").connect()
    yield c
    c.close()


def _flags(conn):
    return {(r["src_ip"], r["port"]): (r["echo"], r["is_primary"]) for r in conn.execute(
        "SELECT src_ip, port, echo, is_primary FROM flows WHERE last_detected >= ?", (NOW.isoformat()[:10],))}


def test_an_echo_after_the_record_it_mirrors_is_flagged_and_counts_nowhere(conn):
    upsert_flows(conn, [_forward(d) for d in (3, 2, 1, 0)], origin=DataOrigin.INGEST, now=NOW,
                 log_new_connections=True)
    upsert_flows(conn, [_rec(DNS, MAIL, 5938, at=NOW)], origin=DataOrigin.INGEST, now=NOW, log_new_connections=True)
    assert _flags(conn)[(DNS, 5938)] == (1, 0) and _flags(conn)[(MAIL, 53)] == (0, 1)
    rebuild_rollup(conn, NOW.date().isoformat())
    assert [tuple(r) for r in conn.execute("SELECT port FROM flow_rollup_daily")] == [(53,)]
    assert conn.execute("SELECT COUNT(*) FROM connection_baseline WHERE port = 5938").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM new_connection_log WHERE port = 5938").fetchone()[0] == 0


def test_an_echo_stored_first_is_judged_again_when_its_mirror_arrives(conn):
    upsert_flows(conn, [_forward(d) for d in (5, 4, 3)], origin=DataOrigin.INGEST, now=NOW)
    upsert_flows(conn, [_rec(DNS, MAIL, 5938, at=NOW)], origin=DataOrigin.INGEST, now=NOW, log_new_connections=True)
    assert _flags(conn)[(DNS, 5938)] == (0, 1)  # no mirror yet: kept as reported
    assert conn.execute("SELECT COUNT(*) FROM new_connection_log WHERE port = 5938").fetchone()[0] == 1
    upsert_flows(conn, [_forward(0)], origin=DataOrigin.INGEST, now=NOW + timedelta(minutes=10))
    assert _flags(conn)[(DNS, 5938)] == (1, 0)
    assert conn.execute("SELECT COUNT(*) FROM connection_baseline WHERE port = 5938").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM new_connection_log WHERE port = 5938").fetchone()[0] == 0


def test_days_stored_before_the_upgrade_are_judged_from_the_backlog(conn):
    upsert_flows(conn, [_forward(d) for d in (3, 2, 1, 0)] + [_rec(DNS, MAIL, 5938, at=NOW)],
                 origin=DataOrigin.INGEST, now=NOW)
    conn.execute("UPDATE flows SET echo = 0, is_primary = 1")  # as an older version left them
    conn.execute("DELETE FROM port_days")
    mark_loaded_days(conn, [(NOW - timedelta(days=d)).date().isoformat() for d in range(4)])
    changed = judge_echo_backlog(conn, seconds=None)
    assert NOW.date().isoformat() in changed and _flags(conn)[(DNS, 5938)] == (1, 0)
    assert conn.execute("SELECT COUNT(*) FROM echo_backlog").fetchone()[0] == 0
    assert conn.execute("SELECT dirty FROM rollup_state WHERE day = ?", (NOW.date().isoformat(),)).fetchone()[0] == 1


def test_the_backlog_stops_at_its_time_budget_and_resumes(conn):
    upsert_flows(conn, [_forward(d) for d in (3, 2, 1, 0)], origin=DataOrigin.INGEST, now=NOW)
    mark_loaded_days(conn, [(NOW - timedelta(days=d)).date().isoformat() for d in range(4)])
    judge_echo_backlog(conn, seconds=0)
    assert conn.execute("SELECT COUNT(*) FROM echo_backlog").fetchone()[0] == 4
    judge_echo_backlog(conn, seconds=None)
    assert conn.execute("SELECT COUNT(*) FROM echo_backlog").fetchone()[0] == 0


def test_a_gateways_reused_client_port_does_not_outweigh_the_server_it_reached(conn):
    """A NAT gateway's client ports come back on many days (lab .106: 8 to 13 of 37), more days than a server it
    reached once was ever seen on. Against the gateway's busiest port (443, every day) such a port is no service:
    the gateway's connection to the server is kept and the server's mirrored record is the echo."""
    gw, server = "114.35.37.162", "143.244.51.204"
    for d in range(10, 0, -1):
        at = NOW - timedelta(days=d)
        upsert_flows(conn, [_rec("198.51.100.7", gw, 443, at=at, state="timed out", decision="allowed", proto=6)],
                     origin=DataOrigin.INGEST, now=at)
        if d <= 6:  # the same client port, reused toward another server each of six days
            other = f"203.0.113.{d}"
            upsert_flows(conn, [_rec(gw, other, 443, at=at, direction=FlowDirection.OUTBOUND, proto=6),
                                _rec(other, gw, 5405, at=at, proto=6)], origin=DataOrigin.INGEST, now=at)
    upsert_flows(conn, [_rec(gw, server, 443, at=NOW, direction=FlowDirection.OUTBOUND, proto=6),
                        _rec(server, gw, 5405, at=NOW, proto=6)], origin=DataOrigin.INGEST, now=NOW)
    assert _flags(conn)[(gw, 443)] == (0, 1) and _flags(conn)[(server, 5405)] == (1, 0)
