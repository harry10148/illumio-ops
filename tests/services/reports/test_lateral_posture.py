"""The lateral movement posture report (P5a Task 3, spec §6.5.5 flagship)."""
import json
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from illumio_ops.domain.conclusion import incomplete
from illumio_ops.domain.flows import normalize_flow
from illumio_ops.domain.report import BarBlock, TableBlock, TextBlock
from illumio_ops.domain.values import DataOrigin, Language, ReportType
from illumio_ops.services.reports import lateral_posture as lateral_module
from illumio_ops.services.reports.lateral_posture import build_lateral_posture
from illumio_ops.services.reports.registry import BuildInput, ReportParams
from illumio_ops.store.flowdb import analysis, workloads
from illumio_ops.store.flowdb.analysis import DetectionWrite
from illumio_ops.store.flowdb.flows import rebuild_rollup, upsert_flows
from tests.services.collect.conftest import configured_ctx, raw_flow

NOW = datetime(2026, 10, 27, 1, 0, tzinfo=UTC)
START, END = datetime(2026, 10, 20, tzinfo=UTC), datetime(2026, 10, 27, tzinfo=UTC)
A, B, DB = "/orgs/1/workloads/a", "/orgs/1/workloads/b", "/orgs/1/workloads/db"


def _inp(ctx, lang=Language.EN, *, install=None):
    return BuildInput(ctx=ctx, params=ReportParams(report_type=ReportType.LATERAL_POSTURE), start=START, end=END,
                      lang=lang, tz=UTC, now=NOW, pce_label="pce", install=install)


def _hosts(ctx):
    with ctx.flows().connect() as conn:
        workloads.replace_inventory(conn, [workloads.WorkloadRow(
            href=h, hostname=name, name=None, managed=1, enforcement_mode="selective", visibility_level=None,
            os_id=None, ven_version=None, ven_href=None, label_set=None, online=1, risk_exposure=None,
            risk_percent=None, risk_updated_at=None, fetched_at="x") for h, name in
            ((A, "app-01"), (B, "bak-01"), (DB, "fin-db-01"))])


def _exposure(ctx, *, at=NOW - timedelta(minutes=30), assets=True):
    result = {
        "computed_at": at.isoformat(), "observation_from": (at - timedelta(days=30)).isoformat(),
        "observation_to": at.isoformat(), "hops": 3, "nodes": 3, "edges_now": 2, "edges_enforced": 1,
        "unknown_edges": 1,
        "hosts": [{"key": A, "reach_now": 2, "reach_enforced": 0, "pivot_now": False, "pivot_enforced": False},
                  {"key": B, "reach_now": 1, "reach_enforced": 1, "pivot_now": True, "pivot_enforced": False}],
        "assets": [{"key": DB, "sources_now": 2, "sources_enforced": 1, "paths": [[A, B, DB]],
                    "cuts": [{"kind": "edge", "src": B, "dst": DB, "ports": [[3389, 6]], "before": 2, "after": 0}]}]
        if assets else [],
        "cross_env": [{"src": A, "dst": DB, "src_env": "Dev", "dst_env": "Prod", "ports": [[22, 6]],
                       "state": "allowed"}],
        "cross_env_total": 3, "footholds": [], "limits_hit": []}
    with ctx.flows().connect() as conn:
        analysis.write_result(conn, "exposure", params={}, result=result, at=at)
        conn.commit()


def _snapshot(ctx, day, **metrics):
    base = {"assets_reachable_now": 1, "pivots_now": 1, "cross_env_edges": 3, "edges_now": 2,
            "graph_counted": "6.19.4"}
    with ctx.flows().connect() as conn:
        analysis.write_lateral_snapshot(conn, day, base | metrics)
        conn.commit()


def _detection(ctx, detector, first, *, severity="medium", subject=A, summary=None):
    with ctx.flows().connect() as conn:
        analysis.upsert_detections(conn, [DetectionWrite(
            detector=detector, fingerprint=f"{detector}|{subject}|{first}", subject_key=subject, severity=severity,
            first_seen=first, last_seen=first + timedelta(minutes=5), critical_asset=False,
            summary_json=json.dumps(summary or {"targets": 11, "window_minutes": 60}), segment_json="{}",
            confidence_json="{}")], dedup={detector: timedelta(minutes=1)}, late=False, at=first)


@pytest.fixture
def ctx(tmp_path):
    c = configured_ctx(tmp_path)
    c.settings.update(c.settings.current().revision,
                      lambda d: d["lateral"].update(critical_assets=[{"key": "app", "value": "Finance"}]))
    _hosts(c)
    return c


@pytest.fixture(autouse=True)
def use_kept_traffic(monkeypatch):
    """Existing builder tests exercise report content; dedicated tests below exercise the pull path."""
    monkeypatch.setattr(lateral_module, "keeps_traffic", lambda *_args, **_kwargs: True)


def _section(doc, sid):
    return next(s for s in doc.sections if s.id == sid)


def _texts(doc):
    out = [doc.title, *doc.data_quality, *(k.note or "" for k in doc.kpis)]
    for s in doc.sections:
        out += [s.title, s.intro]
        for b in s.blocks:
            if isinstance(b, TableBlock):
                out += [b.empty_text, b.limit_note or ""] + [str(c) for r in b.rows for c in r]
            elif isinstance(b, TextBlock):
                out += list(b.paragraphs)
            elif isinstance(b, BarBlock):
                out.append(b.empty_text)
    return "\n".join(out)


def test_kpis_are_the_latest_analysis_compared_with_the_stored_previous(ctx):
    _exposure(ctx)
    _snapshot(ctx, "2026-10-26", assets_reachable_now=2, pivots_now=4, cross_env_edges=5)
    _snapshot(ctx, "2026-10-19", assets_reachable_now=1, pivots_now=1, cross_env_edges=5)
    _detection(ctx, "fanout", datetime(2026, 10, 21, tzinfo=UTC))
    _detection(ctx, "fanout", datetime(2026, 10, 22, tzinfo=UTC), subject=B)
    _detection(ctx, "fanout", datetime(2026, 10, 15, tzinfo=UTC), subject=B)  # previous period
    from illumio_ops.domain.values import IngestSource
    from illumio_ops.store.flowdb import ingest_state
    with ctx.flows().connect() as conn:
        ingest_state.add_coverage(conn, IngestSource.TRAFFIC, START - (END - START), END)
    doc = build_lateral_posture(_inp(ctx))
    k = {x.key: x for x in doc.kpis}
    assert len(doc.kpis) == 8
    # the latest analysis, as the sections below (1 asset reached, 1 pivot, 3 pairs); the period's last snapshot
    # (2, 4, 5) is not shown, the previous one (10-19) is compared
    assert (k["assets_reachable"].value, k["assets_reachable"].previous) == (1, 1)
    assert (k["pivots"].value, k["pivots"].previous) == (1, 1)
    assert k["assets_reachable"].note.endswith("were stored for 2026-10-19 (UTC).")
    assert k["pivots"].note is None and k["cross_env"].note is None  # the same note, said once
    assert (k["new_detections"].value, k["new_detections"].previous) == (2, 1)
    assert (k["cross_env"].value, k["cross_env"].previous) == (3, 5)


def test_merged_sections_and_kpis_are_in_the_requested_order(ctx):
    _exposure(ctx)
    _detection(ctx, "fanout", datetime(2026, 10, 21, tzinfo=UTC), severity="high")
    doc = build_lateral_posture(_inp(ctx))
    section_order = (
        "exposure", "assets", "reach", "detection_list",
        "alert_history", "failed_deliveries", "how", "data_limits", "cross_env", "initiators", "directory", "visibility",
    )
    present = [section.id for section in doc.sections]
    assert len(present) == len(set(present))
    assert [section for section in section_order if section in present] == present
    assert [k.key for k in doc.kpis] == [
        "assets_reachable", "pivots", "cross_env", "new_detections", "high_critical_detections",
        "detection_alerts", "failed_deliveries", "known_alerts",
    ]


