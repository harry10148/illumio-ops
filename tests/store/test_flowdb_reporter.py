"""Who reported a record (6.18.0): a VEN's record is taken as reported, an ingested (flowlink) copy of a connection a
VEN reported joins it and never counts, and a store kept before is paired and judged again by the same rules."""
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from illumio_ops.domain.flows import FlowRecord, normalize_flow
from illumio_ops.domain.values import DataOrigin, FlowDirection
from illumio_ops.store.flowdb.db import FlowDb
from illumio_ops.store.flowdb.flows import (
    judge_echo_backlog,
    mark_loaded_days,
    rebuild_rollup,
    upsert_flows,
)

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "pce" / "flows_sample.json"
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
A, B = "10.0.0.5", "10.0.0.9"


@pytest.fixture
def conn(tmp_path):
    c = FlowDb(tmp_path / "flows.sqlite").connect()
    yield c
    c.close()


def _rec(src, dst, port, *, client_type, direction=FlowDirection.OUTBOUND, at=NOW, state="snapshot",
         decision="unknown", process=None, conns=1):
    return FlowRecord(direction=direction, src_ip=src, dst_ip=dst, src_href=None, dst_href=None, src_hostname=None,
                      dst_hostname=None, src_managed=False, dst_managed=False, src_mode=None, dst_mode=None,
                      src_labels=(), dst_labels=(), port=port, proto=6, own_process=process, own_user=None,
                      windows_service=None, policy_decision=decision, first_detected=at,
                      last_detected=at + timedelta(minutes=1), num_connections=conns, bytes_in=None, bytes_out=None,
                      state=state, transmission=None, network_href=None, client_type=client_type)


def _rows(conn):
    return [dict(r) for r in conn.execute("SELECT src_ip, dst_ip, port, direction, client_type, ingest, conn_key, "
                                          "is_primary, echo, policy_decision FROM flows ORDER BY id")]


def test_the_samples_flowlink_copy_joins_the_vens_connection(conn):
    # the sample's first two records: host-03's VEN reported host-01 → :2055, the gateway exported the same
    inbound, copy = [normalize_flow(r) for r in json.loads(FIXTURE.read_text())[:2]]
    assert (inbound.client_type, copy.client_type, copy.ingest, inbound.ingest) == ("server", "flowlink", True, False)
    stats = upsert_flows(conn, [inbound, copy], origin=DataOrigin.INGEST, now=NOW)
    rows = _rows(conn)
    assert stats.paired == 0 and len({r["conn_key"] for r in rows}) == 1
    assert [(r["client_type"], r["is_primary"]) for r in rows] == [("server", 1), ("flowlink", 0)]


def test_a_copy_the_same_way_as_the_vens_record_counts_once_as_the_ven_reported_it(conn):
    ven = _rec(A, B, 443, client_type="server", state="closed", decision="allowed", process="curl", conns=3)
    copy = _rec(A, B, 443, client_type="flowlink", at=NOW + timedelta(seconds=30), conns=7)
    upsert_flows(conn, [copy, ven], origin=DataOrigin.INGEST, now=NOW)  # the copy arrives first: still not primary
    rows = _rows(conn)
    assert [(r["client_type"], r["is_primary"]) for r in rows] == [("flowlink", 0), ("server", 1)]
    rebuild_rollup(conn, NOW.date().isoformat())
    assert [tuple(r) for r in conn.execute("SELECT policy_decision, connections FROM flow_rollup_daily")] == [
        ("allowed", 3)]


def test_a_copy_hours_away_from_any_vens_record_is_a_connection_of_its_own(conn):
    upsert_flows(conn, [_rec(A, B, 443, client_type="server", state="closed", decision="allowed"),
                        _rec(A, B, 443, client_type="flowlink", at=NOW + timedelta(hours=3))],
                 origin=DataOrigin.INGEST, now=NOW)
    assert sum(r["is_primary"] for r in _rows(conn)) == 2


def test_the_other_way_of_a_vens_connection_is_an_echo(conn):
    upsert_flows(conn, [_rec(A, B, 443, client_type="server", state="closed", decision="allowed"),
                        _rec(B, A, 51022, client_type="flowlink", direction=FlowDirection.INBOUND)],
                 origin=DataOrigin.INGEST, now=NOW)
    assert [(r["port"], r["echo"], r["is_primary"]) for r in _rows(conn)] == [(443, 0, 1), (51022, 1, 0)]


