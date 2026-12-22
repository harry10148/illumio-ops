"""Reports say where the period's records went and when the counting rules changed (6.18.0, reports/method.py)."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from illumio_ops.domain.values import FlowDirection, IngestSource, Language
from illumio_ops.i18n import translate
from illumio_ops.services.reports import generate, method
from illumio_ops.store.flowdb import ingest_state
from illumio_ops.store.flowdb.echo import counting_change
from tests.services.collect.conftest import configured_ctx
from tests.services.reports.test_findings import NOW, flow
from tests.services.reports.test_traffic import _write

START, END = datetime(2026, 10, 20, tzinfo=UTC), datetime(2026, 10, 27, tzinfo=UTC)


@pytest.fixture
def ctx(tmp_path):
    return configured_ctx(tmp_path)


def _connection():
    """One connection as lab reports them: the client's VEN, the server's VEN, the gateway's NetFlow copy of it and
    the NetFlow reply half."""
    ven = replace(flow(src="web", dst="db", port=445), client_type="server", state="closed")
    other_end = replace(ven, direction=FlowDirection.INBOUND, first_detected=ven.first_detected + timedelta(seconds=5),
                        last_detected=ven.last_detected + timedelta(seconds=5))
    copy = replace(ven, client_type="flowlink", state="snapshot", policy_decision="unknown", own_process=None,
                   first_detected=ven.first_detected + timedelta(seconds=20),
                   last_detected=ven.last_detected + timedelta(seconds=20))
    reply = replace(copy, direction=FlowDirection.INBOUND, src_ip=ven.dst_ip, dst_ip=ven.src_ip, src_href=ven.dst_href,
                    dst_href=ven.src_href, port=51000)
    return [ven, other_end, copy, reply]


def _lines(ctx, **kw):
    return generate.coverage_text(ctx, START, END, Language.EN, now=NOW, tz=UTC, flows=True, **kw)


def test_the_data_notes_account_for_every_record(ctx):
    _write(ctx, _connection())
    want = translate(Language.EN, "rpt_quality_records", {"records": "4", "counted": "1", "other_end": "1",
                                                           "copies": "1", "echoes": "1"})
    assert want in _lines(ctx).lines


def test_a_connection_only_netflow_saw_is_said_to_have_an_inferred_direction(ctx):
    _write(ctx, [replace(r, client_type="flowlink", state="snapshot", policy_decision="unknown", own_process=None)
                 for r in _connection()[2:3]])
    assert translate(Language.EN, "rpt_quality_records_ingested", {"counted": "1", "n": "1"}) in _lines(ctx).lines


def test_records_kept_before_the_upgrade_are_said_to_be_told_by_their_look(ctx):
    _write(ctx, [replace(r, client_type=None) for r in _connection()[:1]])
    assert translate(Language.EN, "rpt_quality_records_unsaid", {"n": "1"}) in _lines(ctx).lines


def _change(ctx, changed, settled):
    with ctx.flows().connect() as conn:
        conn.execute("INSERT INTO counting_change (version, changed_at, settled_at) VALUES ('6.18.0', ?, ?)",
                     (changed.isoformat(timespec="milliseconds"),
                      settled.isoformat(timespec="milliseconds") if settled else None))
        conn.commit()
        return counting_change(conn)


def test_a_period_after_the_change_says_nothing_of_it(ctx):
    _write(ctx, _connection())
    ch = _change(ctx, START - timedelta(days=30), START - timedelta(days=29))
    assert not any(line == method.changed_note(ch, Language.EN, UTC) for line in _lines(ctx).lines)


def test_a_period_whose_previous_began_before_the_change_says_when_the_rules_changed(ctx):
    _write(ctx, _connection())
    ch = _change(ctx, START - timedelta(days=2), START - timedelta(days=2) + timedelta(hours=1))
    assert method.changed_note(ch, Language.EN, UTC) in _lines(ctx).lines
    assert "2026-10-18 01:00" in method.changed_note(ch, Language.EN, UTC)


def test_days_still_judged_are_said_under_the_conclusion_and_kept_out_of_comparisons(ctx):
    _write(ctx, _connection())
    _change(ctx, START, None)
    with ctx.flows().connect() as conn:
        conn.execute("DELETE FROM echo_backlog")
        conn.execute("INSERT INTO echo_backlog (day, step) VALUES ('2026-10-16', 2), ('2026-10-21', 1)")
        conn.commit()
    caveats = _lines(ctx).caveats
    assert translate(Language.EN, "rpt_caveat_rejudging", {"version": "6.18.0", "n": "2"}) in caveats
    with ctx.flows().connect() as conn:
        ingest_state.add_coverage(conn, IngestSource.TRAFFIC, START - timedelta(days=7), END)
        conn.commit()
    prev = (START - timedelta(days=7), START)
    assert not generate.traffic_covered(ctx, *prev, now=NOW, flows=True)  # 2026-10-16 waits
    with ctx.flows().connect() as conn:
        conn.execute("DELETE FROM echo_backlog WHERE day = '2026-10-16'")
        conn.commit()
    assert generate.traffic_covered(ctx, *prev, now=NOW, flows=True)


def test_numbers_recorded_before_the_change_settled_are_not_compared():
    from illumio_ops.store.flowdb.echo import CountingChange
    at = datetime(2026, 12, 9, 2, tzinfo=UTC)
    ch = CountingChange("6.18.0", at, at + timedelta(hours=1))
    assert method.counted_before(ch, at + timedelta(minutes=30))
    assert not method.counted_before(ch, at + timedelta(hours=2))
    assert method.counted_before(CountingChange("6.18.0", at, None), at + timedelta(days=3))  # not settled yet
    assert not method.counted_before(None, at)  # a store counted by these rules from its first record


@pytest.mark.parametrize("changed_days_before", [None, 3, 30])
def test_lateral_posture_compares_no_detections_counted_the_old_way(ctx, changed_days_before):
    from illumio_ops.domain.values import ReportType
    from illumio_ops.services.reports.registry import BuildInput, ReportParams, specs
    _write(ctx, _connection())
    with ctx.flows().connect() as conn:
        ingest_state.add_coverage(conn, IngestSource.TRAFFIC, START - timedelta(days=7), END)
        conn.commit()
    if changed_days_before is not None:
        at = START - timedelta(days=changed_days_before)
        _change(ctx, at, at + timedelta(hours=1))
    doc = specs()[ReportType.LATERAL_POSTURE].build(BuildInput(
        ctx=ctx, params=ReportParams(report_type=ReportType.LATERAL_POSTURE), start=START, end=END,
        lang=Language.EN, tz=UTC, now=NOW, pce_label="pce"))
    previous = next(k for k in doc.kpis if k.key == "new_detections").previous
    assert previous == (None if changed_days_before == 3 else 0)  # 3 days before: inside the previous week


def _kpi_report(ctx, report_type, start, end, counting):
    from illumio_ops.services.reports import history
    from illumio_ops.store import reports as store
    with ctx.db() as conn:
        store.record_kpis(conn, report_type=report_type, pce_target=generate.pce_target(ctx.settings.current().pce),
                          match_json=history.match_key({}), period_start=start, period_end=end,
                          kpis=[{"key": "k", "value": 10}], at=end + timedelta(hours=1), complete=True,
                          counting=counting)


# "6.18.0": a report made before 6.19.3 counted findings over the internet and the old rules' detections; next to
# 6.19.3's counts its numbers read as an improvement that is not one; "6.19.3": one made before 6.19.6 counted the old
# pivot rule's chains
@pytest.mark.parametrize(("counting", "compared"), [(None, False), ("6.18.0", False), ("6.19.3", False),
                                                    ("6.19.6", False), ("6.22.0", True)])
def test_a_traffic_report_compares_only_with_numbers_counted_as_it_counts(ctx, counting, compared):
    """Clearing the collected data rebuilds the flow database, not the key numbers kept: the mark is on them."""
    from illumio_ops.domain.report import Kpi, ReportDocument
    from illumio_ops.domain.values import ReportType
    from illumio_ops.services.reports import history
    from illumio_ops.services.reports.registry import ReportParams
    from illumio_ops.store import reports as store
    _kpi_report(ctx, "traffic", START - timedelta(days=7), START, counting)
    doc = ReportDocument(report_type=ReportType.TRAFFIC, lang=Language.EN, title="t", period_start=START,
                         period_end=END, generated_at=NOW, pce_label="pce",
                         kpis=(Kpi(key="k", label="k", value=5, previous=None),), findings=(), data_quality=(),
                         sections=())
    row = store.ReportRow.__new__(store.ReportRow)
    for k, v in {"report_type": "traffic", "pce_target": generate.pce_target(ctx.settings.current().pce),
                 "params": {}, "period_start": START, "period_end": END}.items():
        object.__setattr__(row, k, v)
    out = history.with_stored_previous(ctx, doc, row, ReportParams(report_type=ReportType.TRAFFIC), tz=UTC)
    if not compared:
        assert out.kpis[0].previous is None
        assert any("does not compare with it" in line for line in out.data_quality)
    else:
        assert out.kpis[0].previous == 10


def test_a_report_of_no_traffic_compares_with_numbers_made_before(ctx):
    from illumio_ops.domain.values import ReportType
    from illumio_ops.services.reports import history
    from illumio_ops.services.reports.registry import ReportParams
    assert not history.reads_traffic(ctx, ReportParams(report_type=ReportType.VEN_STATUS))
    assert history.reads_traffic(ctx, ReportParams(report_type=ReportType.TRAFFIC))
    assert history.reads_traffic(ctx, ReportParams(report_type=ReportType.POLICY_USAGE))


def test_the_counting_is_recorded_with_the_key_numbers(ctx):
    _change(ctx, START - timedelta(days=2), START - timedelta(days=1))
    assert method.counting_of(ctx, START) == method.COUNTING
    assert method.counting_of(ctx, START - timedelta(days=7)) is None  # began before the store was judged again


def test_netflow_repeating_a_connection_only_it_saw_is_no_ven_record(ctx):
    netflow = [replace(r, client_type="flowlink", state="snapshot", policy_decision="unknown", own_process=None)
               for r in _connection()[2:3]]
    again = replace(netflow[0], direction=FlowDirection.INBOUND,  # the same connection from the server's side
                    first_detected=netflow[0].first_detected + timedelta(seconds=40),
                    last_detected=netflow[0].last_detected + timedelta(seconds=40))
    _write(ctx, [*netflow, again])
    want = translate(Language.EN, "rpt_quality_records", {"records": "2", "counted": "1", "other_end": "0",
                                                           "copies": "1", "echoes": "0"})
    assert want in _lines(ctx).lines


def _change_from(ctx, from_day):
    at = START - timedelta(days=60)
    with ctx.flows().connect() as conn:
        conn.execute("INSERT INTO counting_change (version, changed_at, settled_at, from_day) VALUES ('6.18.0', ?, ?, ?)",
                     (at.isoformat(timespec="milliseconds"), (at + timedelta(hours=1)).isoformat(timespec="milliseconds"),
                      from_day))
        ingest_state.add_coverage(conn, IngestSource.TRAFFIC, START - timedelta(days=30), END)
        conn.commit()


def test_a_period_before_the_first_day_judged_again_is_said_to_be_the_old_count(ctx):
    """Rollups and the new-connection log of days whose records were gone at the upgrade keep the old count."""
    _write(ctx, _connection())
    _change_from(ctx, "2026-10-17")
    rollups = generate.coverage_text(ctx, START - timedelta(days=7), END, Language.EN, now=NOW, tz=UTC)
    note = translate(Language.EN, "rpt_quality_old_days", {"version": "6.18.0", "date": "2026-10-17"})
    assert note in rollups.lines
    assert translate(Language.EN, "rpt_caveat_old_days", {"version": "6.18.0", "date": "2026-10-17"}) in rollups.caveats
    assert note not in _lines(ctx).lines  # a period from the first day on
    assert not generate.traffic_covered(ctx, START - timedelta(days=7), START, now=NOW)  # no previous period
    assert generate.traffic_covered(ctx, START - timedelta(days=3), START, now=NOW)


def test_a_record_in_none_of_the_parts_is_said(ctx):
    _write(ctx, _connection())
    with ctx.flows().connect() as conn:
        conn.execute("UPDATE flows SET echo = 1 WHERE is_primary = 1")
        conn.commit()
    assert translate(Language.EN, "rpt_quality_records_unaccounted", {"n": "1"}) in _lines(ctx).lines


def test_the_count_of_records_starts_where_the_kept_records_start(ctx):
    _write(ctx, _connection())
    long_ago = generate.coverage_text(ctx, NOW - timedelta(days=400), END, Language.EN, now=NOW, tz=UTC)
    floor = ctx.traffic_floor(ctx.settings.current().collection.retention.flow_days, NOW)
    assert translate(Language.EN, "rpt_quality_records_kept_from",
                     {"since": floor.strftime("%Y-%m-%d %H:%M")}) in long_ago.lines


def test_reports_made_from_traffic_records_compare_only_with_the_same_count(ctx):
    from illumio_ops.domain.values import ReportType
    from illumio_ops.services.reports import history
    from illumio_ops.services.reports.registry import ReportParams
    for t in (ReportType.SECURITY_RISK, ReportType.WEEKLY_OVERVIEW, ReportType.LATERAL_POSTURE):
        assert history.reads_traffic(ctx, ReportParams(report_type=t)), t
    assert not history.reads_traffic(ctx, ReportParams(report_type=ReportType.DETECTIONS))
    for t in (ReportType.AUDIT, ReportType.POLICY_DIFF, ReportType.VEN_STATUS):
        assert not history.reads_traffic(ctx, ReportParams(report_type=t)), t


def test_netflow_told_with_too_few_days_of_history_is_said(ctx):
    _write(ctx, _connection())  # one day of ports
    cov = _lines(ctx)
    assert translate(Language.EN, "rpt_caveat_short_history", {"n": "1"}) in cov.caveats
    with ctx.flows().connect() as conn:
        conn.executemany("INSERT OR IGNORE INTO port_days (dst_ip, port, proto, day) VALUES ('10.0.0.9', 80, 6, ?)",
                         [("2026-10-01",), ("2026-10-02",), ("2026-10-03",)])
        conn.commit()
    assert not any("traffic history" in c for c in _lines(ctx).caveats)  # four days


def test_a_store_of_ven_records_only_needs_no_history(ctx):
    _write(ctx, _connection()[:2])  # both VENs, no NetFlow
    assert not any("history" in c for c in _lines(ctx).caveats)


def test_the_counted_records_are_the_flows_the_reports_show(ctx):
    """A record that began in the period and lasted past its end is shown by the reports (domain/filter.to_sql), so it
    is counted in the accounting too: the two numbers a reader sees side by side are the same."""
    from illumio_ops.domain.filter import FilterSpec
    from illumio_ops.services.flowsource import flow_totals
    from illumio_ops.store.flowdb.echo import accounting

    inside, across, after = (replace(flow(src=f"h{i}", dst="db", port=445), client_type="server", state="closed")
                             for i in range(3))
    across = replace(across, first_detected=END - timedelta(minutes=1), last_detected=END + timedelta(minutes=4))
    after = replace(after, first_detected=END + timedelta(hours=1), last_detected=END + timedelta(hours=2))
    _write(ctx, [inside, across, after])
    shown = flow_totals(ctx, FilterSpec(start=START, end=END)).flows
    with ctx.flows().connect() as conn:
        counted = accounting(conn, START, END).counted
    assert (shown, counted) == (2, 2)


def _old_rules_detection(ctx, *, changed):
    """One high detection first seen in the period, made by the rules before a change at `changed`."""
    import json as _json

    from illumio_ops.store.flowdb import analysis
    from illumio_ops.store.flowdb.analysis import DetectionWrite
    with ctx.flows().connect() as conn:
        ingest_state.add_coverage(conn, IngestSource.TRAFFIC, START - timedelta(days=7), END)
        analysis.upsert_detections(conn, [DetectionWrite(
            detector="auth_to_non_dc", fingerprint="authdst|w1|ip:47.93.146.247|88", subject_key="w1",
            severity="high", first_seen=START + timedelta(days=1), last_seen=START + timedelta(days=1, minutes=5),
            critical_asset=False, summary_json=_json.dumps({"target": "47.93.146.247", "port": 88}),
            segment_json="{}", confidence_json="{}")], dedup={"auth_to_non_dc": timedelta(hours=1)}, late=False, at=START + timedelta(days=1, hours=1))
        conn.commit()
    _change(ctx, changed, changed + timedelta(hours=1))


@pytest.mark.parametrize("report_type", ["lateral_posture"])
def test_a_period_whose_detections_the_old_rules_made_shows_no_count_and_says_why(ctx, report_type):
    """6.19.3: the old rules' detections are left out; a count of 0 would read "nothing found" (lab .106: the lateral
    report's most serious finding was a gateway's port 88 to a cloud server, which the 6.18.0 rules do not detect)."""
    from illumio_ops.domain.values import ReportType
    from illumio_ops.services.reports.registry import BuildInput, ReportParams, specs
    changed = END + timedelta(hours=2)
    _old_rules_detection(ctx, changed=changed)
    rt = ReportType(report_type)
    doc = specs()[rt].build(BuildInput(ctx=ctx, params=ReportParams(report_type=rt), start=START, end=END,
                                       lang=Language.EN, tz=UTC, now=NOW, pce_label="pce"))
    kpi = next(k for k in doc.kpis if k.key == "new_detections")
    when = changed.strftime("%Y-%m-%d %H:%M")
    assert kpi.value is None
    assert kpi.note == translate(Language.EN, "rpt_kpi_set_aside_all", {"date": when})
    said = translate(Language.EN, "rpt_det_set_aside", {"n": "1", "version": "6.18.0", "date": when})
    assert said in str(doc.model_dump())
    assert "47.93.146.247" not in str(doc.model_dump())


@pytest.mark.parametrize("report_type", ["lateral_posture"])
def test_the_chains_the_old_pivot_rule_made_are_left_out_and_said_apart(ctx, report_type):
    """6.19.6: lab .106 had a high pivot chain of two standing connections found every day; the new rule needs a new
    leg. The old rule's chains are left out of the count and the list, and the note says which change and why."""
    import json as _json

    from illumio_ops.domain.values import ReportType
    from illumio_ops.services.reports.registry import BuildInput, ReportParams, specs
    from illumio_ops.store.flowdb import analysis
    from illumio_ops.store.flowdb.analysis import DetectionWrite
    changed = END + timedelta(hours=2)
    with ctx.flows().connect() as conn:
        ingest_state.add_coverage(conn, IngestSource.TRAFFIC, START - timedelta(days=7), END)
        analysis.upsert_detections(conn, [DetectionWrite(
            detector="pivot_chain", fingerprint="chain|w1|ftp|api", subject_key="w1", severity="high",
            first_seen=START + timedelta(days=1), last_seen=START + timedelta(days=1, minutes=5), critical_asset=True,
            summary_json=_json.dumps({"via": "ftp-standing", "target": "api-standing", "ports": [445, 22],
                                      "chains_through_pivot": 1}),
            segment_json="{}", confidence_json="{}")], dedup={"pivot_chain": timedelta(days=1)}, late=False,
            at=START + timedelta(days=1, hours=1))
        # the focus list the hourly analysis made before the upgrade still ranks the old chain
        analysis.write_result(conn, "focus", params={}, result={"computed_at": END.isoformat(), "items": [],
                                                                 "sources_status": {}}, at=END)
        conn.execute("INSERT INTO detector_change (detector, version, changed_at) VALUES ('pivot_chain', '6.19.6', ?)",
                     (changed.isoformat(timespec="milliseconds"),))
        conn.commit()
    rt = ReportType(report_type)
    doc = specs()[rt].build(BuildInput(ctx=ctx, params=ReportParams(report_type=rt), start=START, end=END,
                                       lang=Language.ZH_TW, tz=UTC, now=NOW, pce_label="pce"))
    kpi = next(k for k in doc.kpis if k.key == "new_detections")
    when = changed.strftime("%Y-%m-%d %H:%M")
    assert kpi.value is None and kpi.note == translate(Language.ZH_TW, "rpt_kpi_set_aside_all", {"date": when})
    said = translate(Language.ZH_TW, "rpt_det_set_aside_detector", {
        "n": "1", "kind": translate(Language.ZH_TW, "detector_name_pivot_chain"), "version": "6.19.6", "date": when,
        "why": translate(Language.ZH_TW, "rpt_det_changed_pivot_chain")})
    text = str(doc.model_dump())
    assert said in text and "6.18.0" not in text
    assert "ftp-standing" not in text
    if rt is ReportType.LATERAL_POSTURE:  # said as not made yet until the hourly analysis makes it again
        assert translate(Language.ZH_TW, "rpt_analysis_focus") in doc.findings_pending


def test_every_detector_a_migration_marks_changed_has_its_sentence():
    """A migration that marks a detector changed (detector_change) without a sentence for it in DETECTOR_CHANGE_KEYS
    would fail every report of a period holding that detector's old detections."""
    import re
    from pathlib import Path

    from illumio_ops.domain.values import DetectorKind
    from illumio_ops.store import flowdb

    sql = "\n".join(p.read_text() for p in Path(flowdb.__file__).parent.joinpath("migrations").glob("*.sql"))
    marked = set(re.findall(r"INSERT INTO detector_change[^;]*?SELECT\s+'([a-z_]+)'", sql))
    assert marked == {"pivot_chain"}
    assert {DetectorKind(k) for k in marked} <= set(method.DETECTOR_CHANGE_KEYS)
    for k in method.DETECTOR_CHANGE_KEYS.values():
        assert translate(Language.ZH_TW, k) != k and translate(Language.EN, k) != k
