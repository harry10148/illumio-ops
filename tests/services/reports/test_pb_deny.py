"""6.19.8: the Potentially Blocked flows the PCE said a Deny Rule is set to block (its boundary_decision) are told
apart beside the numbers that count them. A record stored before the reason was kept (NULL) is not "no Deny Rule":
with such records in a count, the number of Deny Rule ones is a floor. Lab 2026-12-10: a Deny Rule on a Visibility
Only host's inbound port made its connections Potentially Blocked with boundary_decision "blocked"; the PCE's own GUI
showed only Potentially Blocked."""
from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from illumio_ops.domain.filter import FilterSpec
from illumio_ops.domain.flows import DENY_REASONS, normalize_flow
from illumio_ops.domain.report import TextBlock
from illumio_ops.domain.values import DataOrigin, Language, ReportType
from illumio_ops.services.flowsource import flow_totals
from illumio_ops.services.reports.common import pb_deny_sentence
from illumio_ops.services.reports.registry import BuildInput, ReportParams, specs
from illumio_ops.store.flowdb.flows import upsert_flows
from tests.services.collect.conftest import configured_ctx, raw_flow
from tests.services.reports.test_findings import flow

NOW = datetime(2026, 10, 27, 1, 0, tzinfo=UTC)
START, END = datetime(2026, 10, 20, tzinfo=UTC), datetime(2026, 10, 27, tzinfo=UTC)


def _pb(port: int, reason: str | None, conns: int = 1, **kw):
    return replace(flow(port=port, decision="potentially_blocked", conns=conns, **kw), boundary_decision=reason)


def _write(ctx, flows):
    with ctx.flows().connect() as conn:
        upsert_flows(conn, flows, origin=DataOrigin.INGEST, now=NOW)


def _build(ctx, rt: ReportType, lang: Language = Language.EN):
    return specs()[rt].build(BuildInput(ctx=ctx, params=ReportParams(report_type=rt), start=START, end=END,
                                        lang=lang, tz=UTC, now=NOW, pce_label="pce"))


def _note(doc, key):
    return next(k.note for k in doc.kpis if k.key == key)


@pytest.fixture
def ctx(tmp_path):
    return configured_ctx(tmp_path)


# Two Deny Rule ones (3 + 4 connections), an Override Deny one (2), one the PCE gave no reason for (5), one stored
# before the reason was kept (7), and one with a value not known here (1): only the one stored before is of no known
# reason; the PCE gave the unknown value, which is not said as a Deny Rule.
MIX = (("blocked", 3), ("blocked", 4), ("override_deny_rule", 2), ("", 5), (None, 7), ("blocked_non_illumio_rule", 1))


def test_the_pce_reason_is_kept_as_it_came_and_its_absence_is_no_reason_given():
    first = datetime(2026, 10, 22, 3, tzinfo=UTC)
    raw = raw_flow(1, first, first, port=3000)
    assert normalize_flow(raw).boundary_decision == ""  # the PCE leaves the field out when no Deny Rule decided
    assert normalize_flow({**raw, "boundary_decision": " Blocked "}).boundary_decision == "blocked"
    assert normalize_flow({**raw, "boundary_decision": 5}).boundary_decision is None  # not read as a reason
    assert set(DENY_REASONS) == {"blocked", "override_deny_rule"}


def test_a_record_stored_before_learns_its_reason_when_pulled_again_and_one_said_is_kept(ctx):
    older = _pb(22, None)
    said = _pb(23, "")
    _write(ctx, [older, said])
    _write(ctx, [replace(older, boundary_decision="blocked"), replace(said, boundary_decision="blocked")])
    with ctx.flows().connect() as conn:
        assert dict(conn.execute("SELECT port, boundary_decision FROM flows")) == {22: "blocked", 23: ""}