def test_a_vens_record_to_itself_is_never_an_echo(conn):
    # lab .106: an idle VEN's snapshots of pce.lab.local to itself, with a process, were judged echoes
    upsert_flows(conn, [_rec(A, A, 8443, client_type="server", process="java"),
                        _rec(A, A, 41000, client_type="server", process="haproxy")],
                 origin=DataOrigin.INGEST, now=NOW)
    assert [(r["echo"], r["is_primary"]) for r in _rows(conn)] == [(0, 1), (0, 1)]


def test_a_record_read_again_with_its_reporter_gets_it(conn):
    unsaid = _rec(A, B, 443, client_type=None)  # stored before 6.18.0: told by its look, an ingested record's
    upsert_flows(conn, [unsaid], origin=DataOrigin.INGEST, now=NOW)
    assert (_rows(conn)[0]["client_type"], _rows(conn)[0]["ingest"]) == (None, 1)
    stats = upsert_flows(conn, [replace(unsaid, client_type="server")], origin=DataOrigin.INGEST, now=NOW)
    assert stats.unchanged == 0 and (_rows(conn)[0]["client_type"], _rows(conn)[0]["ingest"]) == ("server", 0)
    upsert_flows(conn, [replace(unsaid, client_type="flowlink")], origin=DataOrigin.INGEST, now=NOW)
    assert _rows(conn)[0]["client_type"] == "server"  # once said, kept


def test_a_store_kept_before_is_paired_again_by_the_backlog(conn):
    ven = _rec(A, B, 443, client_type="server", state="closed", decision="allowed", conns=3)
    copy = _rec(A, B, 443, client_type="flowlink", conns=7, at=NOW + timedelta(seconds=20))
    upsert_flows(conn, [ven, copy], origin=DataOrigin.INGEST, now=NOW)
    # as 6.17 kept it: no reporter, the copy a connection of its own (it paired outbound with inbound only)
    conn.execute("UPDATE flows SET client_type = NULL, conn_key = record_key, is_primary = 1")
    conn.execute("UPDATE flows SET ingest = 0")  # what an archive written before 6.18.0 reads back as
    mark_loaded_days(conn, [NOW.date().isoformat()])
    assert [r["ingest"] for r in _rows(conn)] == [0, 1]  # told by their look
    judge_echo_backlog(conn, seconds=None)
    rows = _rows(conn)
    assert len({r["conn_key"] for r in rows}) == 1 and [r["is_primary"] for r in rows] == [1, 0]
    rebuild_rollup(conn, NOW.date().isoformat())
    assert [tuple(r) for r in conn.execute("SELECT connections FROM flow_rollup_daily")] == [(3,)]


def _without_settling(c):
    """The detections table as it was before 0024."""
    c.execute("DROP INDEX ix_detections_unsettled")
    c.execute("DROP INDEX ix_detections_untold")
    for column in ("available_at", "settled", "withdrawn_at", "alerts_told"):
        c.execute(f"ALTER TABLE detections DROP COLUMN {column}")


def test_the_upgrade_tells_stored_records_by_their_look_and_queues_every_day(tmp_path):
    path = tmp_path / "flows.sqlite"
    with FlowDb(path).connect() as c:
        upsert_flows(c, [_rec(A, B, 443, client_type=None, state="closed", decision="allowed"),
                         _rec(A, B, 443, client_type=None, at=NOW + timedelta(seconds=20)),  # an ingested copy
                         _rec(B, A, 8443, client_type=None, process="java"),  # an idle VEN's snapshot
                         _rec(A, B, 22, client_type=None, at=NOW - timedelta(days=2))],
                     origin=DataOrigin.INGEST, now=NOW)
        judge_echo_backlog(c, seconds=None)
        c.execute("ALTER TABLE flows DROP COLUMN ingest")
        c.execute("ALTER TABLE flows DROP COLUMN client_type")
        c.execute("ALTER TABLE flows DROP COLUMN boundary_decision")
        for column in ("own_decision", "own_boundary"):
            c.execute(f"ALTER TABLE flows DROP COLUMN {column}")
        c.execute("ALTER TABLE workloads DROP COLUMN networks_json")
        c.execute("DROP TABLE counting_change")
        c.execute("DROP TABLE detector_change")
        c.execute("DROP TABLE detection_rises")
        _without_settling(c)
        c.execute("PRAGMA user_version = 19")
        c.commit()
    with FlowDb(path).connect() as c:
        assert [tuple(r) for r in c.execute("SELECT port, state, client_type, ingest FROM flows ORDER BY id")] == [
            (443, "closed", None, 0), (443, "snapshot", None, 1), (8443, "snapshot", None, 0),
            (22, "snapshot", None, 1)]
        days = {(NOW - timedelta(days=d)).date().isoformat() for d in (0, 2)}
        assert {r[0] for r in c.execute("SELECT day FROM echo_backlog WHERE step = 1")} == days
        from illumio_ops.store.flowdb.echo import counting_change
        ch = counting_change(c)
        assert ch is not None and ch.version == "6.18.0" and ch.settled_at is None
        assert ch.from_day == min(days)  # the days before it kept no records to judge again
        judge_echo_backlog(c, seconds=None)
        assert counting_change(c).settled_at is not None  # every day judged: numbers from now on are the new count


