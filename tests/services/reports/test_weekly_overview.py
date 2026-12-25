"""The weekly overview (UI redesign spec §9.2): five chapters whose every number is the one the topic report gives
for the same data; the previous period only where its records are whole; and, when the install keeps no traffic
and the PCE cannot give it, a report that is still made — two chapters and the rules say why, the rest stands."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from illumio_ops.domain.conclusion import CONCLUSIONS, conclusion
from illumio_ops.domain.filter import FilterSpec
from illumio_ops.domain.flows import normalize_flow
from illumio_ops.domain.report import Section, TextBlock
from illumio_ops.domain.values import (
    AlertRuleType,
    DataOrigin,
    Language,
    ReportStatus,
    ReportType,
    Severity,
)
from illumio_ops.i18n import translate
from illumio_ops.services import ondemand
from illumio_ops.services.flowsource import connections_by_app, flow_totals
from illumio_ops.services.reports import generate, views, weekly_overview
from illumio_ops.services.reports.finish import finish
from illumio_ops.services.reports.registry import BuildInput, ReportParams, specs
from illumio_ops.services.reports.render_email import render_email
from illumio_ops.services.reports.render_html import render_html, to_do
from illumio_ops.services.reports.render_xlsx import render_xlsx
from illumio_ops.store import alerts as alert_store
from illumio_ops.store import detection_annotations
from illumio_ops.store import reports as store
from illumio_ops.store.flowdb import binding
from illumio_ops.store.flowdb.db import db_time
from illumio_ops.store.flowdb.flows import upsert_flows
from tests.services.collect.conftest import PCE, configured_ctx
from tests.services.reports import test_ondemand_reports as od
from tests.services.reports import test_report_i18n as rich
from tests.services.reports.conftest import make_doc
from tests.services.reports.dom import dom
from tests.services.reports.test_ven_status import _inventory, host
from tests.store.test_alert_store import trig

NOW, START, END = rich.NOW, rich.START, rich.END
PREV = START - timedelta(days=7)
WK = ReportType.WEEKLY_OVERVIEW
MICRO = timedelta(microseconds=1)


@pytest.fixture(scope="module")
def full(tmp_path_factory):
    yield from rich.ctx.__wrapped__(tmp_path_factory)


def _build(ctx, rt=WK, lang=Language.EN, *, start=START, end=END, now=NOW):
    return specs()[rt].build(BuildInput(ctx=ctx, params=ReportParams(report_type=rt), start=start, end=end,
                                        lang=lang, tz=UTC, now=now, pce_label="pce"))


def _kpi(doc, key):
    return next(k for k in doc.kpis if k.key == key)


def _section(doc, sid):
    return next(s for s in doc.sections if s.id == sid)


def _table(doc, title_key):
    """The table of that title, on the page or in the XLSX only."""
    title = translate(doc.lang, title_key, {"n": "3"})
    return next(t for _, t in doc.tables() if t.title == title)


def alert(ctx, at, *, severity=Severity.HIGH, rule_type=AlertRuleType.SYSTEM, devices=(), detector=None):
    t = replace(trig(f"s{at.isoformat()}"), severity=severity, rule_type=rule_type, devices=tuple(devices),
                params={"detector": detector} if detector else {"free_bytes": 1})
    with ctx.db() as conn:
        alert_store.insert_alert(conn, pce_url=PCE["url"], org_id=PCE["org_id"], rule_name="r", pack_key=None,
                                 trigger=t, at=at, channels=["line"], hold=None)
        conn.commit()


# ── full mode: the chapters, and every number against its topic report ───────────────────────────────────────

def test_two_pages_what_goes_on_what_changed_and_how_the_week_is_made_up(full):
    """6.22.0: nine pages, five of them tables of the numbers the bars draw, are two; the tables are in the XLSX."""
    doc = finish(_build(full))
    assert [s.id for s in doc.sections][:4] == ["detections", "apps", "makeup", "detail"]
    assert doc.title == "Weekly overview" and _build(full, lang=Language.ZH_TW).title == "每週總覽"
    detail = _section(doc, "detail").blocks
    assert len(detail) == 8 and all(b.xlsx_only for b in detail)
    page = dom(render_html(doc, tz=UTC))
    assert page.find_attr("id", "detail") == [] and len(page.one("id", "makeup").find("figure")) == 4
    left = page.text_of("data-role", "tables-left-out")
    import io

    import openpyxl
    sheets = openpyxl.load_workbook(io.BytesIO(render_xlsx(doc, tz=UTC))).sheetnames
    assert len(sheets) == 1 + len(doc.tables())
    named = [n for (_, t), n in zip(doc.tables(), sheets[1:], strict=True) if t.xlsx_only and t.rows]
    assert len(named) >= 6 and all(n in left for n in named), "a table left out of the page is named by its sheet"


def _detection(ctx, kind, host_href, first, last, severity="high"):
    with ctx.flows().connect() as conn:
        conn.execute("INSERT INTO detections (detector, fingerprint, subject_key, severity, first_seen, last_seen, occurrences, late, "
                     "critical_asset, summary_json, segment_json, confidence_json, created_at, updated_at, available_at, settled) "
                     "VALUES (?, ?, ?, ?, ?, ?, 1, 0, 0, '{}', '{}', '{}', ?, ?, ?, 1)",
                     (kind, f"{kind}|{host_href}|{first}", host_href, severity, db_time(first), db_time(last), *[db_time(last)] * 3))
        conn.commit()


def test_the_high_detections_that_go_on_whenever_they_began(tmp_path):
    ctx = configured_ctx(tmp_path)
    _inventory(ctx, [host("a"), host("b")])
    a, b = "/orgs/1/workloads/a", "/orgs/1/workloads/b"
    old, inside = START - timedelta(days=20), START + timedelta(days=2)
    _detection(ctx, "cross_env", a, old, inside)  # began before the period and goes on
    _detection(ctx, "cross_env", a, inside, inside)  # the same kind and host: one row
    _detection(ctx, "fanout", b, inside, inside, severity="critical")
    _detection(ctx, "fanout", a, old, START - timedelta(days=1))  # over before the period
    _detection(ctx, "volume_surge", a, inside, inside, severity="medium")  # not high
    table = _table(_build(ctx), "rpt_wk_tbl_detections")
    assert [(r[0], r[2], r[3]) for r in table.rows] == [("High", "a", db_time(old)), ("Critical", "b", db_time(inside))]
    assert table.host_keys == {"host": (a, b)}  # the one that has gone on the longest first, whatever its severity
    with ctx.db() as conn:
        detection_annotations.add(conn, pce_url=PCE["url"], org_id=PCE["org_id"], detector="fanout", subject_key=b,
                                  fingerprint=None, reason="r", created_by="u", at=NOW)
        conn.commit()
    doc = _build(ctx)
    assert [r[2] for r in _table(doc, "rpt_wk_tbl_detections").rows] == ["a"]
    assert "1 more is marked as known" in _section(doc, "detections").blocks[1].paragraphs[0]


def test_the_apps_are_listed_by_how_much_they_changed(full):
    doc = _build(full)  # the sample's previous period was not collected whole: the most, and why there is no change
    rows = _table(doc, "rpt_wk_tbl_apps_most").rows
    totals = connections_by_app(full, FilterSpec(start=START, end=END), app_key="app")
    assert rows and dict(rows) == totals and "" not in totals
    assert "not collected whole" in _section(doc, "apps").blocks[-1].paragraphs[0]
    traffic = SimpleNamespace(apps={"grew": 9, "same": 5, "new": 3}, apps_before={"grew": 7, "same": 5, "gone": 40})
    (table,) = weekly_overview._apps(traffic, Language.EN, "")
    assert table.rows == (("gone", 0, 40, -40), ("new", 3, 0, 3), ("grew", 9, 7, 2))


def test_a_list_cut_to_five_says_of_how_many_with_and_without_an_xlsx():
    traffic = SimpleNamespace(apps={f"app{i}": i * 10 for i in range(1, 9)}, apps_before={})
    (table,) = weekly_overview._apps(traffic, Language.EN, "")
    doc = make_doc(sections=(Section(id="apps", title="Apps", blocks=(table,)),))
    for xlsx in (True, False):
        text = dom(render_html(doc, tz=UTC, xlsx=xlsx)).one("id", "apps").text()
        assert "app8" in text and "app1 " not in text and "The first 5 of 8 apps are listed here." in text
        assert ("The whole list is in the XLSX" in text) is xlsx


def test_the_key_numbers_are_the_six_in_order_with_the_lead_three_first(full):
    doc = finish(_build(full))
    # 6.19.0: the critical and high findings lead, not the alerts sent (0 beside a critical finding read as "all is
    # well"); the alerts sent follow the lead three
    assert [k.key for k in doc.kpis] == ["critical_high_findings", "vens_not_online", "pb_connections", "new_alerts",
                                         "critical_high_alerts", "new_connections", "provisions"]
    assert {k.key: k.better for k in doc.kpis}["provisions"] == "neutral"


def test_alert_numbers_are_the_alert_stores_counts_for_the_period(full):
    doc = _build(full)
    with full.db() as conn:
        def count(since, until, **kw):
            return alert_store.count_alerts(conn, pce_url=PCE["url"], org_id=PCE["org_id"], since=since, until=until,
                                            **kw)
        total, before = count(START, END), count(PREV, START)
        crit_high = count(START, END, severity="critical") + count(START, END, severity="high")
    assert total > 0 and before > 0 and before != total, "the sample no longer tells the two periods apart"
    assert (_kpi(doc, "new_alerts").value, _kpi(doc, "new_alerts").previous) == (total, before)
    assert _kpi(doc, "critical_high_alerts").value == crit_high
    by_severity, by_category = _table(doc, "rpt_wk_tbl_alerts_severity"), _table(doc, "rpt_wk_tbl_alerts_category")
    assert sum(r[1] for r in by_severity.rows) == total == sum(r[1] for r in by_category.rows)
    assert sum(r[2] for r in by_severity.rows) == before == sum(r[2] for r in by_category.rows)


def test_the_hosts_with_the_most_alerts_are_the_stores_ranking(full):
    doc = _build(full)
    with full.db() as conn:
        ranked = alert_store.alerted_devices(conn, pce_url=PCE["url"], org_id=PCE["org_id"], since=START, until=END)
    hosts = _table(doc, "rpt_wk_tbl_alert_hosts")
    assert ranked and [(r[1], r[2]) for r in hosts.rows] == [(r["n"], r["last"]) for r in ranked[:5]]
    assert hosts.host_keys["host"] == tuple(r["key"] for r in ranked[:5]) and hosts.host_section == "alerts"
    assert hosts.total_rows == len(ranked)


def test_alerts_about_no_host_are_not_said_as_no_alert(full, monkeypatch):
    """6.19.3 acceptance, .135: 3 system alerts and an empty host ranking that said "no alert of this period has a
    host" read as no alert sent at all."""
    monkeypatch.setattr(alert_store, "alerted_devices", lambda *a, **kw: [])
    hosts = _table(_build(full), "rpt_wk_tbl_alert_hosts")
    assert not hosts.rows and hosts.empty_text.startswith("None of this period's alerts is about one host")


