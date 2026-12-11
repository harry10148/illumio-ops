"""The unmanaged-address part of the merged new-connections report."""
from datetime import UTC, datetime

import pytest

from illumio_ops.domain.report import TableBlock
from illumio_ops.domain.values import Language, ReportType
from illumio_ops.services.reports import unmanaged
from illumio_ops.services.reports.new_connections import build_new_connections
from illumio_ops.services.reports.registry import BuildInput, ReportParams
from tests.services.collect.conftest import configured_ctx

NOW = datetime(2026, 10, 27, 1, 0, tzinfo=UTC)
START, END = datetime(2026, 10, 20, tzinfo=UTC), datetime(2026, 10, 27, tzinfo=UTC)
W = "/orgs/1/workloads/{}"


def _inp(ctx):
    return BuildInput(ctx=ctx, params=ReportParams(report_type=ReportType.NEW_CONNECTIONS), start=START,
                      end=END, lang=Language.EN, tz=UTC, now=NOW, pce_label="pce")


def _rollup(ctx, rows):
    with ctx.flows().connect() as conn:
        conn.executemany(
            "INSERT INTO flow_rollup_daily (day, src_key, dst_key, port, proto, policy_decision, initiator_user, "
            "initiator_process, connections, flow_records, bytes_in, bytes_out, bytes_known_records) "
            "VALUES (?, ?, ?, ?, 6, ?, '', '', ?, 1, 0, 0, 0)", rows)
        conn.commit()


@pytest.fixture
def ctx(tmp_path):
    c = configured_ctx(tmp_path)
    _rollup(c, [
        ("2026-10-21", "ip:10.5.5.5", W.format("a"), 445, "allowed", 10),       # private, inbound, admin port
        ("2026-10-22", "ip:10.5.5.5", W.format("b"), 3389, "potentially_blocked", 4),
        ("2026-10-22", "ip:10.5.5.5", W.format("c"), 80, "allowed", 2),
        ("2026-10-23", W.format("a"), "ip:10.5.5.5", 53, "allowed", 7),         # also outbound: both
        ("2026-10-23", W.format("a"), "ip:8.8.8.8", 53, "allowed", 30),         # public, outbound
        ("2026-10-24", "ip:10.6.6.6", W.format("a"), 443, "allowed", 1),        # private, one peer
        ("2026-10-24", "ip:10.7.7.7", "ip:10.8.8.8", 443, "unknown", 5),        # neither end managed: ignored
        ("2026-10-15", "ip:10.9.9.9", W.format("a"), 22, "allowed", 3),         # previous period
    ])
    return c


def _table(doc, sid):
    return next(b for s in doc.sections if s.id == sid for b in s.blocks if isinstance(b, TableBlock))


def test_unmanaged_rollup_grouping(ctx):
    rows = {r[0]: r for r in _table(build_new_connections(_inp(ctx)), "unm_all").rows}
    assert set(rows) == {"10.5.5.5", "8.8.8.8", "10.6.6.6"}
    r = rows["10.5.5.5"]
    assert r[1] == "Private" and r[2] == "Both directions" and r[3] == 3 and r[4] == 23
    assert r[5].startswith("445/TCP") and r[6] == "Allowed (a rule allows it), Potentially Blocked"


def test_private_vs_public(ctx):
    rows = {r[0]: r for r in _table(build_new_connections(_inp(ctx)), "unm_all").rows}
    assert rows["8.8.8.8"][1] == "Public" and rows["8.8.8.8"][2] == "Managed hosts connect to it"


def test_ven_candidates_need_three_peers(ctx):
    table = _table(build_new_connections(_inp(ctx)), "unm_candidates")
    assert [r[0] for r in table.rows] == ["10.5.5.5"]
    assert table.host_keys == {"address": ("ip:10.5.5.5",)} and table.host_section == "connections"


