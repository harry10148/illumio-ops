"""predicted_summary: the draft recompute counted by destination app and blocking rule, without keeping every row
(P5b-2 Task 5: the readiness report)."""
from illumio_ops.pce.async_query import PceQueryError
from illumio_ops.services.analysis import predicted_block
from illumio_ops.services.analysis.predicted_block import predicted_summary
from tests.services.analysis.test_predicted_block import SPEC, TEDT_DENY, fake  # noqa: F401  (fixture)
from tests.services.collect.conftest import configured_ctx


def test_predicted_grouped_by_rule(tmp_path, fake):  # noqa: F811
    s = predicted_summary(configured_ctx(tmp_path), SPEC)
    by_rule = {}
    for g in s.groups:
        by_rule[g.rule_href] = by_rule.get(g.rule_href, 0) + g.flows
    # 8 flows are blocked; 3 of them go into managed hosts (what enforcement blocks; the others go to addresses)
    assert by_rule == {TEDT_DENY: 3} and s.blocked_flows == 3 and s.rules[TEDT_DENY].ruleset_name == "tedt"
    assert s.unsupported is False and s.capped is False


def test_predicted_summary_unsupported(tmp_path, fake, monkeypatch):  # noqa: F811
    def no_draft(client, payload, *, deadline, compute_draft=False, delete_after=True):
        raise PceQueryError("update_rules", 404)
    monkeypatch.setattr(predicted_block, "run_traffic_query", no_draft)
    s = predicted_summary(configured_ctx(tmp_path), SPEC)
    assert s.unsupported is True and s.groups == []


# ── a period past the row limit is read in pieces (6.16.0) ───────────────────

def _flow(i, first, last, *, decision="blocked_by_boundary", conns=1, direction="inbound"):
    from tests.services.collect.conftest import raw_flow
    raw = raw_flow(i, first, last)
    raw["flow_direction"] = direction
    raw["num_connections"] = conns
    raw["draft_policy_decision"] = decision
    raw["enforcement_boundaries"] = [{"href": TEDT_DENY}] if decision.startswith("blocked") else []
    raw["rules"], raw["override_deny_rules"] = [], []
    return raw


def _pieces(monkeypatch, answer):
    """run_traffic_query answering by the window asked: `answer(start, end) -> (rows, capped)`."""
    from datetime import datetime

    from illumio_ops.pce.async_query import AsyncQueryResult
    asked = []

    def query(client, payload, *, deadline, compute_draft=False, delete_after=True):
        a = datetime.fromisoformat(payload["start_date"])
        b = datetime.fromisoformat(payload["end_date"])
        asked.append((a, b))
        rows, capped = answer(a, b)
        return AsyncQueryResult(rows=list(rows), matches_count=len(rows), flows_count=len(rows), capped=capped)
    monkeypatch.setattr(predicted_block, "run_traffic_query", query)
    return asked


def test_a_capped_period_is_read_a_utc_day_at_a_time_and_added(tmp_path, fake, monkeypatch):  # noqa: F811
    from datetime import UTC, datetime, timedelta

    from illumio_ops.domain.filter import FilterSpec
    d1, d2, d3, d4 = (datetime(2026, 10, d, tzinfo=UTC) for d in (20, 21, 22, 23))
    spec = FilterSpec(start=d1, end=d4)
    hour = timedelta(hours=1)
    days = {d1: [_flow(1, d1 + hour, d1 + 2 * hour, conns=3)],
            # seen first on the 20th and still open on the 21st: the PCE gives it back for both days
            d2: [_flow(1, d1 + hour, d2 + hour, conns=3), _flow(2, d2 + hour, d2 + 2 * hour, conns=5)],
            d3: [_flow(3, d3 + hour, d3 + 2 * hour, conns=7), _flow(4, d3 + hour, d3 + 2 * hour, decision="unknown")]}

    def answer(a, b):
        if b - a > timedelta(days=1):
            return days[d1], True  # the whole period: the PCE stops at the limit with a part of it
        return days[a], False
    asked = _pieces(monkeypatch, answer)
    s = predicted_summary(configured_ctx(tmp_path), spec, max_results=50_000)
    assert [a for a, _ in asked] == [d1, d1, d2, d3]  # the whole period, then its three UTC days
    assert all(b < a + timedelta(days=1) for a, b in asked[1:])  # none touches the next day's midnight
    assert (s.blocked_flows, s.blocked_connections, s.undetermined_flows) == (3, 15, 1)  # flow 1 once: 3 + 5 + 7
    assert (s.capped, s.queries, s.truncated) == (False, 4, [])
    assert s.rules[TEDT_DENY].ruleset_name == "tedt"