def test_ven_numbers_are_the_ven_status_reports(full):
    doc, ven = _build(full), _build(full, ReportType.VEN_STATUS)
    out = sum(_kpi(ven, k).value for k in ("lost_24h", "lost_48h", "long_offline"))
    assert out > 0 and _kpi(doc, "vens_not_online").value == out
    assert _kpi(doc, "vens_not_online").previous is None  # the inventory keeps no history of who was online
    states = {r[0]: r[1] for r in _table(doc, "rpt_wk_tbl_ven_state").rows}
    for key, label in (("online", "Online"), ("lost_24h", "Quiet under 24 hours"), ("lost_48h", "Quiet 24–48 hours"),
                       ("long_offline", "Quiet over 48 hours"), ("status_unknown", "Status not collected")):
        assert states[label] == _kpi(ven, key).value, key
    assert sum(states.values()) == _kpi(ven, "managed").value
    # the same findings, from the same function
    ven_titles = {f.title for f in ven.findings}
    assert ven_titles and ven_titles <= {f.title for f in doc.findings}


def test_flow_numbers_are_flow_totals_and_the_rules_are_the_security_risk_reports(full):
    doc, risk = _build(full), _build(full, ReportType.SECURITY_RISK)
    totals = flow_totals(full, FilterSpec(start=START, end=END))
    by = {d.decision: d.connections for d in totals.decided()}
    assert by["potentially_blocked"] > 0 and _kpi(doc, "pb_connections").value == by["potentially_blocked"]
    rows = _table(doc, "rpt_wk_tbl_decisions").rows
    assert [r[1] for r in rows] == [by["allowed"], by["potentially_blocked"], by["blocked"]]
    assert rows[1][0] == translate(Language.EN, "term_decision_potentially_blocked", {})
    rule_titles = [f.title for f in risk.findings if not (f.action_code or "").startswith("rw_")]
    assert rule_titles and [f.title for f in doc.findings if f.title in rule_titles] == sorted(
        rule_titles, key=lambda title: [f.title for f in doc.findings].index(title))
    assert set(rule_titles) <= {f.title for f in doc.findings}


