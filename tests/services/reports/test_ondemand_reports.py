"""Flow reports when the install keeps no traffic for the period (spec §6.4, 2026-10-29): lightweight mode, or a
period that starts before the local retention, pulls the period from the PCE into a throwaway store."""
from datetime import UTC, datetime, timedelta

import pytest

from illumio_ops.domain.flows import normalize_flow
from illumio_ops.domain.report import Kpi
from illumio_ops.domain.values import DataOrigin, Language, ReportStatus, ReportType
from illumio_ops.pce.async_query import AsyncQueryResult, PceQueryError
from illumio_ops.services import ondemand
from illumio_ops.services.reports import generate
from illumio_ops.services.reports.registry import ReportParams
from illumio_ops.store import reports as store
from illumio_ops.store.flowdb import labels, workloads
from illumio_ops.store.flowdb.flows import upsert_flows
from tests.services.collect.conftest import configured_ctx, raw_flow
from tests.services.reports.conftest import make_doc

NOW = datetime(2026, 10, 27, 1, 0, tzinfo=UTC)  # a 7-day report covers 10-20 .. 10-27


def raw(i, *, dst="db", port=443, decision="allowed", conns=1, day=22, src_app="Web", dst_app="DB"):
    first = datetime(2026, 10, day, 3, tzinfo=UTC) + timedelta(seconds=i)
    r = raw_flow(i, first, first + timedelta(minutes=5), port=port)
    r["policy_decision"], r["num_connections"] = decision, conns
    r["src"]["workload"].update(href=f"/orgs/1/workloads/s{i}", hostname=f"s{i}",
                                labels=[{"key": "env", "value": "Dev"}, {"key": "app", "value": src_app}])
    r["dst"]["workload"].update(href=f"/orgs/1/workloads/{dst}", hostname=dst,
                                labels=[{"key": "env", "value": "Dev"}, {"key": "app", "value": dst_app}])
    return r


ROWS = [raw(1, conns=3), raw(2, conns=4), raw(3, port=22, decision="potentially_blocked", conns=5),
        raw(4, port=23, decision="blocked", conns=1)]


class FakePce:
    def __init__(self, rows):
        self.rows, self.payloads, self.fail = rows, [], False

    def __call__(self, client, payload, *, deadline, compute_draft=False, delete_after=True):
        self.payloads.append(payload)
        if self.fail:
            raise PceQueryError("poll", 500)
        a, b = datetime.fromisoformat(payload["start_date"]), datetime.fromisoformat(payload["end_date"])
        rows = [r for r in self.rows
                if a <= datetime.fromisoformat(r["timestamp_range"]["first_detected"]) < b]
        return AsyncQueryResult(rows=rows, matches_count=len(rows), flows_count=len(rows),
                                capped=len(rows) >= payload["max_results"])


@pytest.fixture
def pce(monkeypatch):
    fake = FakePce(ROWS)
    monkeypatch.setattr(ondemand, "run_traffic_query", fake)
    return fake


def _run(ctx, rtype=ReportType.TRAFFIC, lookback=7, **kw):
    rid = generate.enqueue(ctx, ReportParams(report_type=rtype, lookback_days=lookback, lang=Language.EN, **kw),
                           trigger="manual", schedule_id=None, now=NOW)
    generate.run_queued(ctx, now=NOW)
    with ctx.db() as conn:
        return store.get(conn, rid)


def _flows(ctx):
    with ctx.flows().connect() as conn:
        return conn.execute("SELECT count(*) FROM flows").fetchone()[0]


def _html(ctx, row):
    return next((ctx.paths.reports_dir / str(row.id) / f).read_text() for f in row.files if f.endswith(".html"))


def _kpi(row, key):
    return next(k["value"] for k in row.kpis if k["key"] == key)


def test_lightweight_report_uses_ondemand(tmp_path, pce):
    ctx = configured_ctx(tmp_path, mode="lightweight")
    row = _run(ctx)
    assert row.status is ReportStatus.DONE, row.error_key
    assert pce.payloads and _flows(ctx) == 0  # read from the PCE, nothing kept
    assert list(ondemand.ondemand_dir(ctx.paths).iterdir()) == []


