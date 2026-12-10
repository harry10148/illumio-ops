"""Analysis tables of the flow database: detections (deduplicated), run state, results, daily lateral
snapshots and the focus list's first-seen record."""
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from illumio_ops.store.flowdb import analysis
from illumio_ops.store.flowdb.analysis import DetectionWrite, FocusWrite
from illumio_ops.store.flowdb.db import FlowDb

NOW = datetime(2026, 10, 25, 12, 0, tzinfo=UTC)


@pytest.fixture
def conn(tmp_path):
    c = FlowDb(tmp_path / "flows.sqlite").connect()
    yield c
    c.close()


def _det(fp="fanout|w1", *, seen=NOW, severity="medium", detector="fanout", targets=10):
    return DetectionWrite(detector=detector, fingerprint=fp, subject_key="w1", severity=severity,
                          first_seen=seen - timedelta(minutes=5), last_seen=seen, critical_asset=False,
                          summary_json=json.dumps({"targets": targets}), segment_json="{}", confidence_json="{}")


DEDUP = {"fanout": timedelta(minutes=60)}


def test_detection_upsert_dedups_within_window(conn):
    assert analysis.upsert_detections(conn, [_det()], dedup=DEDUP, late=False, at=NOW) == (1, 0)
    later = NOW + timedelta(minutes=30)
    assert analysis.upsert_detections(conn, [_det(seen=later, severity="high", targets=14)],
                                      dedup=DEDUP, late=False, at=later) == (0, 1)
    [row] = analysis.detections_since(conn, NOW - timedelta(days=1), limit=10)
    assert row["occurrences"] == 2 and row["severity"] == "high"
    assert row["last_seen"].startswith("2026-10-25T12:30") and json.loads(row["summary_json"])["targets"] == 14
    # an update never lowers the severity
    analysis.upsert_detections(conn, [_det(seen=later + timedelta(minutes=1), severity="low")],
                               dedup=DEDUP, late=False, at=later)
    assert analysis.detections_since(conn, NOW - timedelta(days=1), limit=10)[0]["severity"] == "high"


def test_detection_after_quiet_period_is_new_row(conn):
    analysis.upsert_detections(conn, [_det()], dedup=DEDUP, late=False, at=NOW)
    much_later = NOW + timedelta(hours=3)
    assert analysis.upsert_detections(conn, [_det(seen=much_later)], dedup=DEDUP, late=True,
                                      at=much_later) == (1, 0)
    rows = analysis.detections_since(conn, NOW - timedelta(days=1), limit=10)
    assert len(rows) == 2 and sorted(r["late"] for r in rows) == [0, 1]


def test_detections_filtered_by_detector(conn):
    analysis.upsert_detections(conn, [_det(), _det("new|a|b|22|6", detector="new_admin_connection")],
                               dedup=DEDUP | {"new_admin_connection": timedelta(days=30)}, late=False, at=NOW)
    rows = analysis.detections_since(conn, NOW - timedelta(days=1), detectors=("new_admin_connection",), limit=10)
    assert [r["detector"] for r in rows] == ["new_admin_connection"]


def test_run_and_result_roundtrip(conn):
    analysis.set_run(conn, "detect", started_at=NOW)
    analysis.set_run(conn, "detect", ok_at=NOW, watermark=NOW, status={"fanout": "ok"})
    run = analysis.get_run(conn, "detect")
    assert run["last_started_at"].startswith("2026-10-25T12:00") and run["watermark"].startswith("2026-10-25T12:00")
    assert json.loads(run["status_json"]) == {"fanout": "ok"} and run["last_error"] is None
    analysis.set_run(conn, "detect", error="boom")
    assert analysis.get_run(conn, "detect")["last_error"] == "boom"
    assert analysis.get_run(conn, "detect")["watermark"].startswith("2026-10-25T12:00")  # kept
    analysis.write_result(conn, "exposure", params={"hops": 3}, result={"nodes": 5}, at=NOW)
    res = analysis.read_result(conn, "exposure")
    assert json.loads(res["result_json"]) == {"nodes": 5} and json.loads(res["params_json"]) == {"hops": 3}
    assert analysis.read_result(conn, "focus") is None
    analysis.write_lateral_snapshot(conn, "2026-10-25", {"nodes": 5})
    analysis.write_lateral_snapshot(conn, "2026-10-25", {"nodes": 6})
    assert conn.execute("SELECT metrics_json FROM lateral_snapshot_daily").fetchall()[0][0] == '{"nodes": 6}'