def test_a_day_at_the_limit_is_halved_and_what_still_caps_is_named(tmp_path, fake, monkeypatch):  # noqa: F811
    from datetime import UTC, datetime, timedelta

    from illumio_ops.domain.filter import FilterSpec
    d1 = datetime(2026, 10, 20, tzinfo=UTC)
    spec = FilterSpec(start=d1, end=d1 + timedelta(days=1))
    row = _flow(1, d1 + timedelta(minutes=5), d1 + timedelta(minutes=6), conns=2)

    def answer(a, b):
        first_piece = a == d1  # the busy start of the day never fits
        return ([row] if first_piece else []), first_piece
    asked = _pieces(monkeypatch, answer)
    s = predicted_summary(configured_ctx(tmp_path), spec, max_results=50_000)
    assert s.capped is True and s.truncated == [(d1, d1 + timedelta(hours=3))]  # a day halved three times
    assert s.queries == len(asked) == 8 and s.blocked_connections == 2  # 1 whole + 1 day + 2 + 2 + 2


def test_a_sighting_exactly_at_a_split_is_counted_in_one_piece(tmp_path, fake, monkeypatch):  # noqa: F811
    """Codex review 2026-11-27: the PCE's end is inclusive, so a record first seen exactly at noon comes back from
    both halves of a split day."""
    from datetime import UTC, datetime, timedelta

    from illumio_ops.domain.filter import FilterSpec
    d1 = datetime(2026, 10, 20, tzinfo=UTC)
    noon = d1 + timedelta(hours=12)
    spec = FilterSpec(start=d1, end=d1 + timedelta(days=1))
    at_noon = _flow(1, noon, noon + timedelta(minutes=1), conns=4)
    morning = _flow(2, d1 + timedelta(hours=1), d1 + timedelta(hours=2), conns=1)

    def answer(a, b):
        if b - a > timedelta(hours=12):
            return [morning], True  # the whole day: at the limit
        return ([morning, at_noon] if a == d1 else [at_noon]), False  # each half gives back the noon record
    _pieces(monkeypatch, answer)
    s = predicted_summary(configured_ctx(tmp_path), spec, max_results=50_000)
    assert (s.blocked_flows, s.blocked_connections, s.truncated) == (2, 5, [])


# ── 6.19.9: only the flows into a workload, and a time limit ─────────────────

def test_the_summary_asks_only_for_flows_into_a_workload_and_the_workbench_for_all(tmp_path, fake):  # noqa: F811
    # the summary counts only the flows into managed hosts: the rest need not be read (lab: 20,409 records against
    # 7,860, the 4,132 into managed hosts all among them); the workbench lists blocks out of the estate too
    predicted_summary(configured_ctx(tmp_path), SPEC)
    asked = [p["destinations"]["include"] for p, _ in fake["queries"]]
    assert asked and all(d == predicted_block.ALL_WORKLOADS for d in asked)
    fake["queries"].clear()
    predicted_block.predict_blocks(configured_ctx(tmp_path / "workbench"), SPEC)
    assert [p["destinations"]["include"] for p, _ in fake["queries"]] == [[[]]]