def test_ondemand_builds_same_report_as_store(tmp_path, pce):
    light = _run(configured_ctx(tmp_path / "a", mode="lightweight"))
    full_ctx = configured_ctx(tmp_path / "b", mode="full")
    with full_ctx.flows().connect() as conn:
        upsert_flows(conn, [normalize_flow(r) for r in ROWS], origin=DataOrigin.INGEST, now=NOW)
    calls = len(pce.payloads)
    full = _run(full_ctx)
    assert len(pce.payloads) == calls  # full mode within retention reads its own store
    assert [(k["key"], k["value"]) for k in light.kpis] == [(k["key"], k["value"]) for k in full.kpis]


def test_period_before_retention_goes_ondemand(tmp_path, pce):
    ctx = configured_ctx(tmp_path, mode="alert", retention={"flow_days": 8, "event_days": 90, "rollup_days": 8,
                                                             "baseline_days": 30})
    row = _run(ctx, lookback=30)
    assert row.status is ReportStatus.DONE, row.error_key
    first = datetime.fromisoformat(pce.payloads[0]["start_date"])
    assert first <= NOW - timedelta(days=29)  # the whole 30-day period, not just the 8 kept days


def test_ondemand_failure_fails_report(tmp_path, pce):
    pce.fail = True
    row = _run(configured_ctx(tmp_path, mode="lightweight"))
    assert row.status is ReportStatus.FAILED and row.error_key == "rpt_err_ondemand_failed"
    assert row.files == []


def test_quality_says_ondemand_and_current_labels(tmp_path, pce):
    ctx = configured_ctx(tmp_path, mode="lightweight")
    html = _html(ctx, _run(ctx))
    assert "queried from the PCE when the report was made" in html and "labels as they are now" in html
    # and no other note of the report says the labels are those of the flows' time (6.19.0 reader test, .135)
    assert "Labels are those at the time of each flow" not in html


def test_quality_states_pce_earliest(tmp_path, pce):
    ctx = configured_ctx(tmp_path, mode="lightweight")
    html = _html(ctx, _run(ctx))
    assert "The PCE returned traffic from" in html  # the first record is 10-22, the period starts 10-20


def test_traffic_inventory_seeded(tmp_path, pce):
    """Reports join the flows with the inventory (enforcement modes, labels): the throwaway store has it too."""
    ctx = configured_ctx(tmp_path, mode="lightweight")
    with ctx.flows().connect() as conn:
        workloads.replace_inventory(conn, [workloads.WorkloadRow(
            href="/orgs/1/workloads/db", hostname="db", name=None, managed=1, enforcement_mode="full",
            visibility_level=None, os_id=None, ven_version=None, ven_href=None,
            label_set=labels.label_set_id(conn, (("app", "DB"), ("env", "Dev"))), online=1, risk_exposure=None,
            risk_percent=None, risk_updated_at=None, fetched_at="x")])
        conn.commit()
    row = _run(ctx, ReportType.TRAFFIC)
    assert row.status is ReportStatus.DONE, row.error_key
    assert "db" in _html(ctx, row)


def test_lateral_posture_lightweight_computes_exposure(tmp_path, pce):
    ctx = configured_ctx(tmp_path, mode="lightweight")
    pce.rows = [raw(10, port=22), raw(11, port=3389, dst="app")]
    row = _run(ctx, ReportType.LATERAL_POSTURE)
    assert row.status is ReportStatus.DONE, row.error_key
    html = _html(ctx, row)
    assert "not computed" not in html.lower()
    # the exposure was measured, the detections were not (no detector runs in lightweight mode): the first
    # sentence gives the numbers it has and no "new detections: 0"
    assert "Pivot hosts: " in html and "cross-environment management connections: " in html
    assert "new detections this period" not in html and "could not be computed" not in html
    assert not any(k["key"] == "new_detections" for k in row.kpis)