def test_focus_first_seen_kept_and_missing_marked_inactive(conn):
    a, b = FocusWrite("fa", "tamper", 2.0, "{}"), FocusWrite("fb", "detection", 4.0, "{}")
    first = analysis.upsert_focus(conn, [a, b], at=NOW)
    later = NOW + timedelta(days=8)
    again = analysis.upsert_focus(conn, [a], at=later)
    assert first["fa"] == again["fa"] == NOW and set(again) == {"fa"}
    rows = {r["fingerprint"]: r for r in conn.execute("SELECT * FROM focus_items")}
    assert rows["fa"]["active"] == 1 and rows["fb"]["active"] == 0
    # back again after going inactive: still the first time it was seen
    assert analysis.upsert_focus(conn, [a, b], at=later)["fb"] == NOW


def test_delete_expired(conn):
    old = NOW - timedelta(days=100)
    analysis.upsert_detections(conn, [_det(seen=old), _det("fanout|w2", seen=NOW)], dedup=DEDUP, late=False, at=NOW)
    analysis.upsert_focus(conn, [FocusWrite("f-old", "tamper", 1.0, "{}")], at=old)
    analysis.upsert_focus(conn, [FocusWrite("f-new", "tamper", 1.0, "{}")], at=NOW)  # f-old now inactive
    analysis.write_lateral_snapshot(conn, "2026-06-01", {})
    analysis.write_lateral_snapshot(conn, "2026-10-25", {})
    n = analysis.delete_expired(conn, detections_before=NOW - timedelta(days=90),
                                focus_before=NOW - timedelta(days=90), snapshot_day_before="2026-07-27")
    assert n == 3
    assert [r["fingerprint"] for r in analysis.detections_since(conn, old - timedelta(days=1), limit=10)] == ["fanout|w2"]
    assert [r[0] for r in conn.execute("SELECT fingerprint FROM focus_items")] == ["f-new"]
    assert [r[0] for r in conn.execute("SELECT day FROM lateral_snapshot_daily")] == ["2026-10-25"]


def test_reset_clears_analysis_tables(tmp_path):
    fdb = FlowDb(tmp_path / "flows.sqlite")
    with fdb.connect() as c:
        analysis.upsert_detections(c, [_det()], dedup=DEDUP, late=False, at=NOW)
        analysis.write_result(c, "exposure", params={}, result={}, at=NOW)
    fdb.reset()
    with fdb.connect() as c:
        for table in ("detections", "analysis_runs", "analysis_results", "lateral_snapshot_daily", "focus_items"):
            assert c.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0


def test_late_detection_a_day_earlier_does_not_merge_into_newest(conn):
    # Final review #5: dedup measured one way merged any earlier late detection into the newest row.
    analysis.upsert_detections(conn, [_det(targets=12)], dedup=DEDUP, late=False, at=NOW)
    yesterday = NOW - timedelta(hours=24)
    assert analysis.upsert_detections(conn, [_det(seen=yesterday, targets=10)], dedup=DEDUP, late=True,
                                      at=NOW) == (1, 0)
    rows = {r["late"]: r for r in analysis.detections_since(conn, NOW - timedelta(days=2), limit=10)}
    assert rows[0]["last_seen"].startswith("2026-10-25T12:00") and json.loads(rows[0]["summary_json"])["targets"] == 12
    assert rows[1]["last_seen"].startswith("2026-10-24T12:00")


def test_late_detection_within_window_extends_without_replacing_newer_evidence(conn):
    analysis.upsert_detections(conn, [_det(targets=12)], dedup=DEDUP, late=False, at=NOW)
    earlier = NOW - timedelta(minutes=30)
    assert analysis.upsert_detections(conn, [_det(seen=earlier, targets=10)], dedup=DEDUP, late=True,
                                      at=NOW) == (0, 1)
    [row] = analysis.detections_since(conn, NOW - timedelta(days=1), limit=10)
    assert row["first_seen"].startswith("2026-10-25T11:25") and row["last_seen"].startswith("2026-10-25T12:00")
    assert json.loads(row["summary_json"])["targets"] == 12


