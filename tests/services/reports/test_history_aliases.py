"""A merged report reads only the missing KPI keys from matching retired-type history."""
from datetime import UTC, datetime, timedelta

import pytest

from illumio_ops.domain.report import Kpi, ReportDocument
from illumio_ops.domain.values import Language, ReportType
from illumio_ops.services.reports import generate, history, method, registry
from illumio_ops.services.reports.registry import BuildInput, ReportParams
from illumio_ops.store import reports as store
from tests.services.collect.conftest import configured_ctx

START = datetime(2026, 10, 20, tzinfo=UTC)
END = START + timedelta(days=7)
ALIAS = ReportType.UNMANAGED_ENDPOINTS
SURVIVOR = ReportType.NEW_CONNECTIONS


@pytest.fixture
def ctx(tmp_path):
    c = configured_ctx(tmp_path)
    c.settings.update(c.settings.current().revision, lambda d: d["display"].update(timezone="UTC"))
    return c


def _params(**kwargs):
    return ReportParams(report_type=SURVIVOR, **kwargs)


def _record(ctx, report_type, *, params, start=START - timedelta(days=7), end=START, kpis,
            counting=method.COUNTING, complete=True):
    with ctx.db() as conn:
        store.record_kpis(conn, report_type=report_type.value,
                          pce_target=generate.pce_target(ctx.settings.current().pce),
                          match_json=history.match_key(params), period_start=start, period_end=end, kpis=kpis,
                          at=END, complete=complete, counting=counting)


def _row(ctx, params):
    row = store.ReportRow.__new__(store.ReportRow)
    for key, value in {"report_type": SURVIVOR.value,
                       "pce_target": generate.pce_target(ctx.settings.current().pce),
                       "params": params.model_dump(mode="json"), "period_start": START, "period_end": END}.items():
        object.__setattr__(row, key, value)
    return row


def _doc(params, keys=("unm_total",)):
    return ReportDocument(report_type=SURVIVOR, lang=Language.EN, title="Traffic", period_start=START,
                          period_end=END, generated_at=END, pce_label="pce",
                          kpis=tuple(Kpi(key=key, label=key, value=20, previous=None) for key in keys),
                          findings=(), data_quality=(), sections=())


def _alias(monkeypatch, mapping=None):
    monkeypatch.setattr(registry, "PREVIOUS_FROM", {SURVIVOR: ((ALIAS, mapping or {"unm_total": "total"}),)})


def test_missing_own_kpi_is_filled_from_alias_and_names_its_report(ctx, monkeypatch):
    params = _params()
    _alias(monkeypatch)
    _record(ctx, ALIAS, params=params.model_dump(mode="json"), kpis=[{"key": "total", "value": 9}])
    out = history.with_stored_previous(ctx, _doc(params), _row(ctx, params), params, tz=UTC)
    assert out.kpis[0].previous == 9
    assert len(out.data_quality) == 1
    assert "Unmanaged endpoints" in out.data_quality[0] and "were not computed again" in out.data_quality[0]


def test_own_null_is_present_and_is_not_replaced(ctx, monkeypatch):
    params = _params()
    _alias(monkeypatch)
    _record(ctx, SURVIVOR, params=params.model_dump(mode="json"), kpis=[{"key": "unm_total", "value": None}])
    _record(ctx, ALIAS, params=params.model_dump(mode="json"), kpis=[{"key": "total", "value": 9}])
    out = history.with_stored_previous(ctx, _doc(params), _row(ctx, params), params, tz=UTC)
    assert out.kpis[0].previous is None and out.data_quality == ()


def test_own_values_win_and_alias_fills_only_other_kpis(ctx, monkeypatch):
    params = _params()
    _alias(monkeypatch, {"unm_total": "old_total", "unm_admin_sources": "old_admin"})
    _record(ctx, SURVIVOR, params=params.model_dump(mode="json"), kpis=[{"key": "unm_total", "value": 7}])
    _record(ctx, ALIAS, params=params.model_dump(mode="json"),
            kpis=[{"key": "old_total", "value": 99}, {"key": "old_admin", "value": 4}])
    doc = _doc(params, keys=("unm_total", "unm_admin_sources"))
    out = history.with_stored_previous(ctx, doc, _row(ctx, params), params, tz=UTC)
    assert [k.previous for k in out.kpis] == [7, 4]
    assert len(out.data_quality) == 2


@pytest.mark.parametrize("changed", ["filter", "custom_id"])
def test_alias_with_a_different_filter_or_custom_id_is_not_used(ctx, monkeypatch, changed):
    params = _params()
    _alias(monkeypatch)
    prior_match = {"filter": None, "custom_id": None}
    prior_match[changed] = {"different": True} if changed == "filter" else 123
    _record(ctx, ALIAS, params=prior_match, kpis=[{"key": "total", "value": 9}])
    out = history.with_stored_previous(ctx, _doc(params), _row(ctx, params), params, tz=UTC)
    assert out.kpis[0].previous is None and out.data_quality == ()