def test_kept_traffic_does_not_pull_and_detections_are_read_from_install(ctx, monkeypatch):
    from illumio_ops.services.reports.registry import specs
    spec = specs()[ReportType.LATERAL_POSTURE]
    assert spec.own_traffic and not spec.needs_traffic and spec.retention is None and spec.max_lookback is None
    _exposure(ctx)
    _detection(ctx, "fanout", datetime(2026, 10, 21, tzinfo=UTC), severity="high")

    def no_pull(*_args, **_kwargs):
        raise AssertionError("kept traffic must not be pulled")

    monkeypatch.setattr(lateral_module, "pull_period", no_pull)
    doc = build_lateral_posture(_inp(ctx))
    kpis = {k.key: k for k in doc.kpis}
    assert kpis["new_detections"].value == 1
    assert kpis["high_critical_detections"].value == 1
    assert _section(doc, "detection_list").blocks


def test_outside_kept_traffic_pulls_for_exposure_but_reads_detections_from_install(ctx, tmp_path, monkeypatch):
    from illumio_ops.services.ondemand import OnDemandResult

    pulled = configured_ctx(tmp_path / "pulled", mode="full")
    pulled.settings.update(pulled.settings.current().revision,
                           lambda d: d["lateral"].update(critical_assets=[{"key": "app", "value": "Finance"}]))
    _hosts(pulled)
    _exposure(pulled)
    _detection(ctx, "fanout", datetime(2026, 10, 21, tzinfo=UTC), severity="high")
    result = OnDemandResult(ctx=pulled, rows=10, windows=1, truncated=[], earliest=START - timedelta(days=2),
                            capped_total=False, unread_from=None)
    calls = []

    @contextmanager
    def pull(_base, *, start, end, now, about=None):
        calls.append((start, end, now))
        yield result

    prepared = []
    monkeypatch.setattr(lateral_module, "keeps_traffic", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(lateral_module, "pull_period", pull)
    monkeypatch.setattr(lateral_module, "_prepare_exposure", lambda c, now: prepared.append((c, now)))
    doc = build_lateral_posture(_inp(ctx))
    kpis = {k.key: k for k in doc.kpis}
    assert len(calls) == 1 and calls[0][0] < START and calls[0][1] == END
    assert prepared == [(pulled, END)]  # as of the period's end: the pulled traffic ends there
    assert kpis["new_detections"].value == 1
    assert kpis["pivots"].value == 1
    assert "queried from the PCE" in " ".join(doc.data_quality)


def test_failed_traffic_pull_keeps_detections_and_marks_exposure_unavailable(ctx, monkeypatch):
    from illumio_ops.services.ondemand import OnDemandFailed

    _detection(ctx, "fanout", datetime(2026, 10, 21, tzinfo=UTC), severity="high")
    _focus(ctx, [{"kind": "pivot_host", "severity": "high", "title_key": "focus_title_pivot_host",
                  "why_key": "focus_why_pivot", "params": {"host": B}}], "ok")
    monkeypatch.setattr(lateral_module, "keeps_traffic", lambda *_args, **_kwargs: False)

    @contextmanager
    def failed(*_args, **_kwargs):
        raise OnDemandFailed("offline")
        yield  # pragma: no cover

    monkeypatch.setattr(lateral_module, "pull_period", failed)
    doc = build_lateral_posture(_inp(ctx))
    kpis = {k.key: k for k in doc.kpis}
    assert kpis["new_detections"].value == 1 and kpis["high_critical_detections"].value == 1
    for key in ("assets_reachable", "pivots", "cross_env"):
        assert kpis[key].value is None and "query to the PCE failed" in kpis[key].note
    # one chapter says why and names the chapters left out; the reason is not repeated under each of them
    ids = [s.id for s in doc.sections]
    assert not {"assets", "reach", "pivots", "cross_env", "initiators", "directory"} & set(ids)
    sec = _section(doc, "exposure")
    assert len(sec.blocks) == 1 and isinstance(sec.blocks[0], TextBlock)
    assert "query to the PCE failed" in sec.blocks[0].paragraphs[0]
    assert "“Hosts that reach the most”" in sec.blocks[0].paragraphs[1]
    assert _section(doc, "detection_list").blocks
    assert not doc.findings


@pytest.mark.parametrize(("state", "reason"), [
    ("capped", "reading stopped at 1,000,000 rows before it reached this period"),
    ("empty", "the PCE returned no flow for this period"),
])
def test_capped_or_empty_pull_does_not_stop_the_detections_report(ctx, tmp_path, monkeypatch, state, reason):
    from illumio_ops.services.ondemand import OnDemandResult

    pulled = configured_ctx(tmp_path / state, mode="full")
    _hosts(pulled)
    _detection(ctx, "fanout", datetime(2026, 10, 21, tzinfo=UTC), severity="high")
    result = OnDemandResult(ctx=pulled, rows=1_000_000, windows=1, truncated=[],
                            earliest=START - timedelta(days=2) if state == "capped" else None,
                            capped_total=state == "capped", unread_from=START - timedelta(hours=1)
                            if state == "capped" else None)

    @contextmanager
    def pull(*_args, **_kwargs):
        yield result

    monkeypatch.setattr(lateral_module, "keeps_traffic", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(lateral_module, "pull_period", pull)
    monkeypatch.setattr(lateral_module, "_prepare_exposure", lambda *_args, **_kwargs: None)
    doc = build_lateral_posture(_inp(ctx))
    assert {k.key: k.value for k in doc.kpis}["new_detections"] == 1
    assert reason in _section(doc, "exposure").blocks[0].paragraphs[0]
    assert _section(doc, "detection_list").blocks


def test_lightweight_mode_says_once_that_detectors_did_not_run(ctx, tmp_path, monkeypatch):
    from illumio_ops.services.ondemand import OnDemandResult

    ctx.settings.update(ctx.settings.current().revision, lambda d: d["collection"].update(mode="lightweight"))
    pulled = configured_ctx(tmp_path / "pulled-light", mode="full")
    pulled.settings.update(pulled.settings.current().revision,
                           lambda d: d["lateral"].update(critical_assets=[{"key": "app", "value": "Finance"}]))
    _hosts(pulled)
    _exposure(pulled)
    result = OnDemandResult(ctx=pulled, rows=1, windows=1, truncated=[], earliest=START - timedelta(days=1),
                            capped_total=False, unread_from=None)

    @contextmanager
    def pull(*_args, **_kwargs):
        yield result

    monkeypatch.setattr(lateral_module, "keeps_traffic", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(lateral_module, "pull_period", pull)
    monkeypatch.setattr(lateral_module, "_prepare_exposure", lambda *_args, **_kwargs: None)
    doc = build_lateral_posture(_inp(ctx))
    no_detector = [s for s in (*doc.caveats, *doc.data_quality)
                   if "no detection of suspicious spreading ran" in s]
    assert len(no_detector) == 1
    assert not {"detection_list", "how"} & {s.id for s in doc.sections}
    # nor a "no data" number for them (6.20.0, .135: the third lead cell)
    assert not {"new_detections", "high_critical_detections"} & {k.key for k in doc.kpis}
    from illumio_ops.domain.conclusion import conclusion
    from illumio_ops.i18n import translate
    sentence = conclusion(doc, lambda key, params: translate(doc.lang, key, params))
    assert sentence.startswith("Critical assets reachable:") and "New detections" not in sentence


def test_old_detection_period_has_one_retention_note(ctx):
    ctx.settings.update(ctx.settings.current().revision,
                        lambda d: d["collection"]["retention"].update(event_days=7))
    retention = ctx.settings.current().collection.retention.event_days
    old = replace(_inp(ctx), now=END + timedelta(days=retention + 1))
    doc = build_lateral_posture(old)
    notes = [q for q in doc.data_quality if "Detection records are kept" in q]
    assert len(notes) == 1 and str(retention) in notes[0]
    assert "data_limits" not in {s.id for s in doc.sections}  # the limits are said once, among the data notes


def test_graph_numbers_counted_another_way_are_neither_shown_nor_compared(ctx):
    """6.19.3 acceptance, .106: the first page said 8 pivots from 12-08's snapshot, counted the old way; the table
    below it, read from the latest analysis, said 5."""
    _exposure(ctx)  # one pivot now
    _snapshot(ctx, "2026-10-26", assets_reachable_now=2, pivots_now=4, cross_env_edges=5,
              graph_counted="6.19.3")  # counted with the internet in it
    _snapshot(ctx, "2026-10-19", assets_reachable_now=1, pivots_now=1, cross_env_edges=5, graph_counted=None)
    k = {x.key: x for x in build_lateral_posture(_inp(ctx)).kpis}
    assert (k["pivots"].value, k["pivots"].previous) == (1, None)
    note = k["assets_reachable"].note  # said once, under the first of the numbers it is about
    assert "counted before 6.19.4" in note and "not compared" in note and k["pivots"].note is None
    assert k["assets_reachable"].previous is None  # the graph's other numbers alike
    assert (k["cross_env"].value, k["cross_env"].previous) == (3, 5)  # does not depend on the graph's counting


def test_a_key_number_is_the_one_its_section_shows(ctx):
    """6.19.4 reader test, .106: 12 cross-environment pairs on the first page from the period's last snapshot, 13 in
    the table and the finding from the latest analysis; the note saying both was read past. Whenever there is an
    analysis, the key number is the section's."""
    _exposure(ctx)  # 1 pivot, 3 cross-environment pairs now
    _snapshot(ctx, "2026-10-26", pivots_now=4, cross_env_edges=2)  # the period's last day: other numbers
    doc = build_lateral_posture(_inp(ctx, lang=Language.ZH_TW))
    k = {x.key: x for x in doc.kpis}
    cross = next(b for b in _section(doc, "cross_env").blocks if isinstance(b, TableBlock))
    pivots = next(b for b in _section(doc, "reach").blocks if isinstance(b, TableBlock))
    assert k["cross_env"].value == cross.total_rows == 3
    assert k["pivots"].value == sum(1 for r in pivots.rows if r[1] in ("是（Full 後仍是）", "是（Full 後不是）")) == 1  # pivots now


def test_the_daily_chart_leaves_out_days_counted_another_way(ctx):
    _exposure(ctx)
    _snapshot(ctx, "2026-10-21", edges_now=40, graph_counted="6.19.3")  # the internet in it
    _snapshot(ctx, "2026-10-26", edges_now=2)
    section = _section(build_lateral_posture(_inp(ctx)), "exposure")
    [bars] = [x for x in section.blocks if isinstance(x, BarBlock)]
    assert bars.points == (("10-21", None), ("10-26", 2))
    assert "days stored before 6.19.4 were counted another way" in section.intro
    _snapshot(ctx, "2026-10-26", edges_now=2, graph_counted=None)
    section = _section(build_lateral_posture(_inp(ctx)), "exposure")
    [bars] = [x for x in section.blocks if isinstance(x, BarBlock)]
    assert bars.points == () and bars.empty_text.startswith("This period's daily numbers were stored before 6.19.4")


def test_reach_includes_hosts_that_only_become_pivots_in_full(ctx):
    _exposure(ctx)
    hosts = [
        {"key": A, "reach_now": 5, "pivot_now": True, "pivot_enforced": True},
        {"key": B, "reach_now": 3, "pivot_now": True, "pivot_enforced": False},
        {"key": DB, "reach_now": 3, "pivot_now": False, "pivot_enforced": True},
    ]
    with ctx.flows().connect() as conn:
        result = json.loads(analysis.read_result(conn, "exposure")["result_json"])
        result["hosts"] = hosts
        analysis.write_result(conn, "exposure", params={}, result=result, at=NOW)
        conn.commit()
    section = _section(build_lateral_posture(_inp(ctx)), "reach")
    table = next(block for block in section.blocks if isinstance(block, TableBlock))
    assert [row[0] for row in table.rows] == ["app-01", "bak-01", "fin-db-01"]
    assert [row[1] for row in table.rows] == ["Yes (also in Full)", "Yes (not once in Full)", "Yes (only once all are in Full)"]
    assert table.total_rows == len(table.rows) == 3
    assert table.columns[1].label == "Pivot"
    assert "Pivots now: 2; once all are in Full (estimate): 2" in section.intro  # the rows add up to both numbers


def test_pivot_ip_row_shows_unique_inventory_workload_without_changing_its_key(ctx):
    address = "192.168.20.30"
    with ctx.flows().connect() as conn:
        workloads.replace_inventory(conn, [workloads.WorkloadRow(
            href=A, hostname="TP-PC", name=None, managed=1, enforcement_mode="selective", visibility_level=None,
            os_id=None, ven_version=None, ven_href=None, label_set=None, online=1, risk_exposure=None,
            risk_percent=None, risk_updated_at=None, fetched_at="x", addresses_json=json.dumps([address]))])
        conn.commit()
    _exposure(ctx)
    with ctx.flows().connect() as conn:
        result = json.loads(analysis.read_result(conn, "exposure")["result_json"])
        result["hosts"][0].update(pivot_now=True, pivot_enforced=True)
        result["hosts"].append({"key": f"ip:{address}", "reach_now": 4, "reach_enforced": 2,
                                "pivot_now": True, "pivot_enforced": False})
        analysis.write_result(conn, "exposure", params={}, result=result, at=NOW)
        conn.commit()
    table = next(b for b in _section(build_lateral_posture(_inp(ctx)), "reach").blocks if isinstance(b, TableBlock))
    by_name = {r[0]: r for r in table.rows}
    assert "TP-PC" in by_name
    shown = f"{address} (now TP-PC)"
    assert shown in by_name
    assert table.host_keys["host"][table.rows.index(by_name[shown])] == f"ip:{address}"


def test_previous_none_without_snapshot(ctx):
    _exposure(ctx)
    _snapshot(ctx, "2026-10-26")
    doc = build_lateral_posture(_inp(ctx))
    k = {x.key: x for x in doc.kpis}
    assert k["pivots"].previous is None and k["assets_reachable"].previous is None


def test_without_a_previous_the_numbers_still_say_when_they_are_of(ctx):
    """6.19.5 preview, .106: 5 pivots under a period of 12-02 to 12-08, from the analysis of 12-10."""
    _exposure(ctx)
    doc = build_lateral_posture(_inp(ctx))
    k = {x.key: x for x in doc.kpis}
    assert k["pivots"].value == 1 and k["pivots"].previous is None
    note = k["assets_reachable"].note  # once, naming the numbers it is about (one under the first read as its own)
    # printed after the first number's name ("Critical assets reachable: like Pivot hosts, …"): the others named
    assert note.startswith("like Pivot hosts, Cross-environment") and "the latest analysis (" in note
    assert k["pivots"].note is None


def test_no_critical_assets_says_so(tmp_path):
    c = configured_ctx(tmp_path)
    _hosts(c)
    _exposure(c, assets=False)
    doc = build_lateral_posture(_inp(c))
    # The detections table keeps its full column set; it is independent of the lateral exposure critical-asset KPI.
    assert "assets_reachable" not in {x.key for x in doc.kpis}
    assert "assets" not in {s.id for s in doc.sections}
    detail = [b for b in _section(doc, "detection_list").blocks if isinstance(b, TableBlock)][1]
    assert "critical" in {c.key for c in detail.columns}
    notes = [q for q in doc.data_quality if "critical asset" in q.lower()]
    assert len(notes) == 1 and "Lateral movement settings" in notes[0]
    assert not incomplete(doc)


def test_admin_groups_unset_or_stale_is_said(tmp_path):
    c = configured_ctx(tmp_path)
    _hosts(c)
    doc = build_lateral_posture(_inp(c))
    assert sum("admin group" in q.lower() for q in doc.data_quality) == 1
    c.settings.update(c.settings.current().revision,
                      lambda d: d["lateral"].update(admin_groups=[{"key": "role", "value": "NoSuchLabel"}]))
    stale = [q for q in build_lateral_posture(_inp(c)).data_quality if "admin group" in q.lower()]
    assert len(stale) == 1 and "role=NoSuchLabel" in stale[0]


def test_cut_sentence_names_hosts_and_numbers(ctx):
    _exposure(ctx)
    text = _texts(build_lateral_posture(_inp(ctx)))
    assert "bak-01" in text and "fin-db-01" in text and "3389/TCP" in text
    assert "from 2 to 0" in text


def test_cross_env_limit_disclosed(ctx):
    _exposure(ctx)
    t = next(b for b in _section(build_lateral_posture(_inp(ctx)), "cross_env").blocks if isinstance(b, TableBlock))
    assert t.total_rows == 3 and len(t.rows) == 1 and t.limit_note


def test_no_exposure_result_yet(ctx):
    """6.6.0: before the first exposure computation the sections and numbers that come from it are not there (they
    were five panels reading "not been computed"); one data note says so, and the sentence is still a sentence."""
    doc = build_lateral_posture(_inp(ctx))
    assert {s.id for s in doc.sections} == {"detection_list", "how", "alert_history",
                                           "failed_deliveries", "initiators", "directory"}
    assert {k.key for k in doc.kpis} == {"new_detections", "high_critical_detections", "detection_alerts",
                                         "failed_deliveries", "known_alerts"}
    assert sum("not been computed" in q for q in doc.data_quality) == 2
    assert not incomplete(doc)
    assert doc.findings_pending == ("exposure analysis", "focus list")


def test_missing_focus_analysis_is_named_when_exposure_exists(ctx):
    _exposure(ctx)
    doc = build_lateral_posture(_inp(ctx))
    assert doc.findings_pending == ("focus list",)
    assert any("The focus list has not been computed" in q for q in doc.data_quality)


def test_stale_exposure_in_data_quality(ctx):
    _exposure(ctx, at=NOW - timedelta(hours=5))
    assert any("hours" in q or "stale" in q.lower() for q in build_lateral_posture(_inp(ctx)).data_quality)


def test_detections_section_counts_and_lists(ctx):
    _exposure(ctx)
    _detection(ctx, "fanout", datetime(2026, 10, 21, tzinfo=UTC), severity="high")
    _detection(ctx, "auth_to_non_dc", datetime(2026, 10, 23, tzinfo=UTC),
               summary={"target": "game", "port": 88, "decision": "allowed"})
    doc = build_lateral_posture(_inp(ctx))
    by_detector = [b for b in _section(doc, "detection_list").blocks if isinstance(b, TableBlock)][2]
    detail = [b for b in _section(doc, "detection_list").blocks if isinstance(b, TableBlock)][1]
    assert {r[0]: r[1] for r in by_detector.rows if r[1]} == {
        "Fan-out on management ports": 1, "Sign-in port traffic to a host not listed as a directory server": 1}
    assert detail.total_rows == 2 and detail.rows[0][1].startswith("Fan-out on management ports:")  # detector and detail share one column


def test_findings_say_how_they_were_chosen_beside_the_detections_counted(ctx):
    """6.19.1: 5 findings beside 388 new detections read as a contradiction. A sentence under the findings heading
    says they are the first focus-list items and how many detections, how many high or critical, the period has; the
    unknown host pairs stand in the exposure section's intro, beside the table they change, not in the data notes."""
    _exposure(ctx)
    _detection(ctx, "fanout", datetime(2026, 10, 21, tzinfo=UTC), severity="high")
    _detection(ctx, "auth_to_non_dc", datetime(2026, 10, 23, tzinfo=UTC),
               summary={"target": "game", "port": 88, "decision": "allowed"})
    doc = build_lateral_posture(_inp(ctx))
    assert "The period has 2 new detections, 1 of them high or critical" in doc.findings_note
    assert "at most 5 items" in doc.findings_note and "not every detection of the period" in doc.findings_note
    assert "1 host pair" in _section(doc, "exposure").intro
    assert not any("host pairs" in q for q in doc.data_quality)
    from illumio_ops.services.reports.finish import finish
    from illumio_ops.services.reports.render_html import render_html
    html = render_html(finish(doc), tz=UTC)
    note = html.split('data-role="findings-note">', 1)[1].split("</p>", 1)[0]
    assert "2 new detections" in note and html.index('data-role="findings-note"') > html.index('data-role="findings"')


def test_detection_mode_note_uses_install_settings_even_for_on_demand_context(ctx):
    from illumio_ops.domain.conclusion import conclusion
    from illumio_ops.i18n import translate
    from illumio_ops.services.reports.render_html import to_do

    ctx.settings.update(ctx.settings.current().revision,
                        lambda d: d["collection"].update(mode="lightweight"))
    throwaway = replace(ctx, ondemand=True)
    doc = build_lateral_posture(_inp(throwaway, install=ctx))
    assert "detection_list" not in {s.id for s in doc.sections}  # the install's mode: never measured, not listed
    assert not any(k.key == "new_detections" for k in doc.kpis)
    assert not any("keeps no traffic between collections" in line for line in doc.data_quality)
    assert doc.findings_off == ()
    # said before the numbers, not only after the things to do (6.19.1 reader test, .135)
    assert doc.caveats[0].startswith("This install runs in lightweight mode, so no detection of suspicious spreading")
    assert "lateral movement detections" not in doc.findings_pending
    assert not to_do(doc).off
    directory = _section(doc, "directory")
    assert not any(isinstance(block, TableBlock) and block.title == "Directory detections" for block in directory.blocks)
    # the exposure is measured, the detections are not: the sentence leaves the detections out (no 0)
    # nothing measured: the sentence names what is missing in words (not "new_detections") and where to read why
    assert conclusion(doc, lambda key, params: translate(doc.lang, key, params)).startswith("Detection-category alerts:")

    ctx.settings.update(ctx.settings.current().revision,
                        lambda d: d["collection"].update(mode="alert"))
    _detection(ctx, "fanout", datetime(2026, 10, 21, tzinfo=UTC), severity="high")
    alert_doc = build_lateral_posture(_inp(ctx))
    alert_sec = _section(alert_doc, "detection_list")
    (none,) = [block for block in alert_sec.blocks if isinstance(block, TextBlock)]
    assert none.paragraphs[0].startswith("No detections for these kinds:")
    assert "keeps no traffic between collections" not in none.paragraphs[0]
    assert not any("keeps no traffic between collections" in line for line in alert_doc.data_quality)
    # no mode note; how many are high or critical, and that each is a sign to check (6.19.2)
    assert next(k for k in alert_doc.kpis if k.key == "new_detections").note == (
        "1 of them high or critical; each is a sign to check, not a confirmed intrusion.")


def test_findings_only_lateral_kinds_max_five(ctx):
    items = [{"kind": k, "fingerprint": f"f{i}", "severity": "high", "critical_asset": False, "confidence": "high",
              "title_key": "focus_title_pivot_host", "why_key": "focus_why_pivot", "params": {"host": f"h{i}"},
              "action": {"target": "host"}, "score": 9 - i, "first_seen": NOW.isoformat(), "new_this_week": True,
              "weeks_persisting": 0}
             for i, k in enumerate(["tamper", "pivot_host", "pivot_host", "detection", "exposure_asset", "cross_env",
                                    "pivot_host", "visibility"])]
    with ctx.flows().connect() as conn:
        analysis.write_result(conn, "focus", params={}, result={"items": items}, at=NOW)
        conn.commit()
    doc = build_lateral_posture(_inp(ctx))
    assert len(doc.findings) == 5
    assert next(f.title for f in doc.findings) == "h1 is a pivot: some management-port paths have no other way than through it"
    assert all(f.action for f in doc.findings)
    # the five findings in order: pivot, pivot, detection, exposure asset, cross-environment
    assert [f.action_code for f in doc.findings] == ["lat_pivot_host", "lat_pivot_host", "lat_detection",
                                                     "lat_exposure_asset", "lat_cross_env"]
    assert all(f.action_short and f.what == "" for f in doc.findings)  # their "why" is a reason: no fact to move
    from illumio_ops.domain.actions import group_actions
    assert [len(a.findings) for a in group_actions(doc.findings)] == [2, 1, 1, 1]


def _dir_flow(i, port, *, day, dst=DB):
    first = day + timedelta(hours=1)
    r = normalize_flow(raw_flow(i, first, first + timedelta(minutes=5), port=port))
    return replace(r, dst_href=dst, dst_ip="10.0.9.9")


def test_directory_section_marks_inferred_and_declared(ctx):
    ctx.settings.update(ctx.settings.current().revision,
                        lambda d: d["lateral"].update(directory_server_ips=["10.0.9.10"]))
    _exposure(ctx)
    with ctx.flows().connect() as conn:
        upsert_flows(conn, [_dir_flow(i, 389, day=datetime(2026, 10, 22, tzinfo=UTC)) for i in range(1, 5)],
                     origin=DataOrigin.INGEST, now=NOW)
        upsert_flows(conn, [_dir_flow(4, 389, day=datetime(2026, 10, 14, tzinfo=UTC))],
                     origin=DataOrigin.INGEST, now=NOW)
        for day in ("2026-10-14", "2026-10-22"):
            rebuild_rollup(conn, day)
    from illumio_ops.domain.values import IngestSource
    from illumio_ops.store.flowdb import ingest_state
    with ctx.flows().connect() as conn:
        ingest_state.add_coverage(conn, IngestSource.TRAFFIC, START - (END - START), END)
    sec = _section(build_lateral_posture(_inp(ctx)), "directory")
    servers, _detections, sources = [b for b in sec.blocks if isinstance(b, TableBlock)]
    assert _detections.xlsx_only and sources.html_rows == 3 and sources.html_rows_always
    assert sources.rows[-1][:3] == ("s4", 1, 1)
    assert sources.html_note == "1 more source has less than twice the previous period's connections."
    rows = {r[0]: r for r in servers.rows}
    assert "fin-db-01" in rows and "Inferred" in rows["fin-db-01"][2]
    assert "10.0.9.10" in rows and "Declared" in rows["10.0.9.10"][2]
    by_src = {r[0]: r for r in sources.rows}  # sources not in the inventory are named as the flows named them
    s1 = by_src["s1"]
    assert s1[1] == 1 and s1[2] == 0 and "None last period" in s1[3]  # the previous period had none from it
    # each row's host key, row for row: a declared address opens the host page as ip:<address>
    assert dict(zip((r[0] for r in servers.rows), servers.host_keys["server"], strict=True))["10.0.9.10"] == "ip:10.0.9.10"
    assert all(k and k.startswith("/orgs/") for k in servers.host_keys["server"][:-1])
    assert len(sources.host_keys["source"]) == len(sources.rows) and all(sources.host_keys["source"])
    assert {b.host_section for b in (servers, sources)} == {"connections"}


def test_generated_through_the_one_path_in_both_languages(ctx):
    from illumio_ops.domain.values import ReportStatus
    from illumio_ops.services.reports import generate
    from illumio_ops.store import reports as store
    _exposure(ctx)
    _detection(ctx, "fanout", datetime(2026, 10, 25, tzinfo=UTC))
    ids = [generate.enqueue(ctx, ReportParams(report_type=ReportType.LATERAL_POSTURE, lang=lang), trigger="manual",
                            schedule_id=None, now=NOW) for lang in (Language.EN, Language.ZH_TW)]
    for _ in ids:
        generate.run_queued(ctx, now=NOW)
    with ctx.db() as conn:
        rows = [store.get(conn, i) for i in ids]
    assert [r.status for r in rows] == [ReportStatus.DONE, ReportStatus.DONE], [r.error_detail for r in rows]
    html = (ctx.paths.reports_dir / str(ids[1]) / next(f for f in rows[1].files if f.endswith(".html"))).read_text()
    assert "橫向移動與偵測" in html and "rpt_" not in html


def test_detection_previous_none_when_not_collected(ctx):
    _exposure(ctx)
    k = {x.key: x for x in build_lateral_posture(_inp(ctx)).kpis}
    assert k["new_detections"].previous is None


def test_finding_params_show_addresses_without_key_prefix(ctx):
    """Lab: a detection about an unmanaged source read "ip:139.138.105.82" in the finding's title."""
    item = {"kind": "pivot_host", "fingerprint": "f", "severity": "high", "critical_asset": False,
            "confidence": "high", "title_key": "focus_title_pivot_host", "why_key": "focus_why_pivot",
            "params": {"host": "ip:139.138.105.82"}, "action": {"target": "host"}, "score": 1,
            "first_seen": NOW.isoformat(), "new_this_week": True, "weeks_persisting": 0}
    with ctx.flows().connect() as conn:
        analysis.write_result(conn, "focus", params={}, result={"items": [item]}, at=NOW)
        conn.commit()
    [f] = build_lateral_posture(_inp(ctx)).findings
    assert f.title.startswith("139.138.105.82 ")


def test_an_account_is_not_among_the_hosts_involved(ctx):
    """6.19.3 acceptance, .106: "win10-jd\\it_admin" led the hosts of the finding about that account."""
    item = {"kind": "detection", "fingerprint": "det|f", "severity": "high", "critical_asset": False,
            "confidence": "high", "title_key": "focus_title_account_fanout", "why_key": "focus_why_detection",
            "params": {"host": "corp\\bob", "account": "corp\\bob", "distinct_dst": 2,
                       "sample_targets": ["ip:10.0.0.7", "ip:10.0.0.8"]},
            "action": {"target": "workbench"}, "score": 1, "first_seen": NOW.isoformat(), "new_this_week": True,
            "weeks_persisting": 0}
    with ctx.flows().connect() as conn:
        analysis.write_result(conn, "focus", params={}, result={"items": [item]}, at=NOW)
        conn.commit()
    [f] = build_lateral_posture(_inp(ctx)).findings
    assert "corp\\bob" in f.title and f.hosts == ("10.0.0.7", "10.0.0.8")


def test_finding_params_name_hosts_not_their_href(ctx):
    # 2026-11-10 report review: a key finding read "/orgs/1/workloads/<uuid> is a pivot".
    _hosts(ctx)
    gone = "/orgs/1/workloads/0f3c9a7e-1111-2222-3333-444455556666"
    items = [{"kind": "pivot_host", "fingerprint": f"f{i}", "severity": "high", "critical_asset": False,
              "confidence": "high", "title_key": "focus_title_pivot_chain", "why_key": "focus_why_pivot",
              "params": {"host": A, "via": B, "target": target}, "action": {"target": "host"}, "score": 1,
              "first_seen": NOW.isoformat(), "new_this_week": True, "weeks_persisting": 0}
             for i, target in enumerate((DB, gone))]
    with ctx.flows().connect() as conn:
        analysis.write_result(conn, "focus", params={}, result={"items": items}, at=NOW)
        conn.commit()
    named, removed = build_lateral_posture(_inp(ctx)).findings
    assert named.title.startswith("app-01 connected to bak-01, and bak-01 on to fin-db-01;")
    assert removed.title.startswith("app-01 connected to bak-01, and bak-01 on to Removed workload …556666;")
    assert all("/orgs/" not in f.title + f.why for f in (named, removed))


def test_initiators_section_is_the_pages_ranking(ctx, monkeypatch):
    """6.5.0 B3 (spec §6.5.7): the report's users and processes section prints what the lateral movement page
    shows — both read lateral_defaults, neither keeps a copy of the segments — with the field coverage."""
    from illumio_ops.services.analysis import lateral_defaults as mod
    from illumio_ops.services.analysis.lateral_defaults import (
        Initiator,
        LateralDefaults,
    )
    from illumio_ops.services.reports import lateral_posture
    asked = []

    assert lateral_posture.lateral_defaults is mod.lateral_defaults  # the shared function, not a copy

    def fake(c, *, start, end, now):
        asked.append((start, end))
        return LateralDefaults(start=start, end=end, users=[Initiator(name="corp\\alice", destinations=7)],
                               processes=[], system_accounts=[Initiator(name="root", destinations=2)],
                               more={"users": 3}, capped={"processes": 50, "system_accounts": 1000}, flows=200,
                               with_user=50, with_process=0)
    monkeypatch.setattr(lateral_posture, "lateral_defaults", fake)
    assert lateral_posture.lateral_defaults is fake and mod.lateral_defaults is not fake
    doc = build_lateral_posture(_inp(ctx))
    sec = _section(doc, "initiators")
    assert asked == [(START, END)]
    assert "200" in sec.intro and "50 (25.0%)" in sec.intro and "0 (0.0%)" in sec.intro
    tables = [b for b in sec.blocks if isinstance(b, TableBlock)]
    assert [t.rows for t in tables] == [(("corp\\alice", 7),), (), (("root", 2),)]
    assert tables[0].total_rows == 4 and tables[0].limit_note  # three more exist and the table says so
    assert tables[1].empty_text == "No management-port flow record names a process."
    # a read that stopped at its limit never reads as "none" or as the whole list
    assert "first 50" in tables[1].limit_note and "first 1000 accounts" in tables[2].limit_note


def test_admin_groups_with_one_label_gone_still_detect(tmp_path):
    """The detector is off only when every admin-group Label is gone (services/analysis/detect.py): with one left
    the note says the detection judges by the rest, not that it did not run."""
    from illumio_ops.store.flowdb.labels import label_set_id
    c = configured_ctx(tmp_path)
    _hosts(c)
    with c.flows().connect() as conn:  # a host carries app=Finance: that Label exists
        conn.execute("UPDATE workloads SET label_set = ? WHERE href = ?", (label_set_id(conn, (("app", "Finance"),)), DB))
        conn.commit()
    c.settings.update(c.settings.current().revision, lambda d: d["lateral"].update(
        admin_groups=[{"key": "app", "value": "Finance"}, {"key": "role", "value": "NoSuchLabel"}]))
    notes = [q for q in build_lateral_posture(_inp(c)).data_quality if "admin group" in q.lower()]
    assert len(notes) == 1 and "role=NoSuchLabel" in notes[0] and "app=Finance" not in notes[0]
    assert "remaining" in notes[0] and "did not run" not in notes[0]


def _focus_item(fp, account, sample):
    return {"kind": "detection", "fingerprint": fp, "severity": "high", "title_key": "focus_title_account_fanout",
            "why_key": "focus_why_detection",
            "params": {"account": account, "host": account, "targets": 10, "sample_targets": sample}}


def test_findings_that_read_the_same_are_one_naming_every_host():
    from illumio_ops.services.reports.lateral_posture import _findings
    items = [_focus_item("det|acct|it", "lab\\it_admin", ["ftp"]),
             _focus_item("det|acct|it", "lab\\it_admin", ["dc", "ftp"]),
             *(_focus_item(f"det|acct|u{i}", f"lab\\u{i}", []) for i in range(5))]
    found = _findings({"items": items}, {}, Language.EN)
    assert len(found) == 5  # the repeat takes no place of its own
    assert len({f.title for f in found}) == 5
    assert found[0].hosts == ("ftp", "dc")  # the account is not a host (6.19.3 acceptance)


def _focus(ctx, items, exposure_status):
    with ctx.flows().connect() as conn:
        analysis.write_result(conn, "focus", params={}, at=NOW, result={
            "items": items, "sources_status": {"exposure": exposure_status}})
        conn.commit()


def test_exposure_the_focus_list_lacked_is_listed_with_its_actions(ctx):
    """Lightweight mode makes no focus exposure: the report's own pivots, assets and cross-environment connections
    are its findings, each with its thing to do — never "nothing to act on" beside them (.135, 2026-12-09)."""
    _exposure(ctx)
    _focus(ctx, [], "missing")
    doc = build_lateral_posture(_inp(ctx))
    assert [f.action_code for f in doc.findings] == ["lat_exposure_asset", "lat_pivot_host", "lat_cross_env"]
    assert doc.findings[1].title == "bak-01 is a pivot: some management-port paths have no other way than through it"
    assert all(f.action and f.action_short for f in doc.findings)
    from illumio_ops.services.reports.render_html import to_do
    assert to_do(doc).top and not to_do(doc).nothing


def test_exposure_the_focus_list_had_is_not_listed_twice(ctx):
    """The focus list made with the exposure decides: what it left out (nothing, here) stays out."""
    _exposure(ctx)
    _focus(ctx, [], "ok")
    assert build_lateral_posture(_inp(ctx)).findings == ()


def test_a_pivot_finding_names_the_host_its_table_row_does(ctx, monkeypatch):
    """.135 6.18.3: a pivot the inventory lacks was "hq-nas-01" in the pivots table (what the flows called it) and
    "Removed workload …57dc8d" in its finding."""
    gone = "/orgs/1/workloads/57dc8d"
    _exposure(ctx)
    with ctx.flows().connect() as conn:
        result = json.loads(analysis.read_result(conn, "exposure")["result_json"])
        result["hosts"].append({"key": gone, "reach_now": 0, "reach_enforced": 0, "pivot_now": True,
                                "pivot_enforced": False})
        analysis.write_result(conn, "exposure", params={}, result=result, at=NOW)
        conn.commit()
    _focus(ctx, [], "missing")
    from illumio_ops.services import hosts as hosts_service
    monkeypatch.setattr(hosts_service, "display_names",
                        lambda c, keys, lang, period=None: {k: "nas-01" for k in keys if k == gone})
    doc = build_lateral_posture(_inp(ctx))
    assert "nas-01" in [r[0] for r in _section(doc, "reach").blocks[0].rows]
    assert "nas-01 is a pivot: some management-port paths have no other way than through it" in [f.title for f in doc.findings]


def test_no_critical_asset_chosen_is_said_before_the_numbers(ctx, tmp_path):
    """6.19.0 reader test (.106): the setting gap was only in the data notes, so "no asset reachable" was read into a
    report that cannot say it. It is now among the caveats; with assets chosen it is not."""
    _exposure(ctx)
    said = "No critical asset is chosen yet: this report cannot say whether important servers can be reached from " \
           "other hosts; how to choose them is in the data notes."
    assert said not in build_lateral_posture(_inp(ctx)).caveats
    bare = configured_ctx(tmp_path / "bare")
    _hosts(bare)
    _exposure(bare)
    assert said in build_lateral_posture(_inp(bare)).caveats


def test_lateral_findings_name_a_removed_host_as_the_period_named_it():
    """6.19.0 reader test (.106): a lateral finding named "Removed workload …a8f1eb". With the period's names of the
    removed workloads, the finding names it by the hostname and address it had; an address keeps its own words."""
    from illumio_ops.services.reports.lateral_posture import _findings
    gone = "/orgs/1/workloads/0c-a8f1eb"
    focus = {"items": [{"kind": "detection", "severity": "high", "title_key": "focus_title_auth_to_non_dc",
                        "why_key": "focus_why_detection",
                        "params": {"host": gone, "target": "ip:47.93.146.247", "port": 88}}]}
    removed = {gone: "Fortigate (removed; was 10.9.8.7)"}
    [finding] = _findings(focus, {}, Language.EN, None, removed)
    assert finding.hosts[0] == "Fortigate (removed; was 10.9.8.7)" and "Fortigate" in finding.title
    assert finding.hosts[1] == "47.93.146.247"
    [without] = _findings(focus, {}, Language.EN, None)
    assert without.hosts[0].startswith("Removed workload")


def test_the_reach_ranking_says_how_many_rows_are_earlier_records(ctx):
    """6.19.3 acceptance, .106: ca five times as "ca (earlier record …)" and once as its address beside ca; the
    section says how many rows are such records, and that one machine may be on more than one row."""
    with ctx.flows().connect() as conn:
        workloads.replace_inventory(conn, [workloads.WorkloadRow(
            href=A, hostname="app-01", name=None, managed=1, enforcement_mode="selective", visibility_level=None,
            os_id=None, ven_version=None, ven_href=None, label_set=None, online=1, risk_exposure=None,
            risk_percent=None, risk_updated_at=None, fetched_at="x", addresses_json='["10.0.0.5"]')])
        conn.commit()
    _exposure(ctx)
    with ctx.flows().connect() as conn:
        result = json.loads(analysis.read_result(conn, "exposure")["result_json"])
        result["hosts"].append({"key": "ip:10.0.0.5", "reach_now": 1, "reach_enforced": 0, "pivot_now": True})
        analysis.write_result(conn, "exposure", params={}, result=result, at=NOW)
        conn.commit()
    doc = build_lateral_posture(_inp(ctx))
    section = _section(doc, "reach")
    assert "1 of the 3 rows is an earlier record" in section.intro and "on the internet" not in section.intro
    assert [r[1] for r in section.blocks[0].rows[:2]] == ["Yes (not once in Full)", "Yes (not once in Full)"]
    _exposure(ctx)  # no such row: nothing said
    assert "earlier record" not in _section(build_lateral_posture(_inp(ctx)), "reach").intro


def test_the_reach_ranking_says_how_many_rows_are_on_the_internet(ctx):
    """.135 preview of 6.19.4: six internet addresses in the ranking read as hosts of the estate."""
    _exposure(ctx)
    with ctx.flows().connect() as conn:
        result = json.loads(analysis.read_result(conn, "exposure")["result_json"])
        result["hosts"].append({"key": "ip:157.20.182.17", "reach_now": 2, "reach_enforced": 0, "pivot_now": False})
        analysis.write_result(conn, "exposure", params={}, result=result, at=NOW)
        conn.commit()
    zh = _section(build_lateral_posture(_inp(ctx, lang=Language.ZH_TW)), "reach")
    assert "其中 1 列是網際網路上的位址" in zh.intro


def test_a_lightweight_install_with_findings_says_once_that_it_ran_no_detector(ctx):
    """6.19.2, .135: the first page said it before the numbers and again under the things to do."""
    from illumio_ops.services.reports.render_html import to_do
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["collection"].update(mode="lightweight"))
    item = {"kind": "pivot_host", "fingerprint": "f", "severity": "high", "critical_asset": False,
            "confidence": "high", "title_key": "focus_title_pivot_host", "why_key": "focus_why_pivot",
            "params": {"host": "ip:10.0.0.9"}, "action": {"target": "host"}, "score": 1,
            "first_seen": NOW.isoformat(), "new_this_week": True, "weeks_persisting": 0}
    with ctx.flows().connect() as conn:
        analysis.write_result(conn, "focus", params={}, result={"items": [item]}, at=NOW)
        conn.commit()
    doc = build_lateral_posture(_inp(ctx))
    assert doc.findings and doc.caveats[0].startswith("This install runs in lightweight mode")
    assert doc.findings_off == () and not to_do(doc).off
    # nor "detections that first appeared in the period" above the note that none ran (6.19.3 acceptance, .135):
    # since 6.20.0 the never-measured detection chapters are not listed at all
    assert "detection_list" not in {s.id for s in doc.sections}


@pytest.mark.parametrize(("now", "before", "said"), [
    (88, 100, "12% fewer than the previous period"), (125, 100, "25% more than the previous period"),
    (100, 100, "Same as the previous period"), (1001, 1000, "Within 1% of the previous period"),
    (250, 100, "2.5× last period"), (3, 0, "None last period")])
def test_a_directory_source_change_is_said_in_per_cent(now, before, said):
    """6.19.4 reader test, .135: twenty rows of 0.88 to 0.91 all read "0.9 times", one rounded trend."""
    from types import SimpleNamespace

    from illumio_ops.services.reports.common import tr
    from illumio_ops.services.reports.lateral_posture import _Builder
    b = SimpleNamespace(t=lambda key, **kw: tr(Language.EN, key, **kw))
    assert _Builder._change(b, now, before).startswith(said)  # type: ignore[arg-type]


def test_an_analysis_long_after_the_period_is_not_compared_with_the_period_before(ctx):
    """6.19.5 review: an old period regenerated later headlined the latest analysis and compared it, as "the previous
    period", with the snapshot from before that period."""
    _exposure(ctx, at=END + timedelta(days=30))
    _snapshot(ctx, "2026-10-19", assets_reachable_now=1, pivots_now=1, cross_env_edges=5)
    k = {x.key: x for x in build_lateral_posture(_inp(ctx)).kpis}
    assert (k["pivots"].value, k["pivots"].previous, k["cross_env"].previous, k["assets_reachable"].previous) == \
        (1, None, None, None)
    assert "not compared with the previous period" in k["assets_reachable"].note


def test_the_baseline_note_says_the_first_backfill_is_running_not_that_its_days_are_short(ctx, monkeypatch):
    """While the first backfill runs the baseline's days may already reach the requirement: "30／30 天" beside "not
    complete" read as a contradiction. Since 6.20.0 the detection notes say it, once (the lateral report had its own
    line on the same fact)."""
    from illumio_ops.i18n import translate
    from illumio_ops.services.reports import detections, lateral_posture
    real = lateral_posture.load_lateral_context

    def built(days, backfilling):
        def fake(c, now=None):
            return replace(real(c, now=now), baseline_days=days, baseline_required=30,
                           baseline_backfilling=backfilling)
        monkeypatch.setattr(lateral_posture, "load_lateral_context", fake)
        monkeypatch.setattr(detections, "load_lateral_context", fake)
        return build_lateral_posture(_inp(ctx, lang=Language.ZH_TW)).data_quality

    how = translate(Language.ZH_TW, "rpt_det_sec_how")
    during = built(30.0, True)
    assert translate(Language.ZH_TW, "rpt_det_baseline_backfilling", {"section": how}) in during
    assert not [q for q in during if q.startswith("基準期")]
    short = built(4.2, False)
    assert translate(Language.ZH_TW, "rpt_det_baseline_accumulating",
                     {"days": "4", "required": "30", "section": how}) in short
    assert len([q for q in short if "基準期" in q]) == 1  # one line, not one per part
    assert not [q for q in built(30.0, False) if "回填" in q or q.startswith("基準期")]


def test_a_pulled_periods_exposure_is_its_own_not_a_stale_latest_analysis(ctx, tmp_path, monkeypatch):
    """6.20.0, .106: a pulled period's exposure is recomputed as of the period's end; its numbers are the period's,
    not "the latest analysis … not the period's last day", and an analysis made at the period's end is not stale."""
    from illumio_ops.services.ondemand import OnDemandResult

    pulled = configured_ctx(tmp_path / "pulled-own", mode="full")
    _hosts(pulled)
    _exposure(pulled, at=END)
    result = OnDemandResult(ctx=pulled, rows=10, windows=1, truncated=[], earliest=START - timedelta(days=2),
                            capped_total=False, unread_from=None)

    @contextmanager
    def pull(*_args, **_kwargs):
        yield result

    later = replace(_inp(ctx), now=END + timedelta(days=40))
    monkeypatch.setattr(lateral_module, "keeps_traffic", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(lateral_module, "pull_period", pull)
    monkeypatch.setattr(lateral_module, "_prepare_exposure", lambda *_args, **_kwargs: None)
    doc = build_lateral_posture(later)
    note = {k.key: k for k in doc.kpis}["pivots"].note or ""
    assert "recomputed from the traffic up to the period's end" in note.lower() and "latest analysis" not in note
    assert not any("hours ago" in q for q in doc.data_quality)


def test_a_focus_list_made_long_after_the_period_makes_none_of_its_findings(ctx):
    """6.20.0, .106: a 10/26–11/01 report listed December's 13 cross-environment pairs (the focus list, the state
    now) beside its own exposure's 0. A list made more than a period after the period ended is left out, said once,
    and an empty list then reads as "not produced", not as "nothing to act on"."""
    later = END + timedelta(days=40)
    _exposure(ctx, at=later)
    with ctx.flows().connect() as conn:
        analysis.write_result(conn, "focus", params={}, at=later, result={
            "items": [{"kind": "pivot_host", "severity": "high", "title_key": "focus_title_pivot_host",
                       "why_key": "focus_why_pivot", "params": {"host": B}}],
            "sources_status": {"exposure": "ok"}})
        conn.commit()
    doc = build_lateral_posture(replace(_inp(ctx), now=later + timedelta(hours=1)))
    assert not doc.findings
    notes = [q for q in doc.data_quality if q.startswith("The focus list is the analysis of")]
    assert len(notes) == 1
    assert "focus list" in doc.findings_pending
    # a current period keeps its focus findings
    _focus(ctx, [{"kind": "pivot_host", "severity": "high", "title_key": "focus_title_pivot_host",
                  "why_key": "focus_why_pivot", "params": {"host": B}}], "ok")
    _exposure(ctx)
    assert build_lateral_posture(_inp(ctx)).findings


def test_reach_lists_a_pivot_before_a_host_that_reaches_more(ctx):
    _exposure(ctx)
    table, = _section(build_lateral_posture(_inp(ctx)), "reach").blocks
    assert table.rows == (("bak-01", "Yes (not once in Full)", 1, 1), ("app-01", "", 2, 0))
    assert table.host_keys["host"] == (B, A)


def test_a_detection_first_seen_after_the_period_comes_last_and_says_so(ctx):
    """6.30.0, .106: the focus list is of the latest analysis, hours after the period ended; an account seen fanning
    out in those hours led the findings of a report whose own table said the period had no such detection."""
    def item(name):
        return {"kind": "detection", "fingerprint": f"det|account_fanout|{name}", "severity": "high", "critical_asset": False,
                "confidence": "high", "title_key": "focus_title_account_fanout", "why_key": "focus_why_detection",
                "params": {"host": name, "account": name, "targets": 3}, "action": {"target": "workbench"}, "score": 1,
                "first_seen": NOW.isoformat(), "new_this_week": True, "weeks_persisting": 0}
    with ctx.flows().connect() as conn:
        for name, first in (("late", END + timedelta(minutes=30)), ("during", END - timedelta(days=1)),
                            ("again", END - timedelta(days=2)), ("again", END + timedelta(minutes=5))):
            conn.execute("INSERT INTO detections (detector, fingerprint, subject_key, severity, first_seen, last_seen, occurrences, "
                         "late, critical_asset, summary_json, segment_json, confidence_json, created_at, updated_at, available_at, "
                         "settled) VALUES ('account_fanout', ?, ?, 'high', ?, ?, 1, 0, 0, '{}', '{}', '{}', ?, ?, ?, 1)",
                         (f"account_fanout|{name}", name, *[first.isoformat()] * 5))
        analysis.write_result(conn, "focus", params={}, result={"items": [item("late"), item("during"), item("again")]}, at=NOW)
        conn.commit()
    found = build_lateral_posture(_inp(ctx)).findings
    assert [next(n for n in ("late", "during", "again") if n in f.title) for f in found] == ["during", "again", "late"]
    assert [f.why.startswith("First seen ") and "after this period ended" in f.why for f in found] == [False, False, True]


@pytest.mark.parametrize(("covered", "have"), [
    ((END - timedelta(days=30), END), None), ((END - timedelta(days=17), END), 17), ((END - timedelta(days=30), END - timedelta(days=5)), 25)])
def test_an_exposure_of_part_of_its_window_says_how_much_and_is_compared_with_nothing(ctx, tmp_path, monkeypatch, covered, have):
    """6.30.0 review: nine days read were presented as the thirty the graph looks back over."""
    from illumio_ops.domain.values import IngestSource
    from illumio_ops.services.ondemand import OnDemandResult
    from illumio_ops.store.flowdb import ingest_state
    pulled = configured_ctx(tmp_path / "pulled", mode="full")
    _hosts(pulled)
    _exposure(pulled)
    with pulled.flows().connect() as conn:
        ingest_state.add_coverage(conn, IngestSource.TRAFFIC, *covered)
        conn.commit()

    @contextmanager
    def pull(_base, **kw):
        yield OnDemandResult(ctx=pulled, rows=10, windows=1, truncated=[], earliest=START - timedelta(days=2),
                             capped_total=False, unread_from=None)
    monkeypatch.setattr(lateral_module, "keeps_traffic", lambda *a, **kw: False)
    monkeypatch.setattr(lateral_module, "pull_period", pull)
    monkeypatch.setattr(lateral_module, "_prepare_exposure", lambda c, now: None)
    doc = build_lateral_posture(_inp(ctx))
    said = [c for c in doc.caveats if c.startswith("The exposure is meant to cover 30 days")]
    pivots = next(k for k in doc.kpis if k.key == "pivots")
    assert pivots.comparable is (have is None)
    assert said == [] if have is None else f"only {have} could be read" in said[0] and pivots.previous is None