def test_a_detection_keeps_every_end_it_was_seen_with(conn):
    # an alert rule's exclusion compares the ends: a later pass adding targets must not drop the earlier ones
    first = [["s", "w1", "10.0.0.1"], ["t", "ip:10.0.0.2", "10.0.0.2"]]
    analysis.upsert_detections(conn, [replace(_det(), ends_json=json.dumps(first))], dedup=DEDUP, late=False, at=NOW)
    later = NOW + timedelta(minutes=30)
    more = [["s", "w1", "10.0.0.1"], ["t", "ip:8.8.8.8", "8.8.8.8"]]
    analysis.upsert_detections(conn, [replace(_det(seen=later), ends_json=json.dumps(more))],
                               dedup=DEDUP, late=False, at=later)
    [row] = analysis.detections_since(conn, NOW - timedelta(days=1), limit=10)
    assert json.loads(row["ends_json"]) == [*first, ["t", "ip:8.8.8.8", "8.8.8.8"]]


def test_too_many_ends_are_unknown(conn):
    # security review 2026-10-31: the merge is bounded; past the cap the ends are unknown, which never leaves out
    many = [["t", f"ip:10.1.{i // 250}.{i % 250}", f"10.1.{i // 250}.{i % 250}"] for i in range(analysis.MAX_ENDS + 1)]
    analysis.upsert_detections(conn, [replace(_det(), ends_json=json.dumps(many))], dedup=DEDUP, late=False, at=NOW)
    assert analysis.detections_since(conn, NOW - timedelta(days=1), limit=10)[0]["ends_json"] is None
    analysis.upsert_detections(conn, [replace(_det("fanout|w2"), ends_json=json.dumps(many[:-1]))],
                               dedup=DEDUP, late=False, at=NOW)
    later = NOW + timedelta(minutes=30)
    analysis.upsert_detections(conn, [replace(_det("fanout|w2", seen=later), ends_json=json.dumps(many[-2:]))],
                               dedup=DEDUP, late=False, at=later)
    row = next(r for r in analysis.detections_since(conn, NOW - timedelta(days=1), limit=10)
               if r["fingerprint"] == "fanout|w2")
    assert row["ends_json"] is None


def test_a_detection_stored_before_ends_has_none(conn):
    analysis.upsert_detections(conn, [_det()], dedup=DEDUP, late=False, at=NOW)
    conn.execute("UPDATE detections SET ends_json = NULL")
    later = NOW + timedelta(minutes=30)
    analysis.upsert_detections(conn, [replace(_det(seen=later), ends_json='[["s", "w1", "10.0.0.1"]]')],
                               dedup=DEDUP, late=False, at=later)
    [row] = analysis.detections_since(conn, NOW - timedelta(days=1), limit=10)
    assert row["ends_json"] is None  # what the earlier pass saw is unknown: the ends stay unknown, not partial


def test_detections_the_old_rules_made_are_left_out_until_a_run_finds_them_again(conn):
    """6.19.3: a detection made before the counting changed (6.18.0) and not found since is not what the rules
    find now (lab .106: 44 high or critical such detections in a week, a replay by the new rules made 1). Every read
    that ranks, counts or lists detections leaves it out; detections_set_aside counts it for the report to say so."""
    from illumio_ops.store.flowdb.db import db_time
    analysis.upsert_detections(conn, [_det(), _det("fanout|w2")], dedup=DEDUP, late=False, at=NOW)
    changed = NOW + timedelta(hours=1)
    conn.execute("INSERT INTO counting_change (version, changed_at) VALUES ('6.18.0', ?)", (db_time(changed),))
    start, end = NOW - timedelta(days=1), NOW + timedelta(days=1)
    assert analysis.detection_counts(conn, start, end) == {}
    assert analysis.detections_first_seen_between(conn, start, end, limit=10) == ([], 0)
    assert analysis.detections_ranked(conn, start, limit=10) == ([], 0)
    assert analysis.detections_set_aside(conn, start, end) == 2
    # a run after the change finds w1 again: the rules now made it too
    analysis.upsert_detections(conn, [_det(seen=NOW + timedelta(minutes=30))], dedup=DEDUP, late=False,
                               at=changed + timedelta(hours=1))
    # and one it makes new counts from the start
    analysis.upsert_detections(conn, [_det("fanout|w3", seen=changed + timedelta(minutes=30))], dedup=DEDUP,
                               late=False, at=changed + timedelta(hours=1))
    assert analysis.detection_counts(conn, start, end) == {"fanout": (2, 0)}
    assert analysis.detections_first_seen_between(conn, start, end, limit=10)[1] == 2
    assert analysis.detections_ranked(conn, start, limit=10)[1] == 2
    assert analysis.detections_set_aside(conn, start, end) == 1


