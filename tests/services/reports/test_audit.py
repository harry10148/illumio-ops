"""The audit report (P5b-2 Task 3): what happened on the PCE — attention items by risk, users and failed sign-ins,
policy provisions, agent security events and brute force — from the events the product collected."""
from datetime import UTC, datetime, timedelta

import pytest

from illumio_ops.domain.events import normalize_event
from illumio_ops.domain.report import BarBlock, TableBlock, TextBlock
from illumio_ops.domain.values import (
    DataOrigin,
    IngestSource,
    Language,
    ReportType,
    Severity,
)
from illumio_ops.services.reports.registry import BuildInput, ReportParams, specs
from illumio_ops.services.reports.render_html import render_html
from illumio_ops.store.flowdb import ingest_state
from illumio_ops.store.flowdb.events import upsert_events
from tests.services.collect.conftest import configured_ctx

NOW = datetime(2026, 10, 27, 1, 0, tzinfo=UTC)
START, END = datetime(2026, 10, 20, tzinfo=UTC), datetime(2026, 10, 27, tzinfo=UTC)
_n = iter(range(1, 1_000_000))


def event(event_type, at, *, user=None, system=False, ip=None, status="success", extra=None):
    i = next(_n)
    raw = {"href": f"/orgs/1/events/e{i}", "event_type": event_type, "timestamp": at.strftime("%Y-%m-%dT%H:%M:%SZ"),
           "severity": "info", "status": status,
           "created_by": {"system": {}} if system else {"user": {"href": f"/users/{user}", "username": user}}}
    if ip:
        raw["action"] = {"src_ip": ip, "api_method": "POST", "api_endpoint": "/login"}
    raw.update(extra or {})
    return normalize_event(raw)


def _write(ctx, records):
    with ctx.flows().connect() as conn:
        upsert_events(conn, records, origin=DataOrigin.INGEST, now=NOW)
        conn.commit()


def _build(ctx, lang=Language.EN):
    return specs()[ReportType.AUDIT].build(BuildInput(
        ctx=ctx, params=ReportParams(report_type=ReportType.AUDIT), start=START, end=END, lang=lang, tz=UTC, now=NOW,
        pce_label="pce"))


def _section(doc, sid):
    return next(s for s in doc.sections if s.id == sid)


def _tables(doc, sid):
    return [b for b in _section(doc, sid).blocks if isinstance(b, TableBlock)]


def _kpi(doc):
    return {k.key: k.value for k in doc.kpis}


D = datetime(2026, 10, 22, 3, tzinfo=UTC)


@pytest.fixture
def ctx(tmp_path):
    return configured_ctx(tmp_path)


def test_kpis_and_attention(ctx):
    _write(ctx, [event("agent.tampering", D, system=True), event("sec_policy.create", D, user="alice"),
                 event("sec_policy.create", D, user="bob"), event("rule_set.update", D, user="alice"),
                 event("request.authentication_failed", D, user="eve", ip="10.1.1.1", status="failure"),
                 event("request.authorization_failed", D, user="eve", ip="10.1.1.1", status="failure"),
                 event("user.sign_in", D, user="alice")])
    doc = _build(ctx)
    k = _kpi(doc)
    assert (k["total"], k["high_risk"], k["auth_failed"], k["authz_denied"], k["policy_provisions"],
            k["draft_changes"], k["agent_security"], k["actors"], k["source_ips"]) == (7, 2, 1, 1, 2, 1, 1, 3, 1)
    attention = {r[0]: r for r in _tables(doc, "attention")[0].rows}
    assert attention["An agent firewall is tampered (agent.tampering)"][1] == "High" and attention["Security policy created (sec_policy.create)"][2] == 2
    assert "user.sign_in" not in attention
    assert doc.findings[0].severity is Severity.HIGH


def test_system_actor_not_correlated(ctx):
    _write(ctx, [event("sec_policy.create", D, system=True), event("rule_set.update", D, system=True),
                 event("sec_policy.create", D, user="alice")])
    doc = _build(ctx)
    assert _kpi(doc)["actors"] == 1
    assert [r[0] for r in _tables(doc, "users")[0].rows] == ["alice"]


def test_brute_force_same_ip_30min(ctx):
    fails = [event("request.authentication_failed", D + timedelta(minutes=5 * i), user="x", ip="10.9.9.9",
                   status="failure") for i in range(5)]
    spread = [event("request.authentication_failed", D + timedelta(hours=i), user="y", ip="10.8.8.8",
                    status="failure") for i in range(5)]
    _write(ctx, fails + spread)
    rows = _tables(_build(ctx), "brute_force")[0].rows
    assert [r[0] for r in rows] == ["10.9.9.9"] and rows[0][1] == 5


