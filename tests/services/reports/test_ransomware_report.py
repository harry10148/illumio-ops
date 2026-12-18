"""The ransomware protection report (P5b-2 Task 4, spec §6.5.6): the PCE's judgement as stored, the three action
lists, each host's breakdown with contradictions flagged and left out of the ranking, the allow rules behind the
deductions for the top hosts, and the trend from the daily snapshots."""
import json
from datetime import UTC, datetime

import pytest

from illumio_ops.domain.report import BarBlock, TableBlock, TextBlock
from illumio_ops.domain.values import Language, ReportType, Severity
from illumio_ops.services.analysis.ransomware import HostRansomware
from illumio_ops.services.reports import ransomware_report
from illumio_ops.services.reports.registry import BuildInput, ReportParams
from illumio_ops.store.flowdb import analysis
from tests.services.collect.conftest import configured_ctx

NOW = datetime(2026, 10, 27, 1, 0, tzinfo=UTC)
START, END = datetime(2026, 10, 20, tzinfo=UTC), datetime(2026, 10, 27, tzinfo=UTC)


def svc(name, port, *, severity="critical", state="unprotected", status="listening", traffic="priority",
        coverage=0.0, sources=3):
    return {"name": name, "port": port, "proto": 6, "severity": severity, "category": "admin",
            "protection_state": state, "port_status": status, "active_policy": "allowed",
            "weight": {"critical": 40, "high": 30}.get(severity, 20), "coverage": coverage,
            "contribution": 0.0, "traffic": traffic, "recent_sources": sources}


def hostrow(name, *, pce=10.0, computed=10.0, contradiction=False, services=(), mode="selective"):
    return {"href": f"/orgs/1/workloads/{name}", "hostname": name, "enforcement_mode": mode,
            "pce_percent": pce, "pce_exposure": "critical", "computed_percent": computed, "approximate": True,
            "contradiction": contradiction, "services": list(services)}


def item(host, name, port, *, sources=3):
    return {"host": f"/orgs/1/workloads/{host}", "hostname": host, "name": name, "port": port, "proto": 6,
            "severity": "critical", "weight": 40, "recent_sources": sources}


def _result(ctx, result):
    with ctx.flows().connect() as conn:
        analysis.write_result(conn, "ransomware", params={}, at=NOW, result=result)
        conn.commit()


def _std(ctx, n_priority=1):
    _result(ctx, {"unsupported": False, "contradictions": 1,
                  "priority": [item(f"p{i}", "SMB", 445) for i in range(n_priority)],
                  "safe_to_block": [item("idle", "RDP", 3389, sources=0)],
                  "suspicious": [item("odd", "WinRM", 5985)],
                  "hosts": [hostrow("bad", computed=5.0, services=[svc("SMB", 445)]),
                            hostrow("good", computed=90.0, services=[svc("RDP", 3389, state="protected_closed")]),
                            hostrow("liar", pce=0.0, computed=100.0, contradiction=True,
                                    services=[svc("SMB", 445, state="protected_open")])]})


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    c = configured_ctx(tmp_path)
    monkeypatch.setattr(ransomware_report, "host_ransomware", lambda ctx, href, **kw: HostRansomware.model_construct(
        breakdown=None, allow_rules={}, allow_status={}))
    return c


def _build(ctx, lang=Language.EN):
    return ransomware_report.ransomware_content(BuildInput(
        ctx=ctx, params=ReportParams(report_type=ReportType.SECURITY_RISK), start=START, end=END, lang=lang, tz=UTC,
        now=NOW, pce_label="pce"))


def _section(doc, sid):
    return next(s for s in doc.sections if s.id == sid)


def _tables(doc, sid):
    return [b for b in _section(doc, sid).blocks if isinstance(b, TableBlock)]


def _texts(doc):
    return " ".join([*(s.intro or "" for s in doc.sections),
                      *(p for s in doc.sections for b in s.blocks if isinstance(b, TextBlock) for p in b.paragraphs)])


