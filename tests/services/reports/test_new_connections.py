"""The new connections report (P5a Task 4): connections first seen in the period, against the baseline."""
from datetime import UTC, datetime, timedelta

import pytest

from illumio_ops.domain.report import TableBlock
from illumio_ops.domain.values import Language, ReportType
from illumio_ops.services.reports import new_connections
from illumio_ops.services.reports.new_connections import build_new_connections
from illumio_ops.services.reports.registry import BuildInput, ReportParams
from illumio_ops.store.flowdb import workloads
from tests.services.collect.conftest import configured_ctx

NOW = datetime(2026, 10, 27, 1, 0, tzinfo=UTC)
START, END = datetime(2026, 10, 20, tzinfo=UTC), datetime(2026, 10, 27, tzinfo=UTC)
A, DB = "/orgs/1/workloads/a", "/orgs/1/workloads/db"


def _inp(ctx):
    return BuildInput(ctx=ctx, params=ReportParams(report_type=ReportType.NEW_CONNECTIONS), start=START, end=END,
                      lang=Language.EN, tz=UTC, now=NOW, pce_label="pce")


def _baseline(ctx, rows):
    with ctx.flows().connect() as conn:
        conn.executemany("INSERT INTO connection_baseline (src_key, dst_key, port, proto, first_seen, last_seen, "
                         "last_decision) VALUES (?, ?, ?, ?, ?, ?, ?)",
                         [(s, d, p, 6, f.isoformat(), (f + timedelta(hours=1)).isoformat(), dec)
                          for s, d, p, f, dec in rows])
        conn.commit()


@pytest.fixture
def ctx(tmp_path):
    c = configured_ctx(tmp_path)
    c.settings.update(c.settings.current().revision,
                      lambda d: d["lateral"].update(critical_assets=[{"key": "app", "value": "Finance"}]))
    from illumio_ops.store.flowdb.labels import label_set_id
    with c.flows().connect() as conn:
        fin = label_set_id(conn, (("app", "Finance"),))
        workloads.replace_inventory(conn, [workloads.WorkloadRow(
            href=h, hostname=n, name=None, managed=1, enforcement_mode="selective", visibility_level=None,
            os_id=None, ven_version=None, ven_href=None, label_set=ls, online=1, risk_exposure=None,
            risk_percent=None, risk_updated_at=None, fetched_at="x") for h, n, ls in ((A, "app-01", None),
                                                                                    (DB, "fin-db-01", fin))])
    d = datetime(2026, 10, 22, tzinfo=UTC)
    _baseline(c, [
        (A, DB, 3389, d, "allowed"),                       # admin, to a critical asset
        (A, DB, 8080, d, "potentially_blocked"),           # to a critical asset
        ("ip:10.9.9.9", A, 445, d, "unknown"),             # admin, from an unmanaged source
        (A, "ip:10.1.1.1", 443, d, "allowed"),
        (A, "ip:10.1.1.2", 443, datetime(2026, 10, 15, tzinfo=UTC), "allowed"),   # previous period
        (A, "ip:10.1.1.3", 22, datetime(2026, 10, 1, tzinfo=UTC), "allowed"),     # older: not new
    ])
    return c


def _tables(doc, sid):
    return [b for s in doc.sections if s.id == sid for b in s.blocks if isinstance(b, TableBlock)]


def test_counts_and_previous_window(ctx):
    _covered(ctx, START - (END - START), END)
    k = {x.key: x for x in build_new_connections(_inp(ctx)).kpis}
    assert (k["new"].value, k["new"].previous) == (4, 1)
    assert (k["admin"].value, k["admin"].previous) == (2, 0)
    assert (k["critical"].value, k["critical"].previous) == (2, 0)
    assert (k["unmanaged_source"].value, k["unmanaged_source"].previous) == (1, 0)


def test_no_critical_asset_omits_kpi_and_conclusion_number(ctx):
    from illumio_ops.domain.conclusion import conclusion
    from illumio_ops.i18n import translate

    ctx.settings.update(ctx.settings.current().revision, lambda d: d["lateral"].update(critical_assets=[]))
    doc = build_new_connections(_inp(ctx))
    assert "critical" not in {k.key for k in doc.kpis}
    assert any("no “into critical assets” number" in line for line in doc.data_quality)
    sentence = conclusion(doc, lambda key, params: translate(doc.lang, key, params))
    assert "into critical assets" not in sentence and "unmanaged sources: 1" in sentence