def test_a_detectors_own_change_sets_aside_only_its_detections_not_found_since(conn):
    """6.19.6: the pivot chain needs a new leg. A chain the old rule made and no run has found since is left out;
    the other detectors' detections are not, and detections_set_aside_by_detector says which change it was."""
    from illumio_ops.store.flowdb.db import db_time
    dedup = {**DEDUP, "pivot_chain": timedelta(days=1)}
    analysis.upsert_detections(conn, [_det(), _det("chain|a|b|c", detector="pivot_chain"),
                                      _det("chain|a|b|d", detector="pivot_chain")], dedup=dedup, late=False, at=NOW)
    changed = NOW + timedelta(hours=1)
    conn.execute("INSERT INTO detector_change (detector, version, changed_at) VALUES ('pivot_chain', '6.19.6', ?)",
                 (db_time(changed),))
    start, end = NOW - timedelta(days=1), NOW + timedelta(days=1)
    assert analysis.detection_counts(conn, start, end) == {"fanout": (1, 0)}
    assert analysis.detections_ranked(conn, start, limit=10)[1] == 1
    assert analysis.detections_set_aside(conn, start, end) == 2
    assert analysis.detections_set_aside_by_detector(conn, start, end) == [
        analysis.DetectorSetAside("pivot_chain", "6.19.6", changed, 2)]
    # the new rule finds one again: it counts from then on
    analysis.upsert_detections(conn, [_det("chain|a|b|c", detector="pivot_chain", seen=NOW + timedelta(minutes=30))],
                               dedup=dedup, late=False, at=changed + timedelta(hours=1))
    assert analysis.detection_counts(conn, start, end) == {"fanout": (1, 0), "pivot_chain": (1, 0)}
    assert [d.n for d in analysis.detections_set_aside_by_detector(conn, start, end)] == [1]
    # a counting change after it sets aside everything made before; those are not said as the detector's
    conn.execute("INSERT INTO counting_change (version, changed_at) VALUES ('6.20.0', ?)",
                 (db_time(changed + timedelta(hours=2)),))
    assert analysis.detections_set_aside(conn, start, end) == 3
    assert analysis.detections_set_aside_by_detector(conn, start, end) == []


def test_the_focus_list_is_read_only_when_made_after_the_last_rule_change(conn):
    from illumio_ops.store.flowdb.db import db_time
    analysis.write_result(conn, "focus", params={}, result={}, at=NOW)
    assert analysis.read_focus(conn) is not None
    conn.execute("INSERT INTO counting_change (version, changed_at) VALUES ('6.18.0', ?)",
                 (db_time(NOW - timedelta(days=3)),))
    assert analysis.read_focus(conn) is not None  # an earlier change: the list was made by these rules
    conn.execute("INSERT INTO detector_change (detector, version, changed_at) VALUES ('pivot_chain', '6.19.6', ?)",
                 (db_time(NOW + timedelta(seconds=1)),))
    assert analysis.read_focus(conn) is None
    analysis.write_result(conn, "focus", params={}, result={}, at=NOW + timedelta(hours=1))
    assert analysis.read_focus(conn) is not None
    conn.execute("INSERT INTO counting_change (version, changed_at) VALUES ('6.20.0', ?)",
                 (db_time(NOW + timedelta(hours=2)),))
    assert analysis.read_focus(conn) is None


def test_a_store_counted_by_these_rules_from_the_start_sets_no_detection_aside(conn):
    analysis.upsert_detections(conn, [_det()], dedup=DEDUP, late=False, at=NOW)
    start, end = NOW - timedelta(days=1), NOW + timedelta(days=1)
    assert analysis.detection_counts(conn, start, end) == {"fanout": (1, 0)}
    assert analysis.detections_set_aside(conn, start, end) == 0