def test_three_lists_from_analysis(ctx):
    _std(ctx)
    doc = _build(ctx)
    assert _tables(doc, "rw_priority")[0].rows[0][:3] == ("p0", "SMB", "445/TCP")
    assert _tables(doc, "rw_safe")[0].rows[0][:2] == ("idle", "RDP")
    assert _tables(doc, "rw_suspicious")[0].rows[0][:2] == ("odd", "WinRM")
    k = {x.key: x.value for x in doc.kpis}
    assert (k["rw_priority"], k["rw_safe_to_block"], k["rw_suspicious"], k["rw_contradictions"], k["rw_rated_hosts"]) == (1, 1, 1, 1, 3)


def test_contradiction_flagged_not_ranked(ctx):
    _std(ctx)
    rows = _tables(_build(ctx), "rw_hosts")[0].rows
    assert [r[0] for r in rows] == ["bad", "good", "liar"]  # ranked by computed share; the contradiction last
    assert rows[2][-2] and not rows[0][-2]  # the flag; the explanation is last


def test_allow_rules_top_hosts_only(ctx, monkeypatch):
    _std(ctx, n_priority=25)
    asked = []

    def fake(ctx_, href, **kw):
        asked.append(href)
        return HostRansomware.model_construct(breakdown=None, allow_rules={"445/6": []}, allow_status={"445/6": "ok"})
    monkeypatch.setattr(ransomware_report, "host_ransomware", fake)
    _build(ctx)
    assert len(asked) == 20 and kw_ok(asked)


def kw_ok(asked):
    return asked[0] == "/orgs/1/workloads/p0"


def test_allow_lookup_error_not_clean(ctx, monkeypatch):
    _std(ctx)
    monkeypatch.setattr(ransomware_report, "host_ransomware", lambda ctx_, href, **kw: HostRansomware.model_construct(
        breakdown=None, allow_rules={"445/6": []}, allow_status={"445/6": "error"}))
    row = _tables(_build(ctx), "rw_allow")[0].rows[0]
    assert "could not" in row[-1].lower()

    def boom(*a, **k):
        raise RuntimeError("PCE down")
    monkeypatch.setattr(ransomware_report, "host_ransomware", boom)
    row = _tables(_build(ctx), "rw_allow")[0].rows[0]
    assert "could not" in row[-1].lower()


def test_trend_from_snapshots(ctx):
    _std(ctx)
    with ctx.flows().connect() as conn:
        for day, state in (("2026-10-21", "unprotected"), ("2026-10-22", "protected_open")):
            conn.execute("INSERT INTO ransomware_snapshot_daily (day, workload_href, name, port, proto, severity, "
                         "protection_state, port_status) VALUES (?, '/orgs/1/workloads/bad', 'SMB', 445, 6, 'critical', ?, "
                         "'listening')", (day, state))
        conn.execute("INSERT INTO org_risk_snapshot_daily (day, summary_json) VALUES ('2026-10-26', ?)",
                     (json.dumps({"ransomware": {"ransomware_protection_coverage_percent": 42.5}}),))
        conn.commit()
    doc = _build(ctx)
    bars = dict(next(b for b in _section(doc, "rw_trend").blocks if isinstance(b, BarBlock)).points)
    assert bars["2026-10-21"] == 0.0 and bars["2026-10-22"] == 100.0 and bars["2026-10-20"] is None
    assert "42.5%" in " ".join([*doc.data_quality, _texts(doc)])


def test_not_computed_and_unsupported_say_so(tmp_path, ctx):
    """6.6.0: nothing computed — no chapter and no number. Since 6.20.0 the security risk report says why, once,
    naming its number and these chapters (test_security_risk): the part itself adds no line."""
    doc = _build(ctx)
    assert doc.sections == () and doc.kpis == () and doc.data_quality == ()
    assert doc.findings_pending == ("ransomware analysis",)
    _result(ctx, {"unsupported": True})
    doc = _build(ctx)
    assert doc.sections == () and doc.kpis == () and doc.data_quality == ()
    assert doc.findings_pending == ("ransomware analysis",)