def test_the_totals_count_deny_rule_and_unrecorded_reasons_within_the_potentially_blocked_ones(ctx):
    # unsure: stored before the reason was kept (NULL) only; another value the PCE gave is not a Deny Rule
    _write(ctx, [_pb(8000 + i, reason, conns) for i, (reason, conns) in enumerate(MIX)]
           + [replace(flow(port=443, conns=9), boundary_decision=None)])  # an allowed one: none of this
    by = {d.decision: d for d in flow_totals(ctx, FilterSpec(start=START, end=END)).by_decision}
    pb = by["potentially_blocked"]
    assert (pb.flows, pb.connections) == (6, 22)
    assert (pb.deny_flows, pb.deny_connections, pb.unsure_flows, pb.unsure_connections) == (3, 9, 1, 7)
    assert (by["allowed"].deny_flows, by["allowed"].unsure_flows) == (0, 1)


def test_the_sentence_is_there_only_when_the_pce_marked_some_and_says_at_least_when_some_carry_no_reason():
    assert pb_deny_sentence(Language.EN, 0, 4, connections=True) is None
    exact = pb_deny_sentence(Language.EN, 1234, 0, connections=True)
    assert exact is not None and "1,234" in exact and "at least" not in exact and "connections" in exact
    floor = pb_deny_sentence(Language.ZH_TW, 2, 3, connections=False)
    assert floor is not None and "至少有 2 筆" in floor and "另有 3 筆" in floor


def test_the_traffic_kpi_says_how_many_connections_a_deny_rule_is_set_to_block(ctx):
    _write(ctx, [_pb(8000 + i, reason, conns) for i, (reason, conns) in enumerate(MIX)])
    note = _note(_build(ctx, ReportType.TRAFFIC, Language.ZH_TW), "pb_connections")
    assert note is not None and "至少有 9 次" in note and "另有 7 次" in note and "Deny Rule" in note


def test_without_any_the_pce_marked_the_number_keeps_its_own_words(ctx):
    # none marked, some stored before the reason was kept: nothing to tell apart, nothing said (as before 6.19.8)
    _write(ctx, [_pb(8000, "", 5), _pb(8001, None, 7)])
    doc = _build(ctx, ReportType.TRAFFIC)
    assert _note(doc, "pb_connections") is None
    assert not any("Deny Rule is set to block" in f.what for f in doc.findings)


def test_a_finding_counting_potentially_blocked_flows_tells_the_deny_rule_ones_apart(ctx):
    # B003: medium-risk ports, Potentially Blocked
    _write(ctx, [_pb(22, "blocked"), _pb(22, "blocked"), _pb(22, ""), _pb(23, "")])
    doc = _build(ctx, ReportType.TRAFFIC, Language.ZH_TW)
    b003 = next(f for f in doc.findings if "中風險 port" in f.title)
    assert "有 2 筆 PCE 標出是 Deny Rule 要擋的" in b003.what and "至少" not in b003.what


def test_the_security_risk_report_says_it_beside_the_number_and_beside_the_suggested_rules(ctx):
    _write(ctx, [_pb(8000, "blocked", 3), _pb(8001, "", 5)])
    doc = _build(ctx, ReportType.SECURITY_RISK, Language.ZH_TW)
    assert "有 3 次 PCE 標出是 Deny Rule 要擋的" in (_note(doc, "pb_connections") or "")
    pb = next(s for s in doc.sections if s.id == "uncovered")
    said = [p for b in pb.blocks if isinstance(b, TextBlock) for p in b.paragraphs]
    assert said and "有 3 次 PCE 標出是 Deny Rule 要擋的" in said[0]


def test_the_security_risk_report_adds_nothing_where_the_pce_marked_none(ctx):
    _write(ctx, [_pb(8000, "", 3)])
    doc = _build(ctx, ReportType.SECURITY_RISK)
    assert _note(doc, "pb_connections") is None
    assert not [b for b in next(s for s in doc.sections if s.id == "uncovered").blocks if isinstance(b, TextBlock)]


def test_the_weekly_overview_says_it_beside_its_potentially_blocked_number(ctx):
    _write(ctx, [_pb(8000, "override_deny_rule", 4), _pb(8001, "", 1)])
    note = _note(_build(ctx, ReportType.WEEKLY_OVERVIEW, Language.ZH_TW), "pb_connections")
    assert note is not None and "有 4 次 PCE 標出是 Deny Rule 要擋的" in note and "至少" not in note