def test_ven_candidates_exclude_addresses_that_cannot_be_hosts(ctx):
    invalid = ("0.0.0.0", "::", "224.0.0.1", "ff02::1", "127.0.0.1", "::1", "255.255.255.255")
    rows = [("2026-10-21", f"ip:{address}", f"/orgs/1/workloads/peer-{i}", 443, "allowed", 1)
            for address in (*invalid, "not-an-ip") for i in range(3)]
    _rollup(ctx, rows)
    candidates = _table(build_new_connections(_inp(ctx)), "unm_candidates")
    assert [row[0] for row in candidates.rows] == ["10.5.5.5", "not-an-ip"]
    assert candidates.total_rows == 2


def test_ven_candidates_exclude_known_broadcast_and_keep_unknown_network_broadcast(tmp_path):
    c = configured_ctx(tmp_path)
    _rollup(c, [("2026-10-21", f"ip:{address}", f"/orgs/1/workloads/peer-{i}", 443, "allowed", 1)
                for address in ("192.168.20.254", "192.168.20.255") for i in range(3)])
    with c.flows().connect() as conn:
        conn.execute("INSERT INTO workloads (href, managed, fetched_at, networks_json) VALUES (?, 1, 'x', ?)",
                     (W.format("network-known"), '["192.168.20.30/24"]'))
        conn.commit()
    candidates = _table(build_new_connections(_inp(c)), "unm_candidates")
    assert [row[0] for row in candidates.rows] == ["192.168.20.254"]
    c = configured_ctx(tmp_path / "unknown-network")
    _rollup(c, [("2026-10-21", "ip:192.168.20.255", f"/orgs/1/workloads/peer-{i}", 443, "allowed", 1)
                for i in range(3)])
    candidates = _table(build_new_connections(_inp(c)), "unm_candidates")
    assert [row[0] for row in candidates.rows] == ["192.168.20.255"]


def test_admin_port_sources(ctx):
    rows = _table(build_new_connections(_inp(ctx)), "unm_admin").rows
    assert [r[0] for r in rows] == ["10.5.5.5"] and "445/TCP" in rows[0][2] and "3389/TCP" in rows[0][2]


def test_kpis_and_previous_window(ctx):
    from illumio_ops.domain.values import IngestSource
    from illumio_ops.store.flowdb import ingest_state
    with ctx.flows().connect() as conn:
        ingest_state.add_coverage(conn, IngestSource.TRAFFIC, START - (END - START), END)
    k = {x.key: x for x in build_new_connections(_inp(ctx)).kpis}
    assert (k["unm_total"].value, k["unm_total"].previous) == (3, 1)
    assert (k["unm_private"].value, k["unm_private"].previous) == (2, 1)
    assert (k["unm_admin_sources"].value, k["unm_admin_sources"].previous) == (1, 1)
    assert (k["unm_public"].value, k["unm_public"].previous) == (1, 0)


def test_shared_coverage_lines_are_kept_once(ctx, monkeypatch):
    from illumio_ops.services.reports import new_connections
    from illumio_ops.services.reports.generate import CoverageText

    coverage = CoverageText(lines=("shared coverage line",), caveats=("shared coverage caveat",))
    monkeypatch.setattr(new_connections, "coverage_text", lambda *args, **kwargs: coverage)
    monkeypatch.setattr(unmanaged, "coverage_text", lambda *args, **kwargs: coverage)
    doc = build_new_connections(_inp(ctx))
    assert doc.data_quality.count("shared coverage line") == 1
    assert doc.caveats == coverage.caveats


def test_limit_disclosed(ctx, monkeypatch):
    monkeypatch.setattr(unmanaged, "ROW_LIMIT", 2)
    t = _table(build_new_connections(_inp(ctx)), "unm_all")
    assert len(t.rows) == 2 and t.total_rows == 3 and t.limit_note


def test_empty_period_says_why(ctx):
    inp = BuildInput(**{**_inp(ctx).__dict__, "start": datetime(2026, 9, 1, tzinfo=UTC),
                        "end": datetime(2026, 9, 8, tzinfo=UTC)})
    t = _table(build_new_connections(inp), "unm_all")
    assert t.rows == () and t.empty_text