def test_without_kept_traffic_the_unprotected_services_are_one_list(ctx):
    """6.6.0 (.135, lightweight mode): no traffic sorts the unprotected services, so the three lists were three empty
    panels and three zeros. They are one list and one number; with traffic the three lists are back."""
    unknown = {**svc("SMB", 445), "traffic": "unknown"}
    _result(ctx, {"unsupported": False, "contradictions": 0, "priority": [], "safe_to_block": [], "suspicious": [],
                  "hosts": [hostrow("a", computed=5.0, services=[unknown, {**svc("RDP", 3389), "traffic": "unknown"}]),
                            hostrow("b", computed=90.0, services=[svc("RDP", 3389, state="protected_closed", coverage=1.0)])]})
    doc = _build(ctx)
    ids = [s.id for s in doc.sections]
    assert "rw_unprotected" in ids and not {"rw_priority", "rw_safe", "rw_suspicious"} & set(ids)
    assert "rw_allow" not in ids  # no fix-first list to look allow rules up for (6.20.0, .135)
    assert [r[:3] for r in _tables(doc, "rw_unprotected")[0].rows] == [("RDP", "3389/TCP", "Critical"),
                                                                    ("SMB", "445/TCP", "Critical")]
    keys = {k.key: k.value for k in doc.kpis}
    assert keys["rw_unprotected"] == 2 and "rw_contradictions" in keys
    assert not {"rw_priority", "rw_safe_to_block", "rw_suspicious"} & set(keys)
    _std(ctx)
    assert {"rw_priority", "rw_safe", "rw_suspicious"} <= {s.id for s in _build(ctx).sections}


def test_the_one_list_is_by_service_and_nothing_speaks_of_three_lists(ctx):
    """6.6.0 acceptance (.135): 1,808 rows in host order, "the first 100", under a guide to three lists that were
    not there. One row per service, the most severe and most widespread first; the words fit what is shown."""
    def unknown(name, port, severity):
        return {**svc(name, port, severity=severity), "traffic": "unknown"}
    hosts = [hostrow(n, computed=5.0, services=[unknown("Telnet", 23, "medium"), unknown("SMB", 445, "critical")])
             for n in ("a", "b", "c")]
    hosts.append(hostrow("d", computed=5.0, services=[unknown("VNC", 5900, "high"), unknown("RPC", 135, "critical")]))
    _result(ctx, {"unsupported": False, "contradictions": 0, "priority": [], "safe_to_block": [], "suspicious": [],
                  "hosts": hosts})
    doc = _build(ctx)
    table = _tables(doc, "rw_unprotected")[0]
    assert list(table.rows) == [("SMB", "445/TCP", "Critical", 3), ("RPC", "135/TCP", "Critical", 1),
                                ("VNC", "5900/TCP", "High", 1), ("Telnet", "23/TCP", "Medium", 3)]
    assert table.total_rows == 4 and table.limit_note is None
    words = " ".join([*doc.data_quality, *(s.intro or "" for s in doc.sections),
                      *(str(c) for r in _tables(doc, "how")[0].rows for c in r)]).lower()
    assert "three lists" not in words and "fix first" not in " ".join(r[0] for r in _tables(doc, "how")[0].rows).lower()
    _std(ctx)
    assert "the lists add the last 30 days" in " ".join(_build(ctx).data_quality).lower()


def test_zh_tw_builds(ctx):
    _std(ctx)
    assert _build(ctx, Language.ZH_TW).title


# ── readable (2026-10-29: customers could not read the scores; keep them, explain them) ──────────────────────

def test_how_to_read_explains_the_numbers(ctx):
    _std(ctx)
    doc = _build(ctx)
    assert doc.sections[0].id == "how"
    terms = {r[0] for r in _tables(doc, "how")[0].rows}
    assert {"PCE score", "Computed from its services (approximate)", "The two scores differ"} <= terms


def test_each_host_says_what_its_numbers_mean(ctx):
    _std(ctx)
    rows = {r[0]: r for r in _tables(_build(ctx), "rw_hosts")[0].rows}
    assert "1 ransomware-risk service unprotected" in rows["bad"][-1] and "SMB" in rows["bad"][-1]
    assert "protected" in rows["good"][-1].lower()
    assert "Selective" in rows["liar"][-1] and "Deny Rule" in rows["liar"][-1]  # why, and how to raise it