def test_policy_provisions_list(ctx):
    _write(ctx, [event("sec_policy.create", D, user="alice", extra={"resource_changes": [{"resource": {"sec_policy": {
        "href": "/orgs/1/sec_policy/12", "commit_message": "open db", "workloads_affected": 64}}}]})])
    row = _tables(_build(ctx), "policy")[0].rows[0]
    assert row[1:] == ("alice", 64, "open db")


def test_trend_has_values(ctx):
    _write(ctx, [event("user.sign_in", D, user="a"), event("user.sign_in", D + timedelta(days=1), user="a")])
    bars = next(b for b in _section(_build(ctx), "types").blocks if isinstance(b, BarBlock))
    assert len(bars.points) == 7 and sum(v or 0 for _, v in bars.points) == 2


def test_no_events_says_so(ctx):
    doc = _build(ctx)
    assert all(k.value is None and k.note for k in doc.kpis)
    text = " ".join(p for s in doc.sections for b in s.blocks if isinstance(b, TextBlock) for p in b.paragraphs)
    assert "no events" in (text + " ".join(t.empty_text for s in doc.sections for t in _tables(doc, s.id))).lower()


def test_previous_period_only_when_collected(ctx):
    _write(ctx, [event("user.sign_in", D, user="a")])
    assert all(k.previous is None for k in _build(ctx).kpis)
    with ctx.flows().connect() as conn:
        ingest_state.add_coverage(conn, IngestSource.EVENTS, START - (END - START), END)
        conn.commit()
    assert {k.key: k.previous for k in _build(ctx).kpis}["total"] == 0


def test_all_kpis_rendered(ctx):
    _write(ctx, [event("user.sign_in", D, user="a")])
    doc = _build(ctx)
    html = render_html(doc, tz=UTC)
    assert len(doc.kpis) >= 9 and all(k.label in html for k in doc.kpis)


def test_zh_tw_builds(ctx):
    _write(ctx, [event("agent.tampering", D, system=True)])
    assert _build(ctx, Language.ZH_TW).title


def test_provision_as_the_pce_sends_it(ctx):
    """Lab, 2026-10-28: sec_policy.create carries before/after pairs under changes (the report failed on them)."""
    _write(ctx, [event("sec_policy.create", D, user="admin@lab.local", ip="192.168.20.30", extra={"resource_changes": [{
        "resource": {"sec_policy": {"href": "/orgs/1/sec_policy/673", "commit_message": "", "version": 673}},
        "changes": {"commit_message": {"before": None, "after": "open db"}, "version": {"before": None, "after": 673},
                    "workloads_affected": {"before": None, "after": 1}}, "change_type": "create"}]})])
    row = _tables(_build(ctx), "policy")[0].rows[0]
    assert row[1:] == ("admin@lab.local", 1, "open db")


def test_failed_sign_in_then_high_risk_change_same_user(ctx):
    """5.x audit_mod04 pattern 1: failed sign-ins followed within 30 minutes by a high-risk change by the same user.
    Another user's change, or one 31 minutes later, does not count."""
    _write(ctx, [event("request.authentication_failed", D, user="eve", ip="10.1.1.1", status="failure"),
                 event("request.authentication_failed", D + timedelta(minutes=3), user="eve", ip="10.1.1.1",
                       status="failure"),
                 event("api_key.create", D + timedelta(minutes=10), user="eve"),
                 event("sec_policy.create", D + timedelta(minutes=10), user="bob"),
                 event("request.authentication_failed", D + timedelta(hours=2), user="mal", status="failure"),
                 event("workloads.unpair", D + timedelta(hours=2, minutes=31), user="mal"),
                 event("rule_set.update", D + timedelta(minutes=11), user="eve")])
    doc = _build(ctx)
    table = _tables(doc, "failed_then_change")[0]
    assert table.total_rows == 1
    row = dict(zip([c.key for c in table.columns], table.rows[0], strict=True))
    assert (row["user"], row["change"], row["failures"], row["gap"]) == ("eve", "api_key.create", 2, 7.0)
    first = doc.findings[0]
    assert first.severity is Severity.HIGH and "eve" in first.what and "within 30 minutes" in first.what
    assert first.why == "A high-risk change soon after a failure, under the same name or from the same address, needs its user to confirm it was theirs."  # the reason, apart from who and when
    assert first.action_code == "failed_then_change" and first.action_short
    # the event-type findings: the thing to do follows the sentence each severity carries
    by_code = {f.title.split(":")[0]: f.action_code for f in doc.findings[1:]}
    assert by_code["Workloads are unpaired (workloads.unpair)"] == "review_events" and by_code["An API key is created (api_key.create)"] == "change_records"
    assert all(f.action_short and f.what.startswith("Users with the most of these events (up to 3): ") for f in doc.findings[1:])