def test_new_connection_numbers_are_the_new_connections_reports(full):
    doc, new = _build(full), _build(full, ReportType.NEW_CONNECTIONS)
    assert _kpi(new, "new").value > 0
    assert (_kpi(doc, "new_connections").value, _kpi(doc, "new_connections").previous) == (
        _kpi(new, "new").value, _kpi(new, "new").previous)
    rows = _table(doc, "rpt_wk_tbl_new").rows
    assert [r[1] for r in rows] == [_kpi(new, "new").value, _kpi(new, "admin").value]
    # more new connections is change, not the week getting worse (6.19.1 reader test): no direction
    assert _kpi(doc, "new_connections").better == "neutral"


def test_provisions_are_the_audit_reports(full):
    doc, audit = _build(full), _build(full, ReportType.AUDIT)
    assert _kpi(audit, "policy_provisions").value > 0
    assert (_kpi(doc, "provisions").value, _kpi(doc, "provisions").previous) == (
        _kpi(audit, "policy_provisions").value, _kpi(audit, "policy_provisions").previous)
    assert _table(doc, "rpt_wk_tbl_provision_users").rows == (("alice", _kpi(audit, "policy_provisions").value),)


def test_the_opening_sentence_is_the_full_form(full):
    doc = finish(_build(full))
    said = conclusion(doc, lambda key, p: translate(Language.EN, key, p), tz=UTC)
    assert said == translate(Language.EN, "rpt_conclusion_weekly_overview",
                             {k: f"{_kpi(doc, k).value:,}" for k in CONCLUSIONS[WK][0][0]})
    assert "Potentially Blocked connection; " in said and len(translate(Language.ZH_TW, "rpt_conclusion_weekly_overview", {
        k: "12" for k in CONCLUSIONS[WK][0][0]})) < 90  # it stands above the numbers it says: two lines, not four


# ── the previous period of the alerts ────────────────────────────────────────────────────────────────────────

def test_an_alert_on_a_boundary_belongs_to_the_period_that_starts_there(tmp_path):
    ctx = configured_ctx(tmp_path)
    for at in (PREV - timedelta(days=3),  # before both: the records reach back past the previous period
               PREV, START - MICRO,  # the previous period's first and last instant
               START, END - MICRO,  # this period's
               END):  # after it: in neither
        alert(ctx, at)
    doc = _build(ctx)
    assert (_kpi(doc, "new_alerts").value, _kpi(doc, "new_alerts").previous) == (2, 2)


def test_no_previous_alert_count_when_the_records_do_not_reach_back_over_it(tmp_path):
    """Nothing says alerts were evaluated before this period: the previous count is not 0, it is not given."""
    ctx = configured_ctx(tmp_path)
    alert(ctx, START + timedelta(days=1))
    with ctx.flows().connect() as conn:
        assert binding.current(conn) is None
    doc = _build(ctx)
    assert (_kpi(doc, "new_alerts").value, _kpi(doc, "new_alerts").previous) == (1, None)
    assert _kpi(doc, "critical_high_alerts").previous is None
    assert [c.key for c in _table(finish(doc), "rpt_wk_tbl_alerts_severity").columns] == ["severity", "now"]  # no blanks
    assert "previous period is not wholly within" in " ".join(doc.data_quality)


def test_the_binding_says_since_when_alerts_were_evaluated(tmp_path):
    """Bound to the PCE before the previous period began and no alert since: 0 is then a count, and is given."""
    ctx = configured_ctx(tmp_path)
    with ctx.flows().connect() as conn:
        binding.bind(conn, PCE["url"], PCE["org_id"], PREV - timedelta(days=1))
    alert(ctx, START + timedelta(days=1))
    assert _kpi(_build(ctx), "new_alerts").previous == 0
    other = configured_ctx(tmp_path / "late")
    with other.flows().connect() as conn:
        binding.bind(conn, PCE["url"], PCE["org_id"], PREV + timedelta(days=1))  # during the previous period
    alert(other, START + timedelta(days=1))
    assert _kpi(_build(other), "new_alerts").previous is None


def test_retention_shorter_than_the_periods_takes_the_previous_count_away_and_marks_this_one(tmp_path):
    ctx = configured_ctx(tmp_path)
    alert(ctx, PREV - timedelta(days=3))
    alert(ctx, START + timedelta(days=4))
    assert _kpi(_build(ctx), "new_alerts").previous == 0
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["alerts"].update(retention_days=10))
    doc = _build(ctx)  # kept from 10-17 01:00: after the previous period's start, before this one's
    assert _kpi(doc, "new_alerts").previous is None and "complete from" not in _kpi(doc, "new_alerts").note
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["alerts"].update(retention_days=5))
    doc = _build(ctx)  # kept from 10-22 01:00: inside this period
    assert _kpi(doc, "new_alerts").previous is None
    assert "complete from 2026-10-22 01:00" in _kpi(doc, "new_alerts").note
    assert any(q in _kpi(doc, "new_alerts").note for q in doc.data_quality if "complete from" in q)