def test_protection_states_in_words(ctx):
    _std(ctx)
    states = {r[5] for r in _tables(_build(ctx), "rw_hosts")[1].rows}
    assert states <= {"Unprotected", "Protected", "Unknown"}


def test_summary_finding_for_services_in_use(ctx):
    _std(ctx, n_priority=2)
    [f, *rest] = _build(ctx).findings
    assert "2" in f.title and "Fix first" in f.action
    assert f.action_code == "rw_priority" and f.action_short and f.what == ""
    assert {x.action_code for x in rest} <= {"rw_unsorted", "rw_safe"} and all(x.action_short for x in rest)


def test_host_explanation_names_few_services_once(ctx):
    """Lab 2026-10-29: 24 names with S-SSH twice (TCP and UDP) in one cell."""
    many = [svc(f"S-{i}", 1000 + i) for i in range(8)] + [svc("S-0", 2000)]
    _result(ctx, {"unsupported": False, "contradictions": 0, "priority": [], "safe_to_block": [], "suspicious": [],
                  "hosts": [hostrow("big", services=many)]})
    text = _tables(_build(ctx), "rw_hosts")[0].rows[0][-1]
    assert text.count("S-0") == 1 and "S-7" not in text and "and 3 more" in text


def test_exposure_in_words(ctx):
    _result(ctx, {"unsupported": False, "contradictions": 0, "priority": [], "safe_to_block": [], "suspicious": [],
                  "hosts": [{**hostrow("ok", services=[svc("RDP", 3389, state="protected_closed")]),
                             "pce_exposure": "fully_protected"}]})
    assert _tables(_build(ctx), "rw_hosts")[0].rows[0][3] == "Fully protected"


def test_contradiction_with_nothing_unprotected_reads(ctx):
    _std(ctx)
    liar = {r[0]: r for r in _tables(_build(ctx), "rw_hosts")[0].rows}["liar"][-1]
    assert "—" not in liar and "go by the pce score" in liar.lower()


def test_unprotected_with_unknown_traffic_is_a_finding(ctx):
    """Lightweight mode keeps no traffic: unprotected services cannot be sorted into the lists, which stay empty;
    the summary must not say there is nothing to handle."""
    _result(ctx, {"unsupported": False, "contradictions": 0, "priority": [], "safe_to_block": [], "suspicious": [],
                  "hosts": [hostrow("dev", services=[svc("SMB", 445, traffic="unknown", sources=None),
                                                     svc("RDP", 3389, traffic="unknown", sources=None)])]})
    [f] = _build(ctx).findings
    assert "2" in f.title and "alert or full mode" in f.action
    assert f.action_code == "rw_unsorted" and "alert or full mode" in f.action_short


def test_host_explanation_does_not_point_to_empty_lists(ctx):
    """With no traffic to sort by, the services are in no list: the explanation says so instead of sending the
    reader to "Fix first"."""
    _result(ctx, {"unsupported": False, "contradictions": 0, "priority": [], "safe_to_block": [], "suspicious": [],
                  "hosts": [hostrow("dev", services=[svc("SMB", 445, traffic="unknown", sources=None)])]})
    text = _tables(_build(ctx), "rw_hosts")[0].rows[0][-1]
    assert "Fix first" not in text and "traffic" in text


def test_unenforced_host_says_the_vendor_counts_nothing(ctx):
    """User 2026-10-29: the vendor counts only Selective or Full hosts; a Visibility Only host scores 0 for that."""
    _result(ctx, {"unsupported": False, "contradictions": 0, "priority": [], "safe_to_block": [], "suspicious": [],
                  "hosts": [hostrow("vis", pce=0.0, computed=0.0, mode="visibility_only",
                                    services=[svc("RDP", 3389, state="protected_closed")])]})
    text = _tables(_build(ctx), "rw_hosts")[0].rows[0][-1]
    assert "Visibility Only" in text and "Selective or Full" in text