def test_alias_with_a_different_counting_method_or_period_is_not_used(ctx, monkeypatch):
    params = _params()
    _alias(monkeypatch)
    _record(ctx, ALIAS, params=params.model_dump(mode="json"), kpis=[{"key": "total", "value": 9}],
            counting="older-counting")
    out = history.with_stored_previous(ctx, _doc(params), _row(ctx, params), params, tz=UTC)
    assert out.kpis[0].previous is None
    with ctx.db() as conn:
        conn.execute("DELETE FROM report_kpi_history")
        conn.commit()
    _record(ctx, ALIAS, params=params.model_dump(mode="json"), end=START - timedelta(days=1),
            start=START - timedelta(days=8), kpis=[{"key": "total", "value": 9}])
    out = history.with_stored_previous(ctx, _doc(params), _row(ctx, params), params, tz=UTC)
    assert out.kpis[0].previous is None


def test_alias_works_without_an_own_record_and_for_previous_values(ctx, monkeypatch):
    params = _params()
    _alias(monkeypatch)
    _record(ctx, ALIAS, params=params.model_dump(mode="json"), kpis=[{"key": "total", "value": 9}])
    out = history.with_stored_previous(ctx, _doc(params), _row(ctx, params), params, tz=UTC)
    assert out.kpis[0].previous == 9
    inp = BuildInput(ctx=ctx, params=params, start=START, end=END, lang=Language.EN, tz=UTC, now=END,
                     pce_label="pce")
    assert history.previous_values(inp) == {"unm_total": 9}


def test_empty_alias_declaration_preserves_own_record_path(ctx, monkeypatch):
    params = _params()
    monkeypatch.setattr(registry, "PREVIOUS_FROM", {})
    _record(ctx, SURVIVOR, params=params.model_dump(mode="json"), kpis=[{"key": "unm_total", "value": 7}])
    out = history.with_stored_previous(ctx, _doc(params), _row(ctx, params), params, tz=UTC)
    assert out.kpis[0].previous == 7


def test_security_risk_reads_previous_ransomware_kpis_through_the_alias(ctx):
    params = ReportParams(report_type=ReportType.SECURITY_RISK)
    _record(ctx, ReportType.RANSOMWARE, params=params.model_dump(mode="json"), kpis=[
        {"key": "rated_hosts", "value": 8}, {"key": "priority", "value": 3},
        {"key": "safe_to_block", "value": 2}, {"key": "suspicious", "value": 1},
        {"key": "contradictions", "value": 4}, {"key": "unprotected", "value": 5},
    ])
    inp = BuildInput(ctx=ctx, params=params, start=START, end=END, lang=Language.EN, tz=UTC, now=END,
                     pce_label="pce")
    assert history.previous_values(inp) == {
        "rw_rated_hosts": 8, "rw_priority": 3, "rw_safe_to_block": 2, "rw_suspicious": 1,
        "rw_contradictions": 4, "rw_unprotected": 5,
    }


def test_traffic_aliases_the_retired_inventory_kpis():
    assert registry.PREVIOUS_FROM[ReportType.TRAFFIC] == ((ReportType.NETWORK_INVENTORY, {
        "managed_hosts": "managed_hosts", "hosts_missing_labels": "hosts_missing_labels", "apps": "apps",
        "cross_env_connections": "cross_env_connections",
    }),)


def test_a_number_counted_another_way_since_its_record_is_not_its_previous(ctx):
    """6.20.2: a multicast address stopped counting as public. A value recorded before (no stamp) is another number:
    compared with today's it would show a change nobody made."""
    params = _params()
    old = [{"key": "unm_total", "value": 40}, {"key": "unm_public", "value": 32}, {"key": "unm_private", "value": 8}]
    _record(ctx, SURVIVOR, params=params.model_dump(mode="json"), kpis=old)
    doc = _doc(params, keys=("unm_total", "unm_public", "unm_private"))
    out = history.with_stored_previous(ctx, doc, _row(ctx, params), params, tz=UTC)
    assert [k.previous for k in out.kpis] == [40, None, None]
    _record(ctx, SURVIVOR, params=params.model_dump(mode="json"), kpis=history.stamp_definitions(old))
    out = history.with_stored_previous(ctx, doc, _row(ctx, params), params, tz=UTC)
    assert [k.previous for k in out.kpis] == [40, 32, 8]


def test_a_retired_types_value_of_a_redefined_number_is_not_taken_either(ctx):
    params = _params()
    _record(ctx, ALIAS, params=params.model_dump(mode="json"),
            kpis=[{"key": "total", "value": 40}, {"key": "public", "value": 32}])  # unmanaged endpoints, before 6.20
    doc = _doc(params, keys=("unm_total", "unm_public"))
    out = history.with_stored_previous(ctx, doc, _row(ctx, params), params, tz=UTC)
    assert [k.previous for k in out.kpis] == [40, None]
    inp = BuildInput(ctx=ctx, params=params, start=START, end=END, lang=Language.EN, tz=UTC, now=END,
                     pce_label="pce")
    assert "unm_public" not in (history.previous_values(inp) or {})