def test_a_new_store_went_through_no_change(tmp_path):
    from illumio_ops.store.flowdb.echo import counting_change
    with FlowDb(tmp_path / "flows.sqlite").connect() as c:
        assert counting_change(c) is None


@pytest.mark.parametrize("ven_first", [True, False])
def test_a_vens_record_and_an_ingested_one_under_one_key_keep_the_vens(conn, ven_first):
    # lab .106, one day: 90 keys held both (first seen in the same second); the VEN's record is the one kept
    ven = _rec(A, B, 443, client_type="endpoint", state="timed out", decision="potentially_blocked",
               process="chrome.exe", conns=141)
    ingested = replace(ven, client_type="flowlink", state="snapshot", policy_decision="unknown", own_process=None,
                       num_connections=330, last_detected=ven.last_detected + timedelta(seconds=3))
    for r in ([ven, ingested] if ven_first else [ingested, ven]):
        upsert_flows(conn, [r], origin=DataOrigin.INGEST, now=NOW, increments="cycle")
    row = conn.execute("SELECT client_type, ingest, policy_decision, num_connections, initiator_process "
                       "FROM flows").fetchall()
    assert [tuple(r) for r in row] == [("endpoint", 0, "potentially_blocked", 141, "chrome.exe")]
    grew = conn.execute("SELECT SUM(connections) FROM flow_increments").fetchone()[0]
    assert grew == (141 if ven_first else 330)  # measured as it came; after the VEN's, nothing grows past it


def test_one_batch_with_both_under_one_key_keeps_the_vens():
    from illumio_ops.domain.flows import merge_sightings
    ven = _rec(A, B, 443, client_type="server", state="closed", decision="allowed", process="curl", conns=3)
    ingested = replace(ven, client_type="flowlink", state="snapshot", policy_decision="unknown", own_process=None,
                       num_connections=9)
    assert merge_sightings(ven, ingested) == ven and merge_sightings(ingested, ven) == ven


def test_the_connections_count_is_the_vens_not_its_copys(conn):
    ven = _rec(A, B, 443, client_type="server", state="closed", decision="allowed", conns=3)
    copy = _rec(A, B, 443, client_type="flowlink", conns=50, at=NOW + timedelta(seconds=20))
    upsert_flows(conn, [ven, copy], origin=DataOrigin.INGEST, now=NOW, increments="cycle")
    assert conn.execute("SELECT SUM(connections) FROM flow_increments").fetchone()[0] == 3


@pytest.mark.parametrize("held", [True, False])
def test_the_upgrade_marks_the_pivot_chain_changed_only_where_it_had_made_detections(tmp_path, held):
    """6.19.6: a store holding pivot chains the old rule made gets the change, so the reads leave them out until a
    run finds one again; a store without any went through no change."""
    from illumio_ops.store.flowdb import analysis
    path = tmp_path / "flows.sqlite"
    with FlowDb(path).connect() as c:
        if held:
            analysis.upsert_detections(c, [analysis.DetectionWrite(
                detector="pivot_chain", fingerprint="chain|a|b|c", subject_key="a", severity="high",
                first_seen=NOW, last_seen=NOW, critical_asset=True, summary_json="{}", segment_json="{}",
                confidence_json="{}")], dedup={"pivot_chain": timedelta(days=1)}, late=False, at=NOW)
        c.execute("DROP TABLE detector_change")
        c.execute("DROP TABLE detection_rises")
        c.execute("ALTER TABLE flows DROP COLUMN boundary_decision")
        for column in ("own_decision", "own_boundary"):
            c.execute(f"ALTER TABLE flows DROP COLUMN {column}")
        _without_settling(c)
        c.execute("PRAGMA user_version = 21")
        c.commit()
    with FlowDb(path).connect() as c:
        rows = [tuple(r)[:2] for r in c.execute("SELECT detector, version FROM detector_change")]
        assert rows == ([("pivot_chain", "6.19.6")] if held else [])
        assert analysis.detections_set_aside(c, NOW - timedelta(days=1), NOW + timedelta(days=1)) == (1 if held else 0)