def test_full_host_gap_not_explained_as_selective(ctx):
    """Review #7: only a Selective host's gap is the Deny Rule coverage; a Full host's is a disagreement."""
    _result(ctx, {"unsupported": False, "contradictions": 1, "priority": [], "safe_to_block": [], "suspicious": [],
                  "hosts": [hostrow("f", pce=0.0, computed=100.0, contradiction=True, mode="full",
                                    services=[svc("RDP", 3389, state="protected_closed")])]})
    text = _tables(_build(ctx), "rw_hosts")[0].rows[0][-1]
    assert "move it to Full" not in text and "PCE console" in text


def test_services_that_take_nothing_off_a_score_are_left_to_the_xlsx(ctx):
    """6.6.0 Task 5 (.106: 200 rows, every one 0.0): the HTML prints the services that lower a score; the table —
    and so the XLSX — still holds every row."""
    from illumio_ops.services.reports.render_html import render_html
    lowering = {**svc("SMB", 445), "contribution": 12.5}
    _result(ctx, {"unsupported": False, "contradictions": 0, "priority": [item("a", "SMB", 445)], "safe_to_block": [],
                  "suspicious": [], "hosts": [hostrow("a", computed=5.0, services=[svc("RDP", 3389), lowering,
                                                                                    svc("WinRM", 5985)])]})
    doc = _build(ctx)
    table = _tables(doc, "rw_hosts")[1]
    assert [r[1] for r in table.rows] == ["SMB", "RDP", "WinRM"] and table.html_rows == 1
    html = render_html(doc, tz=UTC)
    assert "the other 2 contribute 0" in html and "5985/TCP" not in html  # the row is in the XLSX only
    _result(ctx, {"unsupported": False, "contradictions": 0, "priority": [item("a", "SMB", 445)], "safe_to_block": [],
                  "suspicious": [], "hosts": [hostrow("a", computed=5.0, services=[svc("RDP", 3389)])]})
    doc = _build(ctx)
    table = _tables(doc, "rw_hosts")[1]
    assert len(table.rows) == 1 and table.html_rows == 0
    html = render_html(doc, tz=UTC)
    assert "None of the 1 service takes" in html and 'data-role="xlsx-only"' in html
    alone = render_html(doc, tz=UTC, xlsx=False)  # 6.20.1: no XLSX made, still only the count
    assert "None of the 1 service takes" in alone and "3389/TCP" not in alone and 'data-role="rows-summarized"' in alone


def test_without_an_xlsx_the_services_that_take_nothing_off_a_score_are_still_only_counted(ctx):
    """6.20.1 (an HTML-only security risk report on .106 printed 200 service rows, every one 0.0): with no XLSX made the
    HTML lists the services that lower a score and counts the rest, and points at no sheet."""
    from illumio_ops.services.reports.render_html import render_html
    lowering = {**svc("SMB", 445), "contribution": 12.5}
    _result(ctx, {"unsupported": False, "contradictions": 0, "priority": [item("a", "SMB", 445)], "safe_to_block": [],
                  "suspicious": [], "hosts": [hostrow("a", computed=5.0, services=[svc("RDP", 3389), lowering,
                                                                                    svc("WinRM", 5985)])]})
    html = render_html(_build(ctx), tz=UTC, xlsx=False)
    body = html.split("</style>")[-1]
    assert "445/TCP" in body and "3389/TCP" not in body and "5985/TCP" not in body
    assert "the other 2 contribute 0" in body and "no XLSX was made" not in body