def test_failed_then_change_none_says_so(ctx):
    _write(ctx, [event("sec_policy.create", D, user="alice")])
    table = _tables(_build(ctx), "failed_then_change")[0]
    assert table.rows == () and table.empty_text


def test_failed_then_change_matched_on_address_as_the_pce_sends_it(ctx):
    """A real PCE (lab 2026-11-06) sends a failed sign-in as created_by system, no username, its address under
    notifications[].info.src_ip; the change carries action.src_ip. 5.x matched on the address too."""
    fail = {"created_by": {"system": {}}, "notifications": [
        {"notification_type": "request.authentication_failed", "info": {"src_ip": "192.0.2.7", "api_method": "GET"}}]}
    _write(ctx, [event("request.authentication_failed", D, system=True, status="failure", extra=fail),
                 event("sec_policy.create", D + timedelta(minutes=4), user="alice", ip="192.0.2.7"),
                 event("sec_policy.create", D + timedelta(minutes=5), user="bob", ip="192.0.2.99")])
    table = _tables(_build(ctx), "failed_then_change")[0]
    rows = [dict(zip([c.key for c in table.columns], r, strict=True)) for r in table.rows]
    assert [(r["user"], r["address"], r["matched"]) for r in rows] == [("alice", "192.0.2.7", "Source address")]


def test_brute_force_reads_the_address_where_the_pce_puts_it(ctx):
    """Lab 2026-11-06: a failed sign-in carries its address under notifications[].info.src_ip, not action."""
    fails = [event("request.authentication_failed", D + timedelta(minutes=i), system=True, status="failure",
                   extra={"notifications": [{"notification_type": "request.authentication_failed",
                                             "info": {"src_ip": "198.51.100.4"}}]}) for i in range(5)]
    _write(ctx, fails)
    doc = _build(ctx)
    assert [r[0] for r in _tables(doc, "brute_force")[0].rows] == ["198.51.100.4"]
    assert _kpi(doc)["source_ips"] == 1


def test_failed_then_change_names_five_users_and_counts_the_rest(ctx):
    """Seven users in the finding: five are named and the other two are counted, never dropped without a word."""
    records = []
    for i in range(7):
        records += [event("request.authentication_failed", D + timedelta(minutes=3), user=f"u{i}", ip=f"10.1.1.{i}",
                          status="failure"),
                    event("api_key.create", D + timedelta(minutes=10), user=f"u{i}", ip=f"10.1.1.{i}")]
    _write(ctx, records)
    what = _build(ctx, Language.ZH_TW).findings[0].what
    assert all(f"u{i}" in what for i in range(5)) and "u5" not in what and "另有 2 位" in what
    assert "2 more" in _build(ctx, Language.EN).findings[0].what


def test_failed_then_change_users_cover_rows_past_the_table(ctx, monkeypatch):
    """Text review 2026-11-17: the finding counts every such change but named only the users of the newest rows the
    table keeps; a user whose changes are all older was left out."""
    from illumio_ops.services.reports import audit
    monkeypatch.setattr(audit, "DETAIL_ROWS", 2)
    records = []
    for i, user in enumerate(("old", "mid", "new")):
        at = D + timedelta(hours=i)
        records += [event("request.authentication_failed", at, user=user, ip=f"10.1.1.{i}", status="failure"),
                    event("api_key.create", at + timedelta(minutes=5), user=user, ip=f"10.1.1.{i}")]
    _write(ctx, records)
    doc = _build(ctx)
    table = _tables(doc, "failed_then_change")[0]
    assert len(table.rows) == 2 and table.total_rows == 3 and "old" not in {r[1] for r in table.rows}
    assert "old" in doc.findings[0].what and "3" in doc.findings[0].title


