"""On-demand pulls (spec §6.4, 2026-10-29): a period read from the PCE into a throwaway flow store, a day at
a time, so a report can be built from it with the same SQL as from the local store."""
from datetime import UTC, datetime, timedelta

import pytest

from illumio_ops.domain.filter import FilterSpec
from illumio_ops.domain.values import IngestSource, PolicyDecision
from illumio_ops.pce.async_query import AsyncQueryResult, PceQueryError
from illumio_ops.services import ondemand
from illumio_ops.services.coverage import store_coverage
from tests.services.collect.conftest import configured_ctx, raw_flow

NOW = datetime(2026, 10, 28, 1, 0, tzinfo=UTC)
START, END = datetime(2026, 10, 25, tzinfo=UTC), datetime(2026, 10, 28, tzinfo=UTC)


class FakePce:
    """run_traffic_query stand-in: answer(start, end, max_results) -> rows; keeps every payload."""

    def __init__(self, answer):
        self.answer = answer
        self.payloads: list[dict] = []

    def __call__(self, client, payload, *, deadline, compute_draft=False, delete_after=True):
        self.payloads.append(payload)
        start = datetime.fromisoformat(payload["start_date"])
        end = datetime.fromisoformat(payload["end_date"])
        rows = self.answer(start, end, payload["max_results"])
        return AsyncQueryResult(rows=rows, matches_count=len(rows), flows_count=len(rows),
                                capped=len(rows) >= payload["max_results"])


def _hourly(start, end, max_results):
    """One record per hour of the window, each its own connection."""
    out, t, i = [], start, int(start.timestamp()) // 3600
    while t < end:
        out.append(raw_flow(i, t, t + timedelta(minutes=5)))
        t += timedelta(hours=1)
        i += 1
    return out


@pytest.fixture
def ctx(tmp_path):
    return configured_ctx(tmp_path, mode="lightweight")


@pytest.fixture
def pce(monkeypatch):
    fake = FakePce(_hourly)
    monkeypatch.setattr(ondemand, "run_traffic_query", fake)
    return fake


def _leftovers(ctx):
    d = ondemand.ondemand_dir(ctx.paths)
    return sorted(p.name for p in d.iterdir()) if d.exists() else []


def _span(payload):
    """The window a query was for: a window ending at a UTC midnight is asked to the second before."""
    span = datetime.fromisoformat(payload["end_date"]) - datetime.fromisoformat(payload["start_date"])
    return span + timedelta(seconds=1) if payload["end_date"].endswith("T23:59:59Z") else span


def _count(c):
    with c.flows().connect() as conn:
        return conn.execute("SELECT count(*) FROM flows").fetchone()[0]


def test_pull_writes_rows_into_temp_db(ctx, pce):
    with ondemand.pull_period(ctx, start=START, end=END, now=NOW) as res:
        assert res.rows == 72 and _count(res.ctx) == 72
        assert res.ctx.flows().path != ctx.flows().path
        with res.ctx.flows().connect() as conn:
            cov = store_coverage(conn, IngestSource.TRAFFIC, (START, END), floor=START, collected=True)
        assert cov.covers_any and not cov.gaps
    assert _count(ctx) == 0  # the install's own store is untouched


def test_windows_are_utc_days(ctx, pce):
    """Lab, 2026-10-29: halving from the whole span spent more on discarded capped answers than daily windows.
    Lab and SaaS, 2026-11-14: the PCE keeps traffic by UTC day, and a window touching two days comes back as one
    record per connection holding both days' counts — so a window is a UTC day, asked to its last second."""
    with ondemand.pull_period(ctx, start=START, end=END, now=NOW) as res:
        assert res.rows == 72
    assert [(p["start_date"], p["end_date"]) for p in pce.payloads] == [
        ("2026-10-25T00:00:00Z", "2026-10-25T23:59:59Z"), ("2026-10-26T00:00:00Z", "2026-10-26T23:59:59Z"),
        ("2026-10-27T00:00:00Z", "2026-10-27T23:59:59Z")]
    assert all(p["max_results"] == ondemand.PER_QUERY for p in pce.payloads)


def test_a_period_of_local_days_is_read_in_utc_days(ctx, pce):
    """A period of days in a zone eight hours ahead: no window crosses a UTC midnight (that one counted twice)."""
    start = START + timedelta(hours=16)
    with ondemand.pull_period(ctx, start=start, end=start + timedelta(days=2), now=NOW) as res:
        assert res.rows == 48
    assert [(p["start_date"], p["end_date"]) for p in pce.payloads] == [
        ("2026-10-25T16:00:00Z", "2026-10-25T23:59:59Z"), ("2026-10-26T00:00:00Z", "2026-10-26T23:59:59Z"),
        ("2026-10-27T00:00:00Z", "2026-10-27T16:00:00Z")]