def test_admin_class_and_last_decision_in_rows(ctx):
    table = _tables(build_new_connections(_inp(ctx)), "worth")[2]
    rows = {(r[0], r[1], r[2]): r for r in table.rows}
    rdp = rows[("app-01", "fin-db-01", "3389/TCP")]
    assert rdp[3] == "Remote execution" and rdp[6] == "Allowed (a rule allows it)"
    assert rows[("10.9.9.9", "app-01", "445/TCP")][3] == "Remote execution"
    assert rows[("app-01", "10.1.1.1", "443/TCP")][3] == ""


def test_service_and_destination_rankings(ctx):
    doc = build_new_connections(_inp(ctx))
    by_service, by_dst = _tables(doc, "where")
    assert ("fin-db-01", 2) in [(r[0], r[1]) for r in by_dst.rows]
    assert {r[0] for r in by_service.rows} == {"3389/TCP", "8080/TCP", "445/TCP", "443/TCP"}


def test_admin_section_lists_only_admin(ctx):
    admin = _tables(build_new_connections(_inp(ctx)), "worth")[1]
    assert {r[2] for r in admin.rows} == {"3389/TCP", "445/TCP"}


def test_accumulating_baseline_note(ctx):
    doc = build_new_connections(_inp(ctx))
    by_key = {k.key: k for k in doc.kpis}
    assert all(by_key[k].note and "Baseline" in by_key[k].note
               for k in ("new", "admin", "critical", "unmanaged_source"))  # baseline 0 days
    assert all(by_key[k].note is None for k in ("unm_total", "unm_private", "unm_admin_sources", "unm_public"))


def test_limit_disclosed(ctx, monkeypatch):
    monkeypatch.setattr(new_connections, "ROW_LIMIT", 3)
    table = _tables(build_new_connections(_inp(ctx)), "worth")[2]
    assert len(table.rows) == 3 and table.total_rows == 4 and "4" in table.limit_note


def test_empty_period_says_why(ctx):
    inp = _inp(ctx)
    inp = BuildInput(**{**inp.__dict__, "start": datetime(2026, 9, 1, tzinfo=UTC),
                        "end": datetime(2026, 9, 8, tzinfo=UTC)})
    table = _tables(build_new_connections(inp), "worth")[2]
    assert table.rows == () and table.empty_text


def test_index_exists_after_migration(ctx):
    with ctx.flows().connect() as conn:
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'ix_baseline_first'").fetchone()


def test_findings_critical_first_then_unmanaged(ctx):
    f = build_new_connections(_inp(ctx)).findings
    assert [x.severity.value for x in f] == ["high", "medium"]
    # 6.6.0: one finding per service and kind, counting its connections and naming them in the evidence
    assert f[0].title == "1 new 3389/TCP management connection" and f[0].what == "Connections: app-01 → fin-db-01."
    assert f[0].why == "A management port into a critical asset that the baseline never saw."
    assert "10.9.9.9" in f[1].what and f[1].why.startswith("A host without a VEN (an address, or an unmanaged workload")
    assert f[0].action_focus == "The earliest is app-01 → fin-db-01."


def test_new_connections_of_three_services_are_one_thing_to_do(ctx):
    """Stage 3a: one finding per service, one thing to do for all of them — the first page names it once."""
    from illumio_ops.domain.actions import top_actions
    d = datetime(2026, 10, 23, tzinfo=UTC)
    _baseline(ctx, [(A, DB, 22, d, "allowed"), (A, DB, 5985, d, "allowed")])
    found = build_new_connections(_inp(ctx)).findings
    assert len(found) == 4 and all(f.action_code == "new_connections" and f.action_short for f in found)
    (action,), more = top_actions(found)
    assert more == 0 and action.findings == (0, 1, 2, 3)
    assert {found[i].title.split(" new ")[1].split(" ")[0] for i in action.findings} == {"3389/TCP", "22/TCP", "5985/TCP", "445/TCP"}
    assert action.short.startswith("Confirm with the owner that the new connections are expected;")
    assert action.focus.startswith("The earliest is ")