def test_agent_event_status_reads_as_words(ctx):
    # 2026-11-10 report review: the status column printed the PCE's raw "success" in a zh_TW report.
    at = START + timedelta(days=1)
    _write(ctx, [event("agent.tampering", at, system=True), event("agent.suspend", at, system=True, status="failure"),
                 event("agent.clone_detected", at, system=True, status="pending")])
    for lang, ok, failed in ((Language.EN, "Success", "Failure"), (Language.ZH_TW, "成功", "失敗")):
        status = {r[1]: r[3] for r in _tables(_build(ctx, lang), "agent")[1].rows}
        assert status == {"agent.tampering": ok, "agent.suspend": failed, "agent.clone_detected": "pending"}


def test_failed_sign_in_user_is_read_from_the_event_or_said_to_be_absent(ctx):
    """The lab PCE (26.2, 2026-11-11) sends request.authentication_failed as created_by system with no user name
    anywhere, only the address and the API called: the row says so and shows the API. A name the event does carry
    (the user name supplied at sign-in) is read."""
    note = {"notification_type": "request.authentication_failed",
            "info": {"api_endpoint": "/api/v2/noop", "api_method": "GET", "src_ip": "192.0.2.7"}}
    supplied = {"notification_type": "user.login_failed", "info": {"associated_user": {"supplied_username": "eve@lab"}}}
    _write(ctx, [event("request.authentication_failed", D, system=True, status="failure",
                       extra={"notifications": [note]}),
                 event("request.authentication_failed", D + timedelta(minutes=1), system=True, status="failure",
                       extra={"notifications": [supplied]})])
    table = _tables(_build(ctx), "users")[1]
    assert [c.key for c in table.columns] == ["at", "user", "ip", "api"]
    assert [r[1:] for r in table.rows] == [("eve@lab", "—", "—"), ("Not recorded by the PCE", "192.0.2.7", "GET /api/v2/noop")]
    zh = _tables(_build(ctx, Language.ZH_TW), "users")[1]
    assert zh.rows[1][1] == "PCE 未記錄"


def test_event_type_no_user_made_says_so(ctx):
    """agent.tampering comes from the VEN: its users cell reads as that, not a dash."""
    _write(ctx, [event("agent.tampering", D, system=True)])
    doc = _build(ctx)
    assert _tables(doc, "attention")[0].rows[0][3] == "None (not made by a user)"
    assert doc.findings[0].what == "Users with the most of these events (up to 3): None (not made by a user)."
    assert "list of event types with an audit risk" in doc.findings[0].why
    assert doc.findings[0].action_code == "review_events"  # critical: confirm each event


def test_an_event_gap_is_one_sentence_under_the_conclusion(ctx):
    _write(ctx, [event("user.sign_in", D, user="alice")])
    with ctx.flows().connect() as conn:
        ingest_state.add_coverage(conn, IngestSource.EVENTS, START - timedelta(days=1), END + timedelta(hours=1))
    assert _build(ctx).caveats == ()
    with ctx.flows().connect() as conn:
        ingest_state.record_gap(conn, IngestSource.EVENTS, D, D + timedelta(hours=1, minutes=30), kind="failed",
                                detail="x", at=NOW)
    assert _build(ctx, Language.ZH_TW).caveats == ("期間內有 1 段、共 1.5 小時的資料不完整或沒有資料；明細在報表最後的「資料註記」。",)


@pytest.mark.parametrize("lang,name,sentence", [
    (Language.EN, "An agent firewall is tampered (agent.tampering)",
     "Sign-in sessions starting and ending: 1 (user.create_session 1), of the events in all: 3. They are not in the table below."),
    (Language.ZH_TW, "偵測到 VEN 主機的防火牆規則遭到竄改（agent.tampering）",
     "3 筆事件中，1 筆是例行的登入工作階段建立與結束（user.create_session 1），不列在下表。")])
def test_sessions_are_counted_apart_from_named_events(ctx, lang, name, sentence):
    _write(ctx, [event("user.create_session", D, user="alice"), event("agent.tampering", D, system=True),
                 event("agent.tampering", D + timedelta(minutes=1), system=True)])
    doc = _build(ctx, lang)
    assert _section(doc, "types").blocks[0].paragraphs == (sentence,)
    assert [r[:2] for r in _tables(doc, "types")[0].rows] == [(name, 2)]
    grouped, detail = _tables(doc, "agent")
    assert [r[1:3] for r in grouped.rows] == [(name, 2)]
    assert detail.xlsx_only and [r[1] for r in detail.rows] == ["agent.tampering", "agent.tampering"]
