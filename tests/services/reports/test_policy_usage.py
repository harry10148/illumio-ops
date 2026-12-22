"""policy_usage (P5c-1): which rules the period's traffic used and which it did not, from the PCE's draft
recompute; says whether the draft is the active policy (pending changes). Its chapter of the PCE's own hit counts is
tests/services/reports/test_rule_hit_count.py; here Rule Hit Count reads as off, so the PCE is never asked for them."""
from datetime import UTC, datetime

import pytest

from illumio_ops.domain.policy import index_rules
from illumio_ops.domain.report import TableBlock, TextBlock
from illumio_ops.domain.values import Language, ReportType, RhcState
from illumio_ops.pce.async_query import PceQueryError
from illumio_ops.pce.policy import PendingItem
from illumio_ops.services.analysis.rule_usage import NoRuleGroup, RuleHits, RuleUsage
from illumio_ops.services.reports import policy_usage, rule_hit_count
from illumio_ops.services.reports.registry import BuildInput, ReportParams, specs
from illumio_ops.services.rhc import RhcStatus
from tests.services.analysis.test_rule_usage import ALLOW, DENY, IDLE, RULE_SETS
from tests.services.collect.conftest import configured_ctx

NOW = datetime(2026, 10, 28, 1, tzinfo=UTC)
START, END = datetime(2026, 10, 21, tzinfo=UTC), datetime(2026, 10, 28, tzinfo=UTC)
OFF = "/orgs/1/sec_policy/draft/rule_sets/1/sec_rules/12"
SETS = [{**RULE_SETS[0], "rules": [*RULE_SETS[0]["rules"],
                                   {"href": OFF, "enabled": False, "consumers": [], "providers": [],
                                    "ingress_services": []}]}, RULE_SETS[1]]


def usage(**kw):
    base = {"rules": index_rules(SETS), "hits": {ALLOW: RuleHits(flows=2, connections=7, top_pairs=[("Web", "DB", 7)]),
                                                 DENY: RuleHits(flows=1, connections=2, top_pairs=[])},
            "no_rule": [NoRuleGroup(src_app="Batch", dst_app="DB", port=1433, proto=6, connections=5)],
            "no_rule_total": 1, "no_rule_connections": 9, "undetermined_connections": 0, "windows": 7, "truncated": [], "unsupported": False, "pending": [], "computed_at": NOW}
    return RuleUsage(**{**base, **kw})


def rhc_off(monkeypatch):
    """Rule Hit Count reads as off, and asking the PCE to produce its report fails the test: these tests have no
    PCE, and with it off the report must not ask."""
    def asked(ctx, start, end):
        raise AssertionError("the PCE was asked to produce its Rule Hit Count report while it is off")
    monkeypatch.setattr(rule_hit_count, "rhc_status", lambda ctx: RhcStatus(
        state=RhcState.DISABLED, pce_report=False, ven_scopes=False, reason_key=None, detail=None, write_key=False,
        saas=False))
    monkeypatch.setattr(rule_hit_count, "pull_rhc", asked)


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    monkeypatch.setattr(policy_usage, "rule_usage", lambda ctx, **kw: usage())
    rhc_off(monkeypatch)
    return configured_ctx(tmp_path)


def _build(ctx, lang=Language.EN):
    return specs()[ReportType.POLICY_USAGE].build(BuildInput(
        ctx=ctx, params=ReportParams(report_type=ReportType.POLICY_USAGE), start=START, end=END, lang=lang, tz=UTC,
        now=NOW, pce_label="pce"))


def _section(doc, sid):
    return next(s for s in doc.sections if s.id == sid)


def _table(doc, sid, i=0):
    return [b for b in _section(doc, sid).blocks if isinstance(b, TableBlock)][i]


def _text(doc, sid):
    return " ".join(p for b in _section(doc, sid).blocks if isinstance(b, TextBlock) for p in b.paragraphs)


def test_how_to_read_first(ctx):
    doc = _build(ctx)
    assert doc.sections[0].id == "how" and "Rule Hit Count" in doc.sections[0].intro
    # the intro points at the chapter by the title it has, in both languages
    for lang in Language:
        built = _build(ctx, lang)
        assert next(s for s in built.sections if s.id == "rhc").title in built.sections[0].intro


def test_sections_and_kpis(ctx):
    doc = _build(ctx)
    k = {x.key: x.value for x in doc.kpis}
    assert (k["rules"], k["used"], k["unused"], k["disabled"], k["deny_hit"], k["no_rule"]) == (3, 1, 1, 1, 1, 9)
    used = _table(doc, "rules", 1)
    assert used.rows[0][0] == "Web" and used.rows[0][3:5] == (2, 7) and "Web → DB" in used.rows[0][5]
    assert [r[0] for r in _table(doc, "rules", 2).rows] == ["Web"] and IDLE.rsplit("/", 1)[-1] in _table(doc, "rules", 2).rows[0][1]
    assert _table(doc, "rules", 4).rows[0][0] == "Guard"
    assert _table(doc, "no_rule").rows[0][:2] == ("Batch", "DB")


def test_no_pending_equals_active(ctx):
    assert "same as the active policy" in _text(_build(ctx), "pending")