def test_new_connections_lightweight_pulls_baseline(tmp_path, pce):
    ctx = configured_ctx(tmp_path, mode="lightweight")
    row = _run(ctx, ReportType.NEW_CONNECTIONS)
    # the baseline (30 days) before the 7-day period is read too, so "new" means new against it
    starts = [datetime.fromisoformat(p["start_date"]) for p in pce.payloads]
    assert min(starts) == row.period_start - timedelta(days=30)
    # after the period: from its first UTC day on, then the days before it, the latest first (6.30.0)
    first = row.period_start.replace(hour=0)
    asked = [s for s in starts if s >= first]
    assert starts[:len(asked)] == asked == sorted(asked) and asked[0] == first
    assert starts[len(asked):len(asked) + 2] == [first - timedelta(days=1), first - timedelta(days=2)]


def test_lightweight_availability_not_greyed(tmp_path):
    ctx = configured_ctx(tmp_path, mode="lightweight")
    assert all(v is None for v in generate.availability(ctx).values())


def test_ondemand_lookback_reaches_90_days(tmp_path, pce):
    ctx = configured_ctx(tmp_path, mode="lightweight")
    assert generate.refusal(ctx.settings.current(), ReportParams(report_type=ReportType.TRAFFIC, lookback_days=90),
                            now=NOW) is None


def test_pce_switch_between_settings_and_generation_fails(tmp_path, pce):
    """Review #1: a switch landing after the settings were read and before the generation was noted made a report
    named for PCE A out of PCE B's traffic."""
    ctx = configured_ctx(tmp_path, mode="lightweight")
    rid = generate.enqueue(ctx, ReportParams(report_type=ReportType.TRAFFIC, lang=Language.EN), trigger="manual",
                           schedule_id=None, now=NOW)
    real = ctx.flows
    switched = []

    def flows():
        fdb = real()
        if not switched:
            switched.append(1)
            ctx.settings.update(ctx.settings.current().revision,
                                lambda d: d["pce"].update(url="https://other.example.com:8443"))
            fdb.reset()
        return fdb
    object.__setattr__(ctx, "flows", flows)
    generate.run_queued(ctx, now=NOW)
    with ctx.db() as conn:
        row = store.get(conn, rid)
    assert row.status is ReportStatus.FAILED and row.error_key == "rpt_err_pce_switched"


def test_report_filter_pushed_to_pce(tmp_path, pce):
    """Review #5: a blocked-SSH report downloaded the whole estate's traffic first."""
    from illumio_ops.domain.filter import FlowCondition
    ctx = configured_ctx(tmp_path, mode="lightweight")
    cond = FlowCondition.model_validate({"ports": [{"port": 22, "proto": 6}], "decisions": ["blocked"]})
    _run(ctx, filter=cond)
    assert pce.payloads and all(p["policy_decisions"] == ["blocked"] for p in pce.payloads)
    assert all(p["services"]["include"] == [{"port": 22, "proto": 6}] for p in pce.payloads)


def test_lead_truncation_disclosed(tmp_path, pce, monkeypatch):
    """Review #6: a window cut short in the baseline before the period was said nowhere, so a connection the
    baseline missed counts as new."""
    monkeypatch.setattr(ondemand, "PER_QUERY", 1)
    monkeypatch.setattr(ondemand, "MAX_DEPTH", 0)
    ctx = configured_ctx(tmp_path, mode="lightweight")
    pce.rows = [raw(30, day=10), raw(31, day=10), raw(32, day=24)]  # 10-10 is in the baseline, before the period
    html = _html(ctx, _run(ctx, ReportType.NEW_CONNECTIONS))
    assert "query windows between" in html and "reached the PCE" in html


def _in_utc(tmp_path):
    """Lightweight, its days those of the PCE: the dates named do not depend on where the tests run."""
    ctx = configured_ctx(tmp_path, mode="lightweight")
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["display"].update(timezone="UTC"))
    return ctx


def _september(i, day, month=9):
    r = raw(i)
    at = datetime(2026, month, day, 3, tzinfo=UTC)
    r["timestamp_range"].update(first_detected=at.isoformat(), last_detected=(at + timedelta(minutes=5)).isoformat())
    return r


def test_new_connections_ondemand_compares_previous_past_baseline_days(tmp_path, pce):
    """Review #8: a pull that holds the previous period was still refused the comparison by the install's own
    baseline retention."""
    ctx = configured_ctx(tmp_path, mode="lightweight")
    pce.rows = [_september(8, 28, 8), raw(40, day=1), raw(41, day=20)]
    row = _run(ctx, ReportType.NEW_CONNECTIONS, lookback=30)
    assert row.status is ReportStatus.DONE, row.error_key
    assert next(k for k in row.kpis if k["key"] == "new")["previous"] is not None