def test_a_port_nothing_runs_on_and_nobody_reached_is_not_in_use_not_unknown(ctx):
    """.106 2026-12-09: 1,016 of 1,122 unprotected services were the PCE's "inactive" with no source in the whole
    watched period, and the report said nobody could tell whether they were used. Known: not in use. Only a
    service without traffic data (sources None) or without a port status stays "cannot tell"."""
    idle = svc("SMB", 445, status="inactive", traffic="unknown", sources=0)
    idle_rdp = svc("RDP", 3389, status="inactive", traffic="unknown", sources=0)
    no_status = svc("WinRM", 5985, status=None, traffic="unknown", sources=0)
    _result(ctx, {"unsupported": False, "contradictions": 0, "priority": [item("p", "SSH", 22)], "safe_to_block": [],
                  "suspicious": [],
                  "hosts": [hostrow("busy", services=[svc("SSH", 22)]),
                            hostrow("quiet", services=[idle, idle_rdp]),
                            hostrow("odd", services=[no_status])]})
    doc = _build(ctx)
    by_code = {f.action_code: f for f in doc.findings}
    assert by_code["rw_idle"].title == ("2 PCE-rated ransomware-risk services are unprotected, with no program "
                                        "running on the port")
    assert by_code["rw_idle"].severity is Severity.LOW
    assert "1" in by_code["rw_unsorted"].title  # only the one with no port status cannot be told
    assert [r[0] for r in _tables(doc, "rw_idle")[0].rows] == ["RDP", "SMB"]  # same severity and hosts: by name
    explained = {r[0]: r[-1] for r in _tables(doc, "rw_hosts")[0].rows}
    assert "nothing runs on the ports" in explained["quiet"] and "no traffic kept" not in explained["quiet"]
    # still in no list, for the reason the data gives: no port status (6.18.3; 6.18.2 said "no traffic kept")
    assert "the PCE did not say whether anything runs on the ports" in explained["odd"]
    assert "no traffic kept" not in explained["odd"]
    assert explained["busy"].startswith("1 ransomware-risk service unprotected (SSH)")
    terms = [r[0] for r in _tables(doc, "how")[0].rows]
    assert "Unprotected but not in use" in terms


def test_a_host_with_some_idle_services_names_the_ones_in_use(ctx):
    """.106: a host with 70 unprotected services, 2 of them in use, was sent to "Fix first" for all 70."""
    services = [svc("SSH", 22), *(svc(f"S{i}", 1000 + i, status="inactive", traffic="unknown", sources=0)
                                   for i in range(3))]
    _result(ctx, {"unsupported": False, "contradictions": 0, "priority": [item("mixed", "SSH", 22)],
                  "safe_to_block": [], "suspicious": [], "hosts": [hostrow("mixed", services=services)]})
    text = _tables(_build(ctx), "rw_hosts")[0].rows[0][-1]
    assert text == ("4 ransomware-risk services unprotected, 3 of them not in use (see “Unprotected but not in "
                    "use”); find the others (SSH) for this host in “Fix first”, “Safe to block now” and “Suspicious”.")


def test_all_services_idle_on_a_full_install_is_not_the_lightweight_one_list(ctx):
    """With every unprotected service idle there are no lists to fill, but traffic was kept: the report may not
    say it was not (the one list is for an install that keeps none)."""
    _result(ctx, {"unsupported": False, "contradictions": 0, "priority": [], "safe_to_block": [], "suspicious": [],
                  "hosts": [hostrow("quiet", services=[svc("SMB", 445, status="inactive", traffic="unknown",
                                                           sources=0)])]})
    doc = _build(ctx)
    assert "unprotected" not in {s.id for s in doc.sections} and "rw_idle" in {s.id for s in doc.sections}
    assert [f.action_code for f in doc.findings] == ["rw_idle"]
    assert "keeps no traffic" not in " ".join(doc.data_quality)