def test_no_query_starts_once_the_time_is_up_and_the_pieces_left_are_named(tmp_path, fake, monkeypatch):  # noqa: F811
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from illumio_ops.domain.filter import FilterSpec
    d1, d2, d3, d4 = (datetime(2026, 10, d, tzinfo=UTC) for d in (20, 21, 22, 23))
    hour = timedelta(hours=1)
    clock = [0.0]
    monkeypatch.setattr(predicted_block, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    def answer(a, b):
        clock[0] += 60  # each query a minute
        if b - a > timedelta(days=1):
            return [], True
        return [_flow(int(a.day), a + hour, a + 2 * hour, conns=a.day)], False
    asked = _pieces(monkeypatch, answer)
    s = predicted_summary(configured_ctx(tmp_path), FilterSpec(start=d1, end=d4), max_results=50_000,
                          budget_seconds=100)
    # the whole period (a minute), the 20th (the time not up yet when it started), then nothing more
    assert [a for a, _ in asked] == [d1, d1]
    assert s.unread == [(d2, d3), (d3, d4)] and s.queries == 2
    assert (s.blocked_flows, s.blocked_connections) == (1, 20)  # the 20th's alone: a floor, which unread says


def test_without_a_time_limit_every_piece_is_read(tmp_path, fake, monkeypatch):  # noqa: F811
    from datetime import UTC, datetime, timedelta

    from illumio_ops.domain.filter import FilterSpec
    d1, d3 = datetime(2026, 10, 20, tzinfo=UTC), datetime(2026, 10, 22, tzinfo=UTC)
    _pieces(monkeypatch, lambda a, b: ([], b - a > timedelta(days=1)))
    s = predicted_summary(configured_ctx(tmp_path), FilterSpec(start=d1, end=d3), max_results=50_000)
    assert s.unread == [] and s.queries == 3


def test_a_window_the_store_holds_more_of_than_the_limit_is_split_without_asking(tmp_path, fake, monkeypatch):  # noqa: F811
    # lab .106: a query the PCE stops at the limit takes the longest, and the store says beforehand which would
    from datetime import UTC, datetime, timedelta

    from illumio_ops.domain.filter import FilterSpec
    from illumio_ops.domain.values import DataOrigin
    from illumio_ops.store.flowdb.flows import upsert_flows
    from tests.services.reports.test_findings import flow
    ctx = configured_ctx(tmp_path)
    with ctx.flows().connect() as conn:  # ten records into a workload, all on 2026-10-22 between 03:00 and 03:05
        upsert_flows(conn, [flow(port=5000 + i) for i in range(10)], origin=DataOrigin.INGEST,
                     now=datetime(2026, 10, 25, tzinfo=UTC))
    d1, d2, d3 = (datetime(2026, 10, d, tzinfo=UTC) for d in (22, 23, 24))
    asked = _pieces(monkeypatch, lambda a, b: ([], False))
    s = predicted_summary(ctx, FilterSpec(start=d1, end=d3), max_results=10)
    h = timedelta(hours=1)
    # not the whole period, nor the 22nd, its first half or quarter: each holds 10 of a limit of 10 (over 90%); the
    # eighths are asked whatever they hold (MAX_SPLITS), and every piece holding none is asked as it comes
    assert [a for a, _ in asked] == [d1, d1 + 3 * h, d1 + 6 * h, d1 + 12 * h, d2]  # where each piece asked starts
    assert s.queries == 5 and s.unread == [] and s.truncated == []


def test_a_filtered_report_is_not_sized_by_the_store(tmp_path, fake, monkeypatch):  # noqa: F811
    # the store's count is of every record: a report filtered to one port that fits in one query is asked as one
    from datetime import UTC, datetime

    from illumio_ops.domain.filter import FilterSpec
    from illumio_ops.domain.values import DataOrigin
    from illumio_ops.store.flowdb.flows import upsert_flows
    from tests.services.reports.test_findings import flow
    ctx = configured_ctx(tmp_path)
    with ctx.flows().connect() as conn:
        upsert_flows(conn, [flow(port=5000 + i) for i in range(10)], origin=DataOrigin.INGEST,
                     now=datetime(2026, 10, 25, tzinfo=UTC))
    d1, d3 = datetime(2026, 10, 22, tzinfo=UTC), datetime(2026, 10, 24, tzinfo=UTC)
    asked = _pieces(monkeypatch, lambda a, b: ([], False))
    s = predicted_summary(ctx, FilterSpec(start=d1, end=d3, ports=[{"port": 443, "proto": 6}]), max_results=10)
    assert [a for a, _ in asked] == [d1] and s.queries == 1  # the whole period, asked once