# ── VENs that went quiet in the period ───────────────────────────────────────────────────────────────────────

def test_only_a_ven_whose_last_heartbeat_is_in_the_period_is_listed_as_lost_in_it(tmp_path):
    ctx = configured_ctx(tmp_path)
    _inventory(ctx, [host("recent", online=0, hb=timedelta(days=3)), host("old", online=0, hb=timedelta(days=20)),
                     host("fine")])
    doc = _build(ctx)
    lost = _table(doc, "rpt_wk_tbl_lost")
    assert [r[0] for r in lost.rows] == ["recent"] and lost.rows[0][2] == "Over 48 hours"
    assert lost.host_keys == {"host": ("/orgs/1/workloads/recent",)} and lost.host_section == "status"
    assert _kpi(doc, "vens_not_online").value == 2  # both are out of contact now


def test_an_empty_lost_table_says_when_the_vens_out_of_contact_went_quiet(tmp_path):
    """6.19.0 reader test (.106): "1 out of contact" above and "none lost in this period" here read as a
    contradiction; the VEN had gone quiet after the period ended. The empty table says before or after."""
    ctx = configured_ctx(tmp_path)
    _inventory(ctx, [host("late", online=0, hb=timedelta(minutes=30)), host("old", online=0, hb=timedelta(days=20)),
                     host("fine")])
    assert _table(_build(ctx), "rpt_wk_tbl_lost").empty_text == (
        "The 2 out of contact now did not go out of contact in this period: their last heartbeat was 1 before it "
        "began and 1 after it ended, so none is listed here.")  # not "no VEN went out of contact" first (6.19.2)
    ctx2 = configured_ctx(tmp_path / "none")
    _inventory(ctx2, [host("fine")])
    assert _table(_build(ctx2), "rpt_wk_tbl_lost").empty_text == "No VEN is out of contact now."


def test_modes_are_compared_with_the_snapshot_of_the_previous_periods_last_day(tmp_path):
    ctx = configured_ctx(tmp_path)
    _inventory(ctx, [host("a", mode="full"), host("b", mode="visibility_only")])
    doc = _build(ctx)
    assert all(r[2] is None for r in _table(doc, "rpt_wk_tbl_modes").rows)
    assert [c.key for c in _table(finish(doc), "rpt_wk_tbl_modes").columns] == ["mode", "now"]  # no column of blanks
    assert "no host snapshot" in " ".join(doc.data_quality)
    with ctx.flows().connect() as conn:
        conn.execute("INSERT INTO workload_snapshot_daily (day, href, enforcement_mode, managed) VALUES "
                     "('2026-10-19', '/orgs/1/workloads/a', 'visibility_only', 1), "
                     "('2026-10-19', '/orgs/1/workloads/b', 'visibility_only', 1)")
        conn.commit()
    rows = {r[0]: (r[1], r[2]) for r in _table(_build(ctx), "rpt_wk_tbl_modes").rows}
    assert rows[translate(Language.EN, "term_mode_full", {})] == (1, 0)
    assert rows[translate(Language.EN, "term_mode_visibility_only", {})] == (1, 2)


# ── lightweight mode ─────────────────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def pce(monkeypatch):
    fake = od.FakePce(od.ROWS)
    monkeypatch.setattr(ondemand, "run_traffic_query", fake)
    return fake


def _light(tmp_path):
    ctx = configured_ctx(tmp_path, mode="lightweight")
    _inventory(ctx, [host("recent", online=0, hb=timedelta(days=3)), host("fine")])
    alert(ctx, PREV - timedelta(days=3))
    alert(ctx, START + timedelta(days=1), devices=())
    with ctx.flows().connect() as conn:
        from illumio_ops.store.flowdb.events import upsert_events
        from tests.services.reports.test_audit import event as audit_event
        upsert_events(conn, [audit_event("sec_policy.create", START + timedelta(days=2), user="alice")],
                      origin=DataOrigin.INGEST, now=NOW)
        conn.commit()
    return ctx


def _run(ctx, lang=Language.EN, **kw):
    rid = generate.enqueue(ctx, ReportParams(report_type=WK, lang=lang, **kw), trigger="manual", schedule_id=None,
                           now=NOW)
    generate.run_queued(ctx, now=NOW)
    with ctx.db() as conn:
        return store.get(conn, rid)


def _html(ctx, row):
    return next((ctx.paths.reports_dir / str(row.id) / f).read_text() for f in row.files if f.endswith(".html"))


def test_lightweight_pulls_once_and_the_chapters_have_content(tmp_path, pce):
    ctx = _light(tmp_path)
    row = _run(ctx)
    assert row.status is ReportStatus.DONE, (row.error_key, row.error_detail)
    starts = [p["start_date"] for p in pce.payloads]
    # one pull: it starts the baseline's 30 days before the period (further back than the previous period) and
    # asks for no window twice
    assert datetime.fromisoformat(min(starts)) == row.period_start - timedelta(days=30)
    assert len(starts) == len(set(starts))
    assert list(ondemand.ondemand_dir(ctx.paths).iterdir()) == []
    pb = sum(r["num_connections"] for r in od.ROWS if r["policy_decision"] == "potentially_blocked")
    values = {k["key"]: k["value"] for k in row.kpis}
    assert values["pb_connections"] == pb and values["new_connections"] == len(od.ROWS)
    assert values["new_alerts"] == 1 and values["vens_not_online"] == 1 and values["provisions"] == 1
    assert "Potentially Blocked connections; " in row.conclusion
    page = dom(_html(ctx, row))
    assert page.one("id", "makeup").find("figure") and page.one("id", "apps").text()
    assert page.find_attr("id", "detections") == []  # lightweight mode runs no detector
    assert "queried from the PCE when the report was made" in page.text()
    assert "could not be had from the PCE" not in page.text()