@pytest.mark.parametrize(("mode", "services", "says"), [
    # nobody connected, but the PCE gave no port status: not "no traffic kept" on a full install (6.18.3)
    ("full", [svc("SMB", 445, traffic="unknown", sources=0, status=None)],
     "Nobody connected in the last 30 days, but the PCE did not say whether anything runs on the ports"),
    ("full", [svc("SMB", 445, traffic="unknown", sources=None)],
     "The last 30 days of traffic are not all collected (a gap, or collection just started)"),
    ("lightweight", [svc("SMB", 445, traffic="unknown", sources=None)], "no traffic kept"),
    ("full", [svc("SMB", 445, traffic="unknown", sources=None),
              svc("RDP", 3389, traffic="unknown", sources=0, status=None)],
     "Some lack the last 30 days of traffic, for others the PCE did not say"),
])
def test_why_a_service_is_in_no_list_is_the_reason_the_data_gives(tmp_path, monkeypatch, mode, services, says):
    c = configured_ctx(tmp_path, mode=mode)
    monkeypatch.setattr(ransomware_report, "host_ransomware", lambda ctx, href, **kw: HostRansomware.model_construct(
        breakdown=None, allow_rules={}, allow_status={}))
    _result(c, {"unsupported": False, "contradictions": 0, "priority": [], "safe_to_block": [], "suspicious": [],
                "hosts": [hostrow("dev", services=services)]})
    text = _tables(_build(c), "rw_hosts")[0].rows[0][-1]
    assert says in text
    if mode == "full":
        assert "no traffic kept" not in text


def test_no_sentence_counts_the_lists(ctx):
    """6.18.2 added a fourth list ("Not in use"): a sentence counting them went stale; none counts them."""
    _std(ctx)
    for lang in (Language.EN, Language.ZH_TW):
        doc = _build(ctx, lang)
        words = " ".join([*doc.data_quality, *(s.intro or "" for s in doc.sections),
                          *(str(c) for r in _tables(doc, "how")[0].rows for c in r)])
        assert "three lists" not in words and "三份清單" not in words and "四份清單" not in words


def test_empty_allow_and_trend_say_what_the_data_shows(ctx):
    """6.20.0, .106 and .135: every service's decision was "blocked_no_rule", so no allow rule was looked up, and the
    allow-rule table said "No service on the fix-first list" beside a list of services; every day's snapshot gave 0%,
    and the trend said "No daily snapshot". Each empty block now says what the data shows."""
    _std(ctx)
    with ctx.flows().connect() as conn:
        for day in ("2026-10-21", "2026-10-22"):
            conn.execute("INSERT INTO ransomware_snapshot_daily (day, workload_href, name, port, proto, severity, "
                         "protection_state, port_status) VALUES (?, '/orgs/1/workloads/bad', 'SMB', 445, 6, 'critical', "
                         "'unprotected', 'listening')", (day,))
        conn.commit()
    doc = _build(ctx)
    allow = next(b for b in _section(doc, "rw_allow").blocks if isinstance(b, TableBlock))
    assert not allow.rows and "neither Allowed nor Potentially Blocked" in (allow.empty_text or "")
    trend = next(b for b in _section(doc, "rw_trend").blocks if isinstance(b, BarBlock))
    assert trend.empty_text == "On every day with a snapshot, 0% of critical and high ransomware-risk services were protected."
    # no fix-first list, no snapshot: the plain reasons
    _std(ctx, n_priority=0)
    with ctx.flows().connect() as conn:
        conn.execute("DELETE FROM ransomware_snapshot_daily")
        conn.commit()
    doc = _build(ctx)
    allow = next(b for b in _section(doc, "rw_allow").blocks if isinstance(b, TableBlock))
    assert allow.empty_text == "No service on the fix-first list."
    trend = next(b for b in _section(doc, "rw_trend").blocks if isinstance(b, BarBlock))
    assert trend.empty_text == "No daily snapshot in this period."


def test_the_row_counts_the_html_gives_for_a_long_table_have_thousands_separators(ctx):
    """6.20.1 (.106): "1,122 services take nothing off a score ... 1122 rows, in the XLSX file's sheet": one note, two
    ways of writing one number."""
    from illumio_ops.services.reports.render_html import render_html
    _result(ctx, {"unsupported": False, "contradictions": 0, "priority": [], "safe_to_block": [], "suspicious": [],
                  "hosts": [hostrow("a", computed=5.0, services=[svc(f"S{i}", 1000 + i) for i in range(1122)])]})
    body = render_html(_build(ctx), tz=UTC).split("</style>")[-1]
    note = body.split('data-role="xlsx-only">')[1].split("</p>")[0]
    assert "None of the 1,122 services" in note and "1,122 rows, in the XLSX" in note and "1122" not in note