def _covered(ctx, start, end):
    from illumio_ops.domain.values import IngestSource
    from illumio_ops.store.flowdb import ingest_state
    with ctx.flows().connect() as conn:
        ingest_state.add_coverage(conn, IngestSource.TRAFFIC, start, end)


def test_previous_none_when_previous_period_not_collected(ctx):
    """Review: an uncollected previous period was compared as 0 (a false ▲)."""
    _covered(ctx, START, END)  # only this period
    k = {x.key: x for x in build_new_connections(_inp(ctx)).kpis}
    assert k["new"].previous is None and k["admin"].previous is None


def test_previous_kept_when_collected(ctx):
    _covered(ctx, START - (END - START), END)
    assert {x.key: x for x in build_new_connections(_inp(ctx)).kpis}["new"].previous == 1


def test_period_older_than_the_baseline_keeps_says_so(ctx):
    """Review: the baseline drops connections not seen for baseline_days, so an older period is incomplete."""
    inp = BuildInput(**{**_inp(ctx).__dict__, "start": NOW - timedelta(days=90), "end": END})
    doc = build_new_connections(inp)
    assert all(k.previous is None for k in doc.kpis)
    assert any("30 days" in q for q in doc.data_quality)


def test_dynamic_ports_and_portless_left_out_and_counted(ctx):
    d = datetime(2026, 10, 23, tzinfo=UTC)
    _baseline(ctx, [(A, "ip:10.1.1.9", 50123, d, "allowed"), (A, "ip:10.1.1.9", -1, d, "allowed")])
    doc = build_new_connections(_inp(ctx))
    assert {x.key: x for x in doc.kpis}["new"].value == 4  # the two above are not counted
    assert any("2" in q and "49152" in q for q in doc.data_quality)
    note = next(q for q in doc.data_quality if "49152" in q)
    assert "with no port reported" in note and "such as ICMP" not in note


def test_removed_workload_named_as_removed(ctx):
    d = datetime(2026, 10, 23, tzinfo=UTC)
    _baseline(ctx, [("/orgs/1/workloads/2c10dcd1-3bf6-4a7c-b441-14f549a8f1eb", A, 22, d, "allowed")])
    table = _tables(build_new_connections(_inp(ctx)), "worth")[2]
    names = {r[0] for r in table.rows}
    assert "Removed workload …a8f1eb" in names
    assert not any(n.startswith("/orgs/") for n in names)


def _gone(doc):
    return next(s for s in doc.sections if s.id == "disappeared")


def test_disappeared_connections_seen_before_not_since(ctx):
    """5.x baseline drift's vanished pairs: seen in the previous period and not seen since this one began."""
    _covered(ctx, START - (END - START), END)
    _baseline(ctx, [(A, DB, 5432, datetime(2026, 10, 14, tzinfo=UTC), "allowed"),
                    (A, DB, 50000, datetime(2026, 10, 14, tzinfo=UTC), "allowed")])  # a dynamic port: left out
    [table] = [b for b in _gone(build_new_connections(_inp(ctx))).blocks if isinstance(b, TableBlock)]
    assert {(r[0], r[1], r[2]) for r in table.rows} == {("app-01", "10.1.1.2", "443/TCP"),
                                                        ("app-01", "fin-db-01", "5432/TCP")}
    assert table.total_rows == 2


def test_disappeared_unknown_without_previous_period(ctx):
    from illumio_ops.domain.report import TextBlock
    _covered(ctx, START, END)
    blocks = _gone(build_new_connections(_inp(ctx))).blocks
    assert not any(isinstance(b, TableBlock) for b in blocks)
    assert "not collected" in " ".join(p for b in blocks if isinstance(b, TextBlock) for p in b.paragraphs)