def test_when_the_pce_cannot_give_the_traffic_the_report_is_still_made(tmp_path, pce):
    pce.fail = True
    ctx = _light(tmp_path)
    row = _run(ctx)
    assert row.status is ReportStatus.DONE, (row.error_key, row.error_detail)
    values = {k["key"]: k["value"] for k in row.kpis}
    assert values["pb_connections"] is None and values["new_connections"] is None
    assert values["new_alerts"] == 1 and values["vens_not_online"] == 1 and values["provisions"] == 1
    # the second sentence form: no traffic number, and no "could not be computed"
    assert row.conclusion == ("Alerts this period: 1; VENs out of contact now: 1; "
                              "policy provisions (draft changes made live): 1.")
    page = dom(_html(ctx, row))
    text = page.text()
    assert "The traffic of this period could not be had from the PCE: the query to the PCE failed" in text
    assert "no traffic to evaluate the rules" not in text and "No traffic in this period" not in text
    assert "Nothing in this report needs action" not in text
    top = page.one("data-role", "top-actions")
    assert "The traffic could not be had from the PCE, so the rules were not evaluated. See “" in top.text()
    assert [a.attrs["href"] for a in top.find("a")][-1] == "#findings" and len(page.find_attr("id", "findings")) == 1
    for sid in ("apps", "makeup"):  # one sentence each, and no table
        assert not page.one("id", sid).find("table"), sid
        assert "could not be had from the PCE" in page.one("id", sid).text(), sid
    assert len(page.one("id", "makeup").find("figure")) == 3  # the alerts and the VENs stand


def test_the_failed_pull_as_a_document(tmp_path, pce):
    """The same case read from the document: what each output renders."""
    pce.fail = True
    ctx = _light(tmp_path)
    doc = finish(_build(ctx))
    assert [s.id for s in doc.sections] == ["apps", "makeup", "detail", "findings"]
    assert [type(b) for b in _section(doc, "apps").blocks] == [TextBlock]
    assert "Connections by decision" not in [t.title for _, t in doc.tables()]
    # the critical and high findings too (6.19.0): the rules did not run, so their count is not known — never 0
    for key in ("pb_connections", "new_connections", "critical_high_findings"):
        assert _kpi(doc, key).value is None and "could not be had from the PCE" in _kpi(doc, key).note
    assert any("could not be had from the PCE" in line for line in doc.data_quality)
    assert [f.action_code for f in doc.findings] == ["ven_offline"]  # the VENs' finding stands
    from illumio_ops.domain.conclusion import conclusion
    from illumio_ops.i18n import translate
    said = conclusion(doc, lambda key, params: translate(Language.EN, key, params))
    assert said.startswith("Alerts this period: ")  # the sentence without the traffic numbers
    todo = to_do(doc)
    assert todo.nothing is False and todo.top and "so the rules were not evaluated. See “Rules not evaluated”" in todo.held
    assert "could not be had from the PCE, so the rules were not evaluated" in render_email(doc, tz=UTC).text
    zh = finish(_build(ctx, lang=Language.ZH_TW))
    assert to_do(zh).held == "流量向 PCE 取不到，所以規則沒有評估。見〈未評估的規則〉。"
    assert _section(zh, "apps").blocks[0].paragraphs == ("這段期間的流量向 PCE 取不到：向 PCE 查詢失敗。",)
    # the PCE's own error is said once, in the data notes
    assert sum("traffic query poll failed" in line for line in doc.data_quality) == 1
    assert "poll failed" not in " ".join(k.note or "" for k in doc.kpis)


def test_a_pce_that_returns_nothing_at_all_is_said_as_not_had_not_as_no_traffic(tmp_path, pce):
    """A period older than what the PCE keeps comes back empty, the month before it too: that is not "0 connections
    would be blocked"."""
    pce.rows = []
    doc = finish(_build(_light(tmp_path)))
    assert _kpi(doc, "pb_connections").value is None and _kpi(doc, "new_connections").value is None
    assert "the PCE returned no flow for this period" in _section(doc, "apps").blocks[0].paragraphs[0]
    assert "findings" in [s.id for s in doc.sections] and to_do(doc).nothing is False
    assert "so the rules were not evaluated" in to_do(doc).held


def test_a_pull_with_older_flows_and_none_in_the_period_is_a_period_without_traffic(tmp_path, pce):
    """The PCE answered and still keeps traffic older than the period: the period holds none, and the report says
    that — not that the PCE could not give it."""
    pce.rows = [od.raw(1, day=1)]  # in the baseline's month, before the previous period
    doc = finish(_build(_light(tmp_path)))
    assert _kpi(doc, "pb_connections").value is None and _kpi(doc, "pb_connections").note == "No traffic in this period."
    assert _kpi(doc, "new_connections").value == 0
    assert "could not be had" not in " ".join(doc.data_quality)
    assert to_do(doc).held.startswith("No traffic in this period matches this report")


def test_a_long_pce_error_is_cut_with_a_mark(tmp_path, pce, monkeypatch):
    pce.fail = True
    monkeypatch.setattr(weekly_overview, "DETAIL_MAX", 20)
    doc = _build(_light(tmp_path))
    note = next(line for line in doc.data_quality if line.startswith("The error from the PCE query"))
    assert note.endswith("…") and len(note.split("): ", 1)[1]) == 21 and "test the connection" in note