def test_outbound_management_port_is_not_an_inbound_use(tmp_path):
    """Review: a managed host connecting to U on 445 made U look like it used 445 into managed hosts."""
    c = configured_ctx(tmp_path)
    _rollup(c, [("2026-10-21", "ip:10.4.4.4", W.format("a"), 443, "allowed", 3),
                ("2026-10-21", W.format("b"), "ip:10.4.4.4", 445, "allowed", 3)])
    doc = build_new_connections(_inp(c))
    assert _table(doc, "unm_admin").rows == () and doc.findings == ()


def test_admin_peers_count_only_admin_targets(tmp_path):
    c = configured_ctx(tmp_path)
    _rollup(c, [("2026-10-21", "ip:10.4.4.4", W.format("a"), 22, "allowed", 3),
                ("2026-10-21", "ip:10.4.4.4", W.format("b"), 443, "allowed", 3)])
    [row] = _table(build_new_connections(_inp(c)), "unm_admin").rows
    assert row[3] == 1  # only a was reached on a management port


def test_previous_none_when_previous_period_not_collected(ctx):
    from illumio_ops.domain.values import IngestSource
    from illumio_ops.store.flowdb import ingest_state
    with ctx.flows().connect() as conn:
        ingest_state.add_coverage(conn, IngestSource.TRAFFIC, START, END)
    assert all(k.previous is None for k in build_new_connections(_inp(ctx)).kpis)


def test_findings_run_from_the_highest_severity_down(tmp_path):
    # 2026-11-10 report review: the findings read medium, medium, high - ordered by hosts reached, not by severity.
    c = configured_ctx(tmp_path)
    _rollup(c, [("2026-10-21", "ip:10.4.4.4", W.format(h), 22, "allowed", 3) for h in "abc"]
            + [("2026-10-21", "ip:10.4.4.5", W.format(h), 22, "allowed", 3) for h in "ab"]
            + [("2026-10-21", "ip:8.8.4.4", W.format("a"), 22, "allowed", 3)])
    doc = build_new_connections(_inp(c))
    assert [f.severity.value for f in doc.findings] == ["high", "medium", "medium"]
    assert "8.8.4.4" in doc.findings[0].title and "10.4.4.4" in doc.findings[1].title
    # one thing to do for the three endpoints (the findings rules' "unmanaged"), naming the first two
    from illumio_ops.domain.actions import group_actions
    assert all(f.action_code == "unmanaged" and f.action_short for f in doc.findings)
    (action,) = group_actions(doc.findings)
    assert action.focus == ("8.8.4.4 reaches 1 managed hosts on management ports.", "10.4.4.4 reaches 3 managed hosts on management ports.")


def test_overlapping_new_admin_connection_has_one_high_finding(tmp_path):
    from tests.services.reports.test_new_connections import _baseline

    ctx = configured_ctx(tmp_path)
    seen = datetime(2026, 10, 21, 12, tzinfo=UTC)
    _rollup(ctx, [("2026-10-21", "ip:8.8.8.8", W.format("a"), 445, "allowed", 1)])
    _baseline(ctx, [("ip:8.8.8.8", W.format("a"), 445, seen, "allowed")])
    findings = build_new_connections(_inp(ctx)).findings
    assert len(findings) == 1 and findings[0].severity.value == "high"
    assert "8.8.8.8" in findings[0].title


def test_partial_finding_overlap_recounts_remaining_pairs(tmp_path):
    from tests.services.reports.test_new_connections import _baseline

    ctx = configured_ctx(tmp_path)
    seen = datetime(2026, 10, 21, 12, tzinfo=UTC)
    _rollup(ctx, [("2026-10-21", "ip:8.8.8.8", W.format("a"), 445, "allowed", 1)])
    _baseline(ctx, [("ip:8.8.8.8", W.format("a"), 445, seen, "allowed"),
                    ("ip:203.0.113.10", W.format("b"), 445, seen, "allowed")])
    finding = next(f for f in build_new_connections(_inp(ctx)).findings if f.action_code == "new_connections")
    assert finding.title.startswith("1 new 445/TCP")
    assert "203.0.113.10" in finding.what and "8.8.8.8" not in finding.what