def test_worth_orders_by_reason_and_keeps_the_other_connections_in_excel(ctx):
    d = datetime(2026, 10, 23, tzinfo=UTC)
    _baseline(ctx, [("ip:10.9.9.8", A, 443, d, "allowed"), (A, "ip:10.1.1.4", 22, d, "allowed")])
    worth, admin, every = _tables(build_new_connections(_inp(ctx)), "worth")
    assert not worth.xlsx_only and admin.xlsx_only and every.xlsx_only
    assert [r[:4] for r in worth.rows] == [
        ("Into a critical asset", "app-01", "fin-db-01", "3389/TCP"),
        ("Into a critical asset", "app-01", "fin-db-01", "8080/TCP"),
        ("Management port into a managed host", "10.9.9.9", "app-01", "445/TCP"),
        ("From an address without a VEN", "10.9.9.8", "app-01", "443/TCP"),
        ("Management port to another address", "app-01", "10.1.1.4", "22/TCP")]
    assert len(every.rows) == every.total_rows == 6


# ── the first page agrees with the list under it (6.30.0) ───────────────────────────────────────────────────

def _new(ctx, *rows):
    with ctx.flows().connect() as conn:
        conn.execute("DELETE FROM connection_baseline")
        conn.commit()
    _baseline(ctx, rows)


def test_a_management_connection_from_an_unmanaged_workload_is_a_finding(ctx):
    """.106: "nothing needs action" above seven new Potentially Blocked management connections, from a workload
    without a VEN: only sources that are a bare address were looked at."""
    from illumio_ops.domain.flows import normalize_flow
    from illumio_ops.domain.values import DataOrigin
    from illumio_ops.store.flowdb.flows import upsert_flows
    from tests.services.collect.conftest import raw_flow
    at = datetime(2026, 10, 22, tzinfo=UTC)
    raw = raw_flow(1, at, at + timedelta(minutes=5), port=22)
    raw["src"]["workload"].update(href="/orgs/1/workloads/wg", hostname="wg", managed=False)
    raw["dst"]["workload"].update(href=A, hostname="app-01", managed=True)
    _new(ctx)
    with ctx.flows().connect() as conn:
        upsert_flows(conn, [normalize_flow(raw)], origin=DataOrigin.INGEST, now=NOW)
        conn.commit()
    doc = build_new_connections(_inp(ctx))
    [f] = [f for f in doc.findings if f.action_code == "new_connections"]
    assert f.severity.value == "medium" and "wg → app-01" in f.what and "unmanaged workload of the PCE" in f.why


def test_between_managed_hosts_it_is_a_low_finding_once_the_baseline_is_full(ctx):
    at = datetime(2026, 10, 22, tzinfo=UTC)
    _new(ctx, ("/orgs/1/workloads/db", A, 22, at, "allowed"))
    assert not build_new_connections(_inp(ctx)).findings  # the baseline is not full: every connection looks new
    from illumio_ops.store.flowdb import ingest_state
    _covered(ctx, END - timedelta(days=60), END)
    with ctx.flows().connect() as conn:
        ingest_state.mark_ok(conn, "traffic", END, watermark=END, rows=1)
    [f] = build_new_connections(_inp(ctx)).findings
    assert (f.severity.value, f.why) == ("low", "A management port between two managed hosts that the baseline never saw.")


def test_without_a_finding_the_first_page_points_to_what_is_worth_a_look(ctx):
    from illumio_ops.services.reports.finish import finish
    from illumio_ops.services.reports.render_html import (
        status_words,
        to_do,
        todo_sentences,
    )
    at = datetime(2026, 10, 22, tzinfo=UTC)
    _new(ctx, (A, "ip:10.1.1.9", 22, at, "allowed"))
    doc = finish(build_new_connections(_inp(ctx)))
    todo = to_do(doc)
    [(said, section, _)] = todo_sentences(doc, todo)
    assert not doc.findings and said.startswith("No new connection meets a finding's rule; 1 is worth a look first")
    assert section.id == "worth" and status_words(doc, todo) == "1 connection worth a look"
    _new(ctx, (A, "ip:10.1.1.9", 443, at, "allowed"))
    doc = finish(build_new_connections(_inp(ctx)))
    assert todo_sentences(doc, to_do(doc))[0][0] == "Nothing in this report needs action this period."