def test_a_pull_that_stops_at_its_row_limit_still_has_the_period(tmp_path, pce, monkeypatch):
    """6.30.0: a new lightweight install's first overview had no traffic at all — a month of baseline, read first, had
    used up the row limit. The period is read first; the previous one's numbers are what is left out, with why."""
    monkeypatch.setattr(ondemand, "ONDEMAND_MAX_ROWS", 5)  # the period's four and one of the days before it
    pce.rows = [od.raw(8, day=18), od.raw(9, day=14, port=22, decision="potentially_blocked"), *od.ROWS]
    doc = finish(_build(_light(tmp_path)))
    pb = _kpi(doc, "pb_connections")
    assert (pb.value, pb.previous) == (5, None) and _kpi(doc, "critical_high_findings").value is not None
    assert _kpi(doc, "new_connections").value == 4 and "Baseline" in _kpi(doc, "new_connections").note
    said = " ".join(doc.data_quality)
    assert "This period was read first; traffic from before 2026-10-18" in said
    assert "the previous one was not read whole" in _section(doc, "apps").blocks[-1].paragraphs[0]
    assert "could not be had" not in said and "PCE returned no flow" not in said
    assert doc.notes_shown >= 1 and "Reading stopped at" in doc.data_quality[0]


def test_a_period_over_the_row_limit_by_itself_says_from_where_it_was_not_read(tmp_path, pce, monkeypatch):
    monkeypatch.setattr(ondemand, "ONDEMAND_MAX_ROWS", 2)
    pce.rows = [od.raw(1, day=20), od.raw(2, day=21), od.raw(3, day=25, port=22, decision="potentially_blocked")]
    doc = finish(_build(_light(tmp_path)))
    assert _kpi(doc, "pb_connections").value == 0
    assert any("traffic from 2026-10-22" in q and "A shorter period" in q for q in doc.data_quality)
    assert any("incomplete" in c for c in doc.caveats)  # said on the first page too


def test_before_the_inventory_is_collected_no_ven_is_said_to_be_in_contact(tmp_path, pce):
    """6.30.0: "VENs out of contact now: 0" on a new install that had not read one host."""
    from illumio_ops.domain.conclusion import brief, conclusion
    ctx = configured_ctx(tmp_path, mode="lightweight")
    doc = finish(_build(ctx))
    ven = _kpi(doc, "vens_not_online")
    assert ven.value is None and "has not been collected yet" in ven.note
    assert "not known yet" in _kpi(doc, "critical_high_findings").note
    assert all(t.rows == () for _, t in doc.tables() if t.title in ("VENs by state", "Managed hosts by enforcement mode"))
    assert "No VEN is out of contact now." not in [t.empty_text for _, t in doc.tables()]
    todo = to_do(doc)
    assert todo.nothing is False and todo.pending == ("VEN status",)
    def tr(key, params):
        return translate(Language.EN, key, params)
    assert conclusion(doc, tr).endswith("The VENs' status is not known yet: the inventory has not been collected.")
    assert brief(doc, tr).endswith("VEN status not known yet")
    pce.fail = True
    doc = finish(_build(ctx))
    assert conclusion(doc, tr) == ("Alerts this period: 0. The VENs' status is not known yet: the inventory has not been "
                                   "collected.") and brief(doc, tr) == "0 alerts, VEN status not known yet"
    from illumio_ops.store.flowdb import ingest_state
    with ctx.flows().connect() as conn:  # collected, and there is none: that is a 0
        ingest_state.mark_ok(conn, "inventory", NOW, watermark=NOW, rows=0)
    assert _kpi(_build(ctx), "vens_not_online").value == 0


def test_the_alerts_are_counted_as_alerts_and_how_many_went_out_is_said_beside_them(tmp_path):
    """6.30.0: "58 alerts sent" were 5 notifications and 53 records."""
    ctx = configured_ctx(tmp_path)
    for i in range(3):
        alert(ctx, START + timedelta(days=1, hours=i))
    with ctx.db() as conn:
        ids = [r[0] for r in conn.execute("SELECT id FROM alerts ORDER BY id")]
        conn.execute("UPDATE alert_deliveries SET status = 'sent' WHERE alert_id = ?", (ids[0],))
        conn.execute("UPDATE alerts SET notify = 0 WHERE id = ?", (ids[1],))
        conn.commit()
    k = _kpi(_build(ctx), "new_alerts")
    assert (k.label, k.value) == ("Alerts this period", 3)
    assert k.note.startswith("Notifications went out for 1; 1 was only recorded; 1 was not sent (waiting, failed, "
                             "no channel, in a maintenance window, or below the channel's lowest severity).")
    with ctx.db() as conn:
        conn.execute("UPDATE alerts SET notify = 0 WHERE id = ?", (ids[2],))
        conn.commit()
    assert _kpi(_build(ctx, lang=Language.ZH_TW), "new_alerts").note.startswith("1 則發出了通知，2 則只記錄。")


def test_on_a_pull_the_previous_period_is_given_only_when_the_pce_reaches_back_over_it(tmp_path, pce):
    """A pulled store counts its whole range as collected, whatever the PCE still keeps."""
    doc = _build(_light(tmp_path))  # the PCE's first record is of 10-22: nothing says it keeps the week before
    assert _kpi(doc, "pb_connections").value is not None and _kpi(doc, "pb_connections").previous is None
    assert _kpi(doc, "new_connections").previous is None
    apps = " ".join(p for b in _section(doc, "apps").blocks if isinstance(b, TextBlock) for p in b.paragraphs)
    for sid, said in (("apps", apps), ("notes", " ".join(doc.data_quality))):  # and it says why, in the PCE's terms
        assert "The PCE returned no flow from before the previous period began" in said, sid
        assert "not collected whole" not in said
    pce.rows = [*od.ROWS, od.raw(9, day=5), od.raw(10, day=15, port=22, decision="potentially_blocked", conns=2)]
    doc = _build(_light(tmp_path / "b"))
    # "new" also needs the baseline: the PCE's oldest record is 15 days before the period, not 30
    assert _kpi(doc, "pb_connections").previous == 2 and _kpi(doc, "new_connections").previous is None
    pce.rows.append(od._september(11, 21))
    doc = _build(_light(tmp_path / "c"))
    assert _kpi(doc, "pb_connections").previous == 2 and _kpi(doc, "new_connections").previous == 1