def test_findings_are_capped_at_eight_after_severity_ordering(ctx):
    from tests.services.reports.test_new_connections import _baseline

    ports = (20001, 20002, 20003, 20004, 20005)
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["lateral"].update(
        extra_admin_ports=[{"port": p, "proto": 6} for p in ports]))
    seen = datetime(2026, 10, 21, 12, tzinfo=UTC)
    _baseline(ctx, [(f"ip:198.51.100.{i}", W.format("a"), port, seen, "allowed")
                    for i, port in enumerate(ports, start=10)])
    _rollup(ctx, [("2026-10-21", f"ip:10.20.0.{i}", W.format("a"), 445, "allowed", 1)
                  for i in range(1, 6)])
    findings = build_new_connections(_inp(ctx)).findings
    assert len(findings) == 8
    assert [f.severity.value for f in findings] == sorted(
        (f.severity.value for f in findings), key={"critical": 0, "high": 1, "medium": 2, "low": 3}.get)
    assert all(f.action_code == "new_connections" for f in findings[:5])


def test_shared_address_space_is_not_called_private(tmp_path):
    # 100.64.0.0/10 (RFC 6598) is carrier shared space: not public, and not a private address either.
    c = configured_ctx(tmp_path)
    _rollup(c, [("2026-10-21", "ip:100.64.1.9", W.format("a"), 443, "allowed", 3),
                ("2026-10-21", "ip:169.254.3.3", W.format("a"), 443, "allowed", 3),
                ("2026-10-21", "ip:192.168.1.9", W.format("a"), 443, "allowed", 3)])
    doc = build_new_connections(_inp(c))
    rows = {r[0]: r[1] for r in _table(doc, "unm_all").rows}
    assert rows == {"100.64.1.9": "Shared (100.64.0.0/10)", "169.254.3.3": "Other non-public",
                    "192.168.1.9": "Private"}
    kpi = next(k for k in doc.kpis if k.key == "unm_private")
    assert kpi.value == 3 and kpi.label == "Unmanaged addresses (non-public)"



def test_a_multicast_group_is_not_called_public(tmp_path):
    # 239.255.255.250 (SSDP on the local network) is "global" to Python: it headed the public list on .135 (2026-12-11)
    c = configured_ctx(tmp_path)
    _rollup(c, [("2026-10-21", W.format("a"), "ip:239.255.255.250", 1900, "allowed", 3),
                ("2026-10-21", W.format("a"), "ip:ff02::fb", 5353, "allowed", 3),
                ("2026-10-21", W.format("a"), "ip:8.8.8.8", 53, "allowed", 3)])
    doc = build_new_connections(_inp(c))
    rows = {r[0]: r[1] for r in _table(doc, "unm_all").rows}
    assert rows == {"239.255.255.250": "Multicast (to a group of devices, not one host)",
                    "ff02::fb": "Multicast (to a group of devices, not one host)", "8.8.8.8": "Public"}
    assert [r[0] for r in _table(doc, "unm_public").rows] == ["8.8.8.8"]
    k = {x.key: x.value for x in doc.kpis}
    assert (k["unm_public"], k["unm_private"]) == (1, 2)

def test_the_long_lists_are_counted_in_the_html_and_whole_in_the_xlsx(ctx):
    """6.6.0 Task 5 (.106: an 18,000-pixel page): the list of every address and of every public one are sorted by
    the sections above them; the HTML gives the count and the first public ones, the tables keep every row."""
    from illumio_ops.services.reports.render_html import render_html
    _rollup(ctx, [("2026-10-21", f"ip:8.8.{i}.1", "/orgs/1/workloads/a", 443, "allowed", 1) for i in range(30)])
    doc = build_new_connections(_inp(ctx))
    every, public = _table(doc, "unm_all"), _table(doc, "unm_public")
    assert len(every.rows) >= 30 and every.html_rows == 0 and len(public.rows) >= 30 and public.html_rows == 20
    html = render_html(doc, tz=UTC)
    assert f"{len(every.rows)} unmanaged addresses are not listed row by row" in html
    assert sum(f"8.8.{i}.1<" in html for i in range(30)) <= 20  # at most the listed public ones