def _daily_buckets(start, end, max_results):
    """What the PCE does (lab 26.2 and SaaS 26.30, 2026-11-14): one connection, 100 connections a UTC day, first
    seen 00:05 and last 23:55 each day. A window answers with one record: every day it touches, end included."""
    day = start.replace(hour=0, minute=0, second=0, microsecond=0)
    days = []
    while day <= end:
        days.append(day)
        day += timedelta(days=1)
    row = raw_flow(1, days[0] + timedelta(minutes=5), days[-1] + timedelta(hours=23, minutes=55))
    row["num_connections"] = 100 * len(days)
    return [row]


def test_each_utc_day_is_counted_once(ctx, pce):
    """Two days of a zone eight hours ahead touch three UTC days: 300 connections. Read in windows of local days the
    store held 400 (each window answered with two days, kept as two records) — a lightweight install's connection
    counts were about twice the PCE's."""
    pce.answer = _daily_buckets
    start = START + timedelta(hours=16)
    with ondemand.pull_period(ctx, start=start, end=start + timedelta(days=2), now=NOW) as res, \
            res.ctx.flows().connect() as conn:
        assert conn.execute("SELECT count(*), sum(num_connections) FROM flows").fetchone()[:] == (3, 300)
        # the day before the period, read too, would not reach into it: each record is one day's
        assert conn.execute("SELECT max(julianday(last_detected) - julianday(first_detected)) FROM flows"
                            ).fetchone()[0] < 1


def test_capped_day_halved_until_it_fits(ctx, pce, monkeypatch):
    monkeypatch.setattr(ondemand, "PER_QUERY", 20)
    with ondemand.pull_period(ctx, start=START, end=START + timedelta(days=1), now=NOW) as res:
        assert res.rows == 24 and not res.truncated
    assert len(pce.payloads) == 3  # 24 capped, 2 x 12


def test_capped_window_split_then_truncated(ctx, pce, monkeypatch):
    monkeypatch.setattr(ondemand, "PER_QUERY", 5)
    pce.answer = lambda s, e, n: [raw_flow(i, s, s + timedelta(seconds=1)) for i in range(n)]  # always full
    with ondemand.pull_period(ctx, start=START, end=START + timedelta(hours=1), now=NOW) as res:
        assert res.truncated and all(n == 5 for _, _, n in res.truncated)
        with res.ctx.flows().connect() as conn:
            cov = store_coverage(conn, IngestSource.TRAFFIC, (START, START + timedelta(hours=1)), floor=START,
                                 collected=True)
        assert any(g[2] == "truncated" for g in cov.gaps)
    assert len(pce.payloads) > 1  # halved before giving up


def test_total_cap_stops_and_says_so(ctx, pce, monkeypatch):
    monkeypatch.setattr(ondemand, "ONDEMAND_MAX_ROWS", 30)
    with ondemand.pull_period(ctx, start=START, end=END, now=NOW) as res:
        assert res.capped_total and res.unread_from == START + timedelta(days=2)
        assert res.rows == 48  # two whole days read before the cap stopped the third
        with res.ctx.flows().connect() as conn:
            cov = store_coverage(conn, IngestSource.TRAFFIC, (START, END), floor=START, collected=True)
        assert any(g[0] == START + timedelta(days=2) for g in cov.gaps)
    assert len(pce.payloads) == 2


def test_condition_sent_to_pce(ctx, pce):
    spec = FilterSpec(start=START, end=END, decisions=(PolicyDecision.BLOCKED,))
    with ondemand.pull_period(ctx, start=START, end=END, spec=spec, now=NOW):
        pass
    assert [p["policy_decisions"] for p in pce.payloads] == [["blocked"]] * 3


def test_window_failure_fails_pull(ctx, pce):
    def answer(s, e, n):
        raise PceQueryError("poll", 500)
    pce.answer = answer
    with pytest.raises(ondemand.OnDemandFailed) as e, ondemand.pull_period(ctx, start=START, end=END, now=NOW):
        pass
    assert "2026-10-25" in str(e.value) and _leftovers(ctx) == []


def test_tmp_removed_on_success(ctx, pce):
    with ondemand.pull_period(ctx, start=START, end=END, now=NOW) as res:
        assert res.ctx.flows().path.exists()
    assert _leftovers(ctx) == []