def test_on_a_pull_a_previous_period_the_pce_keeps_by_the_week_is_not_compared(tmp_path, pce):
    """Lab 26.2 and SaaS 26.30, 2026-11-14: traffic older than about two weeks comes back as records running Monday
    to Sunday that hold the week's count. A count of the previous period would be of whole weeks (on the SaaS box:
    ten days' connections given as the seven before), so none is given and the chapters say why."""
    week = od.raw(10, day=13, port=22, decision="potentially_blocked", conns=70)
    week["timestamp_range"]["last_detected"] = "2026-10-19T23:55:00Z"
    pce.rows = [*od.ROWS, od.raw(9, day=5), week]
    doc = _build(_light(tmp_path))
    assert _kpi(doc, "pb_connections").value == 5 and _kpi(doc, "pb_connections").previous is None
    assert _kpi(doc, "new_connections").previous is None
    apps = " ".join(p for b in _section(doc, "apps").blocks if isinstance(b, TextBlock) for p in b.paragraphs)
    for sid, said in (("apps", apps), ("notes", " ".join(doc.data_quality))):
        assert "records longer than a day (the longest spans 7 days)" in said, sid
        assert "The PCE returned no flow" not in said and "not collected whole" not in said
    assert not any("counted whole, so" in q for q in doc.data_quality)  # this period's are records of a day
    assert not any("by the week" in c for c in doc.caveats)


def test_a_period_the_pce_keeps_by_the_week_says_its_counts_are_of_whole_records(tmp_path, pce):
    """Any report read from the PCE: a record of the period that spans a week is counted whole, and a data note
    says so."""
    week = od.raw(3, port=22, decision="potentially_blocked", conns=70)
    week["timestamp_range"].update(first_detected="2026-10-19T00:05:00Z", last_detected="2026-10-25T23:55:00Z")
    pce.rows = [*od.ROWS[:2], week]
    doc = _build(_light(tmp_path))
    assert _kpi(doc, "pb_connections").value == 70
    assert any("records longer than a day (the longest spans 7 days)" in q and "counted whole" in q
               for q in doc.data_quality)
    # and the first page says so, before any other caveat: every traffic number on it counts whole weeks (6.18.3)
    assert doc.caveats[0].startswith("The PCE keeps this period's traffic by the week (the longest record spans 7 days)")


def test_a_pce_switched_during_the_pull_fails_the_report(tmp_path, pce, monkeypatch):
    """Not a report of PCE A's alerts and PCE B's traffic, and not "the traffic could not be had" either."""
    ctx = _light(tmp_path)
    real, switched = pce.__call__, []

    def query(client, payload, **kw):
        if not switched:
            switched.append(1)
            ctx.settings.update(ctx.settings.current().revision,
                                lambda d: d["pce"].update(url="https://other.example.com:8443"))
            ctx.flows().reset()
        return real(client, payload, **kw)
    monkeypatch.setattr(ondemand, "run_traffic_query", query)
    row = _run(ctx)
    assert switched and row.status is ReportStatus.FAILED and row.error_key == "rpt_err_pce_switched"
    assert row.files == []


def test_full_mode_reads_its_own_store_and_asks_the_pce_nothing(tmp_path, pce):
    ctx = configured_ctx(tmp_path, mode="full")
    with ctx.flows().connect() as conn:
        upsert_flows(conn, [normalize_flow(r) for r in od.ROWS], origin=DataOrigin.INGEST, now=NOW)
    row = _run(ctx)
    assert row.status is ReportStatus.DONE and pce.payloads == []
    pb = sum(r["num_connections"] for r in od.ROWS if r["policy_decision"] == "potentially_blocked")
    assert {k["key"]: k["value"] for k in row.kpis}["pb_connections"] == pb


def test_a_week_with_no_traffic_in_the_store_says_no_traffic_not_that_the_pce_failed(tmp_path, pce):
    doc = finish(_build(configured_ctx(tmp_path, mode="full")))
    assert _kpi(doc, "pb_connections").value is None and _kpi(doc, "pb_connections").note == "No traffic in this period."
    assert to_do(doc).held.startswith("No traffic in this period matches this report")
    assert [s.id for s in doc.sections] == ["apps", "detail", "findings", "nothing"]
    assert "No traffic in this period." in _section(doc, "apps").blocks[-1].paragraphs


# ── how the type is registered ───────────────────────────────────────────────────────────────────────────────

def test_the_reports_page_leads_with_it_as_a_type_that_pulls_on_demand(tmp_path):
    ctx = configured_ctx(tmp_path, mode="lightweight")
    entries = views.catalog(ctx).entries
    first = entries[0]
    assert first.report_type is WK and first.tier == "common" and first.mode == "on_demand"
    assert first.available and not first.accepts_filter and first.ui_group == "operations"
    assert views.COMMON[0] is WK
    assert {e.report_type for e in entries if e.tier == "common"} == set(views.COMMON) and len(views.COMMON) == 5
    assert first.max_lookback == 90 and first.formats == ["html", "xlsx"]
    # the first day the picker offers is one the request is not refused for
    settings = ctx.settings.current()
    ok = ReportParams(report_type=WK, period_from=first.earliest_day, period_to=first.earliest_day + timedelta(days=6))
    assert generate.refusal(settings, ok, now=datetime.now(UTC)) is None


def test_a_period_past_its_lookback_and_a_filter_are_refused(tmp_path):
    from illumio_ops.domain.filter import FlowCondition
    settings = configured_ctx(tmp_path, mode="lightweight").settings.current()
    day = NOW.date()
    assert generate.refusal(settings, ReportParams(report_type=WK, lookback_days=90), now=NOW) is None
    far = ReportParams(report_type=WK, period_from=day - timedelta(days=120), period_to=day - timedelta(days=114))
    assert generate.refusal(settings, far, now=NOW) == "rpt_err_lookback_beyond_retention"
    cond = FlowCondition.model_validate({"decisions": ["blocked"]})
    assert generate.refusal(settings, ReportParams(report_type=WK, filter=cond), now=NOW) == "rpt_err_filter_not_supported"
    assert ReportParams(report_type=WK).lookback_days == 7