def test_pending_changes_said(ctx, monkeypatch):
    item = PendingItem(kind="rule_sets", href="/orgs/1/sec_policy/draft/rule_sets/663", name="G_Deny",
                       update_type="create", updated_at="2026-08-04T02:19:25.504Z")
    monkeypatch.setattr(policy_usage, "rule_usage", lambda ctx, **kw: usage(pending=[item]))
    doc = _build(ctx)
    assert "differs from the active policy" in _text(doc, "pending") and _table(doc, "pending").rows[0][1] == "G_Deny"
    assert any("provision" in f.title.lower() for f in doc.findings)
    by = {f.action_code: f for f in doc.findings}
    assert by["pending_policy"].action_short == ("Check the changes waiting to be provisioned, then provision or "
                                                 "discard them.")
    assert all(f.action_code and f.action_short for f in doc.findings)


def test_unused_hedged_when_capped(ctx, monkeypatch):
    monkeypatch.setattr(policy_usage, "rule_usage", lambda ctx, **kw: usage(truncated=[(START, END)]))
    doc = _build(ctx)
    assert _table(doc, "rules", 2).limit_note and "read" in _table(doc, "rules", 2).limit_note


def test_disabled_rules_listed_apart(ctx):
    doc = _build(ctx)
    assert OFF.rsplit("/", 1)[-1] in _table(doc, "rules", 3).rows[0][1]
    assert all(OFF.rsplit("/", 1)[-1] not in r[1] for r in _table(doc, "rules", 2).rows)


def test_a_disabled_rulesets_rules_are_not_unused(ctx, monkeypatch):
    """.106: seven rules of two disabled rulesets were "a path still open that nobody uses"."""
    off = index_rules([{**SETS[0], "enabled": False}, SETS[1]])
    monkeypatch.setattr(policy_usage, "rule_usage", lambda ctx, **kw: usage(rules=off, hits={}))
    doc = _build(ctx)
    values = {k.key: k.value for k in doc.kpis}
    assert (values["unused"], values["disabled"]) == (0, 3) and not _table(doc, "rules", 2).rows
    assert {r[-1] for r in _table(doc, "rules", 3).rows} == {"Its ruleset"}
    assert not any(f.action_code == "unused_rules" for f in doc.findings)


def test_unsupported_says_so(ctx, monkeypatch):
    monkeypatch.setattr(policy_usage, "rule_usage", lambda ctx, **kw: usage(unsupported=True, hits={}, no_rule=[]))
    doc = _build(ctx)
    assert "does not recompute" in _text(doc, "rules")
    assert {x.key: x.value for x in doc.kpis}["used"] is None


def test_failure_report_still_built(ctx, monkeypatch):
    def boom(ctx, **kw):
        raise PceQueryError("poll", 500)
    monkeypatch.setattr(policy_usage, "rule_usage", boom)
    doc = _build(ctx)
    assert "could not" in _text(doc, "rules").lower() and {x.key: x.value for x in doc.kpis}["rules"] is None


def test_zh_tw_builds(ctx):
    assert _build(ctx, lang=Language.ZH_TW).title


def test_unsupported_lists_no_rule_as_unused(ctx, monkeypatch):
    """Review #4: without a recompute nothing is known to be unused."""
    monkeypatch.setattr(policy_usage, "rule_usage", lambda ctx, **kw: usage(unsupported=True, hits={}, no_rule=[]))
    doc = _build(ctx)
    assert "does not recompute" in _text(doc, "rules")
    disabled, = [t for t in _section(doc, "rules").blocks if isinstance(t, TableBlock)]
    assert disabled.xlsx_only and disabled.total_rows == 1
    assert OFF.rsplit("/", 1)[-1] in disabled.rows[0][1]
    assert not any("not used" in f.title for f in doc.findings)


def test_a_truncated_answer_is_not_kept_to_compare_with(ctx, monkeypatch):
    from illumio_ops.services.reports import generate
    generate._PART_MISSING.set(False)
    monkeypatch.setattr(policy_usage, "rule_usage", lambda ctx, **kw: usage())
    _build(ctx)
    assert generate._PART_MISSING.get() is False
    monkeypatch.setattr(policy_usage, "rule_usage", lambda ctx, **kw: usage(truncated=[(START, END)]))
    _build(ctx)
    assert generate._PART_MISSING.get() is True


def test_truncated_unused_hedged_everywhere(ctx, monkeypatch):
    """Review #8: the KPI and the finding say "in the traffic read" too."""
    monkeypatch.setattr(policy_usage, "rule_usage", lambda ctx, **kw: usage(truncated=[(START, END)]))
    doc = _build(ctx)
    assert {k.key: k for k in doc.kpis}["unused"].note
    [f] = [f for f in doc.findings if "read" in f.title]
    assert f.action_code == "unused_rules" and f.action_short and f.what == ""


def test_undetermined_disclosed(ctx, monkeypatch):
    monkeypatch.setattr(policy_usage, "rule_usage", lambda ctx, **kw: usage(undetermined_connections=4))
    assert any("4" in q and "decision" in q for q in _build(ctx).data_quality)