def test_tmp_removed_on_error(ctx, pce):
    with pytest.raises(RuntimeError), ondemand.pull_period(ctx, start=START, end=END, now=NOW):
        raise RuntimeError("the report failed")
    assert _leftovers(ctx) == []


def test_caller_pce_error_is_not_a_pull_failure(ctx, pce):
    """A PCE error raised while the report is built (e.g. readiness's draft recompute) is the report's own."""
    with pytest.raises(PceQueryError), ondemand.pull_period(ctx, start=START, end=END, now=NOW):
        raise PceQueryError("update_rules", 404)


def test_startup_sweeps_leftovers(ctx):
    d = ondemand.ondemand_dir(ctx.paths)
    d.mkdir(parents=True)
    for name in ("a.sqlite", "a.sqlite-wal", "a.sqlite-shm"):
        (d / name).write_bytes(b"x")
    assert ondemand.sweep_leftovers(ctx.paths) == 3 and _leftovers(ctx) == []


def test_earliest_reported(ctx, pce):
    pce.answer = lambda s, e, n: [] if s.day == 25 else _hourly(s, e, n)
    with ondemand.pull_period(ctx, start=START, end=END, now=NOW) as res:
        assert res.earliest == datetime(2026, 10, 26, tzinfo=UTC)


def test_install_store_of_another_pce_is_not_copied(ctx, pce):
    """The install's store still holds the previous PCE's data (a switch whose clearing has not run): its
    inventory must not reach a report about the new PCE."""
    from datetime import UTC, datetime

    from illumio_ops.services.collect.guard import BindingMismatch
    from illumio_ops.store.flowdb import binding
    with ctx.flows().connect() as conn:
        binding.bind(conn, "https://old.example.com:8443", "9", datetime(2026, 1, 1, tzinfo=UTC))
        conn.commit()
    with pytest.raises(BindingMismatch), ondemand.pull_period(ctx, start=START, end=END, now=NOW):
        pass
    assert _leftovers(ctx) == [] and pce.payloads == []


def test_parent_result_released_before_halving(ctx, pce, monkeypatch):
    """Review #2: a capped window's rows were held on the stack while both halves were read (12 deep: 600k rows)."""
    import weakref
    monkeypatch.setattr(ondemand, "PER_QUERY", 10)  # a day (24 rows) caps, its halves (12) cap, quarters fit
    refs: list[weakref.ref] = []
    alive_at_call: list[int] = []
    inner = pce.__call__

    def tracking(client, payload, **kw):
        alive_at_call.append(sum(1 for r in refs if r() is not None))
        res = inner(client, payload, **kw)
        refs.append(weakref.ref(res))
        return res
    monkeypatch.setattr(ondemand, "run_traffic_query", tracking)
    with ondemand.pull_period(ctx, start=START, end=END, now=NOW) as res:
        assert res.rows == 72
    assert len(alive_at_call) == 15 and max(alive_at_call) == 0  # (1 + 2 + 4), then two days of 4 quarters


def test_install_connection_held_while_seeding(ctx, pce, monkeypatch):
    """Review #3: the copy read the install's store through ATTACH alone, which a PCE switch's reset cannot see."""
    seen = []
    real = ondemand.labels.copy_from

    def spy(conn, schema):
        seen.append(any(not c.closed for c in list(ctx.flows()._open)))
        real(conn, schema)
    monkeypatch.setattr(ondemand.labels, "copy_from", spy)
    with ondemand.pull_period(ctx, start=START, end=END, now=NOW):
        pass
    assert seen == [True]


def test_install_lateral_snapshots_not_copied(ctx, pce):
    """Review #4: an old daily posture snapshot outranked the exposure computed from the pull."""
    from illumio_ops.store.flowdb import analysis
    with ctx.flows().connect() as conn:
        analysis.write_lateral_snapshot(conn, "2026-10-26", {"pivots_now": 99})
        conn.commit()
    with ondemand.pull_period(ctx, start=START, end=END, now=NOW) as res, res.ctx.flows().connect() as conn:
        assert conn.execute("SELECT count(*) FROM lateral_snapshot_daily").fetchone()[0] == 0