def test_a_pulled_baseline_is_not_reported_as_zero_days(tmp_path, pce):
    """6.6.0 acceptance (.135): a throwaway store has no collector and so no watermark; every report made from one
    said "Baseline 0 of 30 days" beside numbers that rest on the 30 days it had just pulled."""
    ctx = configured_ctx(tmp_path, mode="lightweight")
    pce.rows = [_september(29, 21), raw(30, day=10), raw(31, day=24)]
    html = _html(ctx, _run(ctx, ReportType.NEW_CONNECTIONS))
    assert "Baseline 0" not in html and "until it is full" not in html


def test_days_older_than_anything_the_pce_returned_are_no_baseline(tmp_path, pce):
    """6.30.0 review: the PCE's oldest record was ten days before the period; the 20 days it returned nothing for counted
    as read, so a connection of the 25th day before was called one the baseline never saw, beside "0 the week before"."""
    ctx = _in_utc(tmp_path)
    pce.rows = [raw(30, day=10), raw(31, day=24)]
    row = _run(ctx, ReportType.NEW_CONNECTIONS)
    assert "Baseline 10 of 30 days" in _html(ctx, row)
    assert next(k for k in row.kpis if k["key"] == "new")["previous"] is None


def test_a_baseline_the_row_limit_cut_short_is_not_called_full(tmp_path, pce, monkeypatch):
    """The period's own seven days counted as baseline: 23 days before it and its own seven made thirty."""
    monkeypatch.setattr(ondemand, "ONDEMAND_MAX_ROWS", 3)
    ctx = _in_utc(tmp_path)
    # read: the period (one row), then back to 09-28 (two more); 09-22, where the connection was first seen, was not
    pce.rows = [_september(5, 22), _september(6, 28), raw(30, day=10), raw(31, day=24)]
    row = _run(ctx, ReportType.NEW_CONNECTIONS)
    html = _html(ctx, row)
    assert "Baseline 22 of 30 days" in html and "This period was read first" in html
    assert next(k for k in row.kpis if k["key"] == "new")["previous"] is None


def test_a_query_cut_short_in_the_baseline_ends_it_there(tmp_path, pce, monkeypatch):
    """The stretch was read, and in it a query left connections out at the PCE's limit: the baseline is whole only
    from after it."""
    ctx = _in_utc(tmp_path)
    pce.rows = [_september(29, 20), *(raw(30 + i, day=10) for i in range(5)), raw(41, day=24)]
    monkeypatch.setattr(ondemand, "PER_QUERY", 5)
    monkeypatch.setattr(ondemand, "MAX_DEPTH", 0)
    row = _run(ctx, ReportType.NEW_CONNECTIONS)
    assert "Baseline 9 of 30 days" in _html(ctx, row)
    assert next(k for k in row.kpis if k["key"] == "new")["previous"] is None