def test_events_read_from_the_archive_leave_the_traffic_the_installs(tmp_path):
    """A period that starts before the events kept: the generator builds from the archive's store of events, which
    holds no traffic — the traffic, the inventory and the alerts are still read from the install."""
    from illumio_ops.services.collect.archive import run_archive
    from illumio_ops.services.collect.retention import run_retention
    from illumio_ops.store.flowdb.events import upsert_events
    from tests.services.reports.test_audit import event as audit_event

    def make(path, archive):
        ctx = configured_ctx(path)
        ctx.settings.update(ctx.settings.current().revision, lambda d: (
            d["collection"]["retention"].update({"flow_days": 30, "event_days": 3, "rollup_days": 30,
                                                 "baseline_days": 30}),
            d["collection"]["archive"].update({"enabled": archive, "retention_days": 0}),
            d["display"].update({"timezone": "UTC", "language": "en"})))
        _inventory(ctx, [host("recent", online=0, hb=timedelta(days=3)), host("fine")])
        with ctx.flows().connect() as conn:
            upsert_flows(conn, [normalize_flow(r) for r in od.ROWS], origin=DataOrigin.INGEST, now=NOW)
            upsert_events(conn, [audit_event("sec_policy.create", START + timedelta(days=1), user="alice")],
                          origin=DataOrigin.INGEST, now=NOW)
            conn.commit()
        run_archive(ctx, now=NOW)
        run_retention(ctx, now=NOW)
        return {k["key"]: k["value"] for k in _run(ctx).kpis}
    with_archive, without = make(tmp_path / "a", True), make(tmp_path / "b", False)
    assert with_archive["provisions"] == 1 and without["provisions"] is None  # the event is in the archive only
    for key in ("pb_connections", "new_connections", "vens_not_online", "new_alerts"):
        assert with_archive[key] == without[key], key
    assert with_archive["pb_connections"] == sum(r["num_connections"] for r in od.ROWS
                                                 if r["policy_decision"] == "potentially_blocked")


def test_only_a_registered_reason_changes_what_the_first_page_says_of_rules_that_did_not_run():
    """The first page reads the reason from the rules table's own words — and only a sentence registered as one
    (finish.NOT_RUN_REASONS): any other empty rules table still reads as "no traffic in the period"."""
    from illumio_ops.services.reports import findings
    from illumio_ops.services.reports.finish import NOT_RUN_REASONS
    from tests.services.reports.conftest import make_doc
    same = {"title": "Rules not evaluated", "intro": "", "table_title": "t", "evaluated": False}
    with pytest.raises(ValueError, match="registered"):
        findings.unevaluated_section([], Language.EN, **same, not_run_key="rpt_no_flows")
    for key in NOT_RUN_REASONS:
        doc = make_doc(sections=findings.unevaluated_section([], Language.EN, **same, not_run_key=key))
        assert to_do(doc).held == f"{translate(Language.EN, key, {})} See “Rules not evaluated”."
    plain = make_doc(sections=findings.unevaluated_section([], Language.EN, **same))
    assert to_do(plain).held == "No traffic in this period matches this report, so the rules were not evaluated; see “Rules not evaluated”."


def test_how_many_alerts_went_out_is_not_said_to_make_the_week_better_or_worse(full):
    """6.19.2 reader test: 0 -> 3 system alerts read as "riskier than last week" (.135), 620 fewer as "better" (.106).
    The alert counts keep their previous value in the table; the first page's comparison leaves them out."""
    from illumio_ops.services.reports.render_html import compared
    doc = _build(full)
    assert {_kpi(doc, key).better for key in ("new_alerts", "critical_high_alerts")} == {"neutral"}
    said = compared(doc)
    assert all(_kpi(doc, key).label not in said for key in ("new_alerts", "critical_high_alerts"))


def test_the_charts_draw_the_tables_numbers_and_the_flows_without_a_decision(full):
    """Each chart draws the numbers of its table (in the XLSX); the bar of decisions also draws
    the connections without one (a whole of the decided ones alone would hide them)."""
    from illumio_ops.domain.report import RankBlock, ShareBlock
    doc = _build(full)
    decisions, sev, state, modes = [b for b in _section(doc, "makeup").blocks if isinstance(b, (ShareBlock, RankBlock))]
    assert [p.value for p in sev.parts] == [r[1] for r in _table(doc, "rpt_wk_tbl_alerts_severity").rows]
    assert [p.tone for p in sev.parts] == ["crit", "high", "warn-soft", "neutral"]
    assert [p.value for p in state.parts] == [r[1] for r in _table(doc, "rpt_wk_tbl_ven_state").rows]
    assert [p.value for p in modes.parts] == [r[1] for r in _table(doc, "rpt_wk_tbl_modes").rows]
    totals = flow_totals(full, FilterSpec(start=START, end=END))
    assert [p.value for p in decisions.parts[:-1]] == [r[1] for r in _table(doc, "rpt_wk_tbl_decisions").rows]
    assert decisions.parts[-1].tone == "none" and decisions.parts[-1].value == totals.undecided.connections


def test_the_decisions_bar_draws_the_connections_without_a_decision(tmp_path):
    from illumio_ops.domain.report import ShareBlock
    from tests.services.reports.test_findings import undecided_sample
    ctx = configured_ctx(tmp_path)
    undecided_sample(ctx)
    totals = flow_totals(ctx, FilterSpec(start=START, end=END))
    assert totals.undecided.connections > 0
    bar = next(b for b in _section(_build(ctx), "makeup").blocks if isinstance(b, ShareBlock))
    assert (bar.parts[-1].tone, bar.parts[-1].value) == ("none", totals.undecided.connections)
    assert sum(p.value for p in bar.parts) == sum(d.connections for d in totals.decided()) + totals.undecided.connections