def test_dense_days_start_at_the_size_that_fit(ctx, pce, monkeypatch):
    """Lightweight final review (deferred): a capped day was halved blindly every day — 3 of 7 answers thrown away
    per dense day. The PCE's matches_count stops near the cap (lab: 220,000 at 200,000), so it cannot say how many
    pieces a day needs; the next day starts at the size that fit the day before."""
    monkeypatch.setattr(ondemand, "PER_QUERY", 10)  # a day (24 rows) caps, its halves (12) cap, quarters (6) fit
    with ondemand.pull_period(ctx, start=START, end=END, now=NOW) as res:
        assert res.rows == 72 and not res.truncated
    spans = [_span(p) for p in pce.payloads]
    assert len(spans) == 7 + 4 + 4  # the first day finds the size; the next two are read at it, nothing discarded
    assert spans[7:] == [timedelta(hours=6)] * 8


def test_sparse_days_grow_back(ctx, pce, monkeypatch):
    """A quiet day after a dense one: the pieces double again (towards a day) rather than staying small."""
    monkeypatch.setattr(ondemand, "PER_QUERY", 10)
    dense_day = START.date()
    pce.answer = lambda s, e, n: _hourly(s, e, n) if s.date() == dense_day else []
    with ondemand.pull_period(ctx, start=START, end=END, now=NOW):
        pass
    by_day: dict = {}
    for p in pce.payloads:
        s = datetime.fromisoformat(p["start_date"])
        by_day.setdefault(s.date(), []).append(_span(p))
    days = sorted(by_day)
    assert by_day[days[1]] == [timedelta(hours=6)] * 4 and by_day[days[2]] == [timedelta(hours=12)] * 2


# ── the period first, then what it is compared with (6.30.0) ────────────────────────────────────────────────

def _days(pce):
    return [p["start_date"][:10] for p in pce.payloads]


def test_what_the_report_is_about_is_read_before_the_days_it_is_compared_with(ctx, pce):
    """A new lightweight install's first weekly overview read a month of baseline oldest first, reached the row limit
    in it and had no traffic at all."""
    with ondemand.pull_period(ctx, start=START - timedelta(days=2), end=END, about=START, now=NOW) as res:
        assert (res.rows, res.unread_from, res.read_from, res.capped_total) == (120, None, None, False)
        with res.ctx.flows().connect() as conn:
            cov = store_coverage(conn, IngestSource.TRAFFIC, (START - timedelta(days=2), END), floor=START - timedelta(days=9),
                                 collected=True)
        assert cov.covers_any and not cov.gaps
    assert _days(pce) == ["2026-10-25", "2026-10-26", "2026-10-27", "2026-10-24", "2026-10-23"]


def test_the_windows_are_the_same_whatever_is_read_first(ctx, pce):
    """A period of days in a zone eight hours ahead starts inside a UTC day: that day is read whole, not asked twice."""
    about = START + timedelta(hours=16)
    with ondemand.pull_period(ctx, start=about - timedelta(days=2), end=END, about=about, now=NOW) as res:
        assert res.rows == 24 * 4 + 8
    asked = [(p["start_date"], p["end_date"]) for p in pce.payloads]
    pce.payloads.clear()
    with ondemand.pull_period(ctx, start=about - timedelta(days=2), end=END, now=NOW):
        pass
    assert sorted(asked) == [(p["start_date"], p["end_date"]) for p in pce.payloads] and len(set(asked)) == len(asked)


def test_the_limit_reached_in_the_days_before_leaves_the_period_whole(ctx, pce, monkeypatch):
    monkeypatch.setattr(ondemand, "ONDEMAND_MAX_ROWS", 90)  # three days of the period and one before it
    start = START - timedelta(days=4)
    with ondemand.pull_period(ctx, start=start, end=END, about=START, now=NOW) as res:
        assert res.capped_total and res.unread_from is None and res.read_from == START - timedelta(days=1)
        with res.ctx.flows().connect() as conn:
            whole = store_coverage(conn, IngestSource.TRAFFIC, (START, END), floor=start, collected=True)
            before = store_coverage(conn, IngestSource.TRAFFIC, (start, START), floor=start, collected=True)
        assert whole.covers_any and not whole.gaps
        assert before.gaps == [(start, START - timedelta(days=1), "truncated")]


def test_the_limit_reached_in_the_period_leaves_the_days_before_unread(ctx, pce, monkeypatch):
    monkeypatch.setattr(ondemand, "ONDEMAND_MAX_ROWS", 30)
    with ondemand.pull_period(ctx, start=START - timedelta(days=4), end=END, about=START, now=NOW) as res:
        assert (res.unread_from, res.read_from) == (START + timedelta(days=2), START)
    assert _days(pce) == ["2026-10-25", "2026-10-26"]