def test_a_number_on_a_short_baseline_takes_and_gives_no_stored_comparison(tmp_path, pce):
    """The builder withheld the previous number, and the one kept from the report before was put in its place."""
    from illumio_ops.services.reports import history, method
    from illumio_ops.store import reports as report_store
    ctx = configured_ctx(tmp_path, mode="lightweight")
    pce.rows = [raw(30, day=10), raw(31, day=24)]
    row = _run(ctx, ReportType.NEW_CONNECTIONS)
    zone = ctx.settings.current().display.zone()
    with ctx.db() as conn:  # what the next week's report will find: ten days of baseline
        [found] = report_store.kpis_ending_at(conn, report_type="new_connections", pce_target=row.pce_target,
                                              match_json=history.match_key(row.params), period_end=row.period_end)
    kept = {k["key"]: k.get("comparable", True) for k in found.kpis}
    assert kept["new"] is False and kept["admin"] is False and kept["unm_total"] is True

    def previous(stored, **this):
        """The previous numbers a report of the week gets when `stored` were kept for the week before."""
        params = ReportParams(report_type=ReportType.NEW_CONNECTIONS)
        with ctx.db() as conn:
            report_store.record_kpis(
                conn, report_type="new_connections", pce_target=row.pce_target, counting=method.COUNTING,
                match_json=history.match_key(params.model_dump(mode="json")), period_start=row.period_start - timedelta(days=7),
                period_end=row.period_start, kpis=[{"key": k, "defined": history.REDEFINED.get(k), **v} for k, v in stored.items()],
                at=NOW, complete=True)
        doc = make_doc(kpis=tuple(Kpi(key=k, label=k, value=1, previous=None, comparable=c) for k, c in this.items()))
        return {k.key: k.previous for k in history.with_stored_previous(ctx, doc, row, params, tz=zone).kpis}
    whole = {"new": {"value": 99}, "unm_total": {"value": 7}}
    assert previous(whole, new=True, unm_total=True) == {"new": 99, "unm_total": 7}
    assert previous(whole, new=False, unm_total=True) == {"new": None, "unm_total": 7}
    short = {"new": {"value": 99, "comparable": False}, "unm_total": {"value": 7}}
    assert previous(short, new=True, unm_total=True) == {"new": None, "unm_total": 7}


def test_a_query_cut_short_inside_the_period_takes_no_stored_comparison(tmp_path, pce, monkeypatch):
    from illumio_ops.services.reports import history
    asked = []
    monkeypatch.setattr(history, "with_stored_previous", lambda ctx, doc, *a, **kw: asked.append(1) or doc)
    monkeypatch.setattr(ondemand, "PER_QUERY", 2)
    monkeypatch.setattr(ondemand, "MAX_DEPTH", 0)
    _run(configured_ctx(tmp_path, mode="lightweight"))
    assert asked == []


def test_the_truncated_stretch_runs_from_its_first_window_to_its_last(tmp_path, pce, monkeypatch):
    """The period is read before the days before it: the last window read is not the latest."""
    monkeypatch.setattr(ondemand, "PER_QUERY", 1)
    monkeypatch.setattr(ondemand, "MAX_DEPTH", 0)
    ctx = _in_utc(tmp_path)
    pce.rows = [raw(30, day=10), raw(31, day=10), raw(32, day=24)]
    html = _html(ctx, _run(ctx, ReportType.NEW_CONNECTIONS))
    assert "query windows between 2026-10-10" in html and "and 2026-10-25" in html


def test_a_period_not_all_read_is_compared_with_no_stored_number(tmp_path, pce, monkeypatch):
    """The builder gave no previous number and the stored report's was put in: two days of seven read as a fall."""
    from illumio_ops.services.reports import history
    asked = []
    monkeypatch.setattr(history, "with_stored_previous", lambda ctx, doc, *a, **kw: asked.append(1) or doc)
    ctx = configured_ctx(tmp_path, mode="lightweight")
    _run(ctx)
    assert asked == [1]
    monkeypatch.setattr(ondemand, "ONDEMAND_MAX_ROWS", 2)
    assert "Reading stopped at" in _html(ctx, _run(ctx)) and asked == [1]


def test_a_period_the_pce_keeps_by_the_week_is_said_on_the_first_page(tmp_path, pce):
    """6.18.3 (.135 weekly overview 120 vs 130, one period: 42,484,352 then 74,374,552): the PCE had rolled the
    period up by the week meanwhile. The data notes said so; the first page, where the numbers are, did not."""
    week = raw(5, port=22, decision="potentially_blocked", conns=70)
    week["timestamp_range"].update(first_detected="2026-10-21T00:05:00Z", last_detected="2026-10-27T23:55:00Z")
    pce.rows = [*ROWS, week]
    ctx = configured_ctx(tmp_path, mode="lightweight")
    html = _html(ctx, _run(ctx))
    first_page = html.split('data-role="top-actions"')[0]
    assert "The PCE keeps this period&#x27;s traffic by the week (the longest record spans 7 days)" in first_page \
        or "The PCE keeps this period's traffic by the week (the longest record spans 7 days)" in first_page
    pce.rows = list(ROWS)
    ctx = configured_ctx(tmp_path / "b", mode="lightweight")
    assert "by the week" not in _html(ctx, _run(ctx))
