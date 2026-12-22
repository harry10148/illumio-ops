"""Rule usage (P5c-1, user 2026-10-29: plan A): which draft rules the period's traffic used, from the PCE's own
draft recompute (async query + update_rules), a day at a time."""
from datetime import UTC, datetime, timedelta

import pytest

from illumio_ops.pce.async_query import AsyncQueryResult, PceQueryError
from illumio_ops.pce.policy import PendingItem, PolicyNames, parse_pending
from illumio_ops.services.analysis import rule_usage
from tests.services.collect.conftest import configured_ctx, raw_flow

NOW = datetime(2026, 10, 28, 1, tzinfo=UTC)
START, END = datetime(2026, 10, 25, tzinfo=UTC), datetime(2026, 10, 28, tzinfo=UTC)
ALLOW = "/orgs/1/sec_policy/draft/rule_sets/1/sec_rules/10"
IDLE = "/orgs/1/sec_policy/draft/rule_sets/1/sec_rules/11"
DENY = "/orgs/1/sec_policy/draft/rule_sets/2/deny_rules/20"
RULE_SETS = [
    {"href": "/orgs/1/sec_policy/draft/rule_sets/1", "name": "Web", "rules": [
        {"href": ALLOW, "enabled": True, "consumers": [], "providers": [], "ingress_services": []},
        {"href": IDLE, "enabled": True, "consumers": [], "providers": [], "ingress_services": []}],
     "deny_rules": []},
    {"href": "/orgs/1/sec_policy/draft/rule_sets/2", "name": "Guard", "rules": [],
     "deny_rules": [{"href": DENY, "enabled": True, "consumers": [], "providers": [], "ingress_services": []}]},
]


def row(i, day, *, decision="allowed", allow=(), deny=(), conns=1, direction="outbound", src_app="Web",
        dst_app="DB", port=443):
    first = datetime(2026, 10, day, 3, tzinfo=UTC) + timedelta(seconds=i)
    r = raw_flow(i, first, first + timedelta(minutes=5), direction=direction, port=port)
    r["src"]["workload"]["labels"] = [{"key": "app", "value": src_app}]
    r["dst"]["workload"]["labels"] = [{"key": "app", "value": dst_app}]
    r["num_connections"] = conns
    r["draft_policy_decision"] = decision
    r["rules"] = [{"href": h} for h in allow]
    r["enforcement_boundaries"] = [{"href": h} for h in deny]
    return r


class FakePce:
    def __init__(self, rows):
        self.rows, self.payloads, self.fail = rows, [], None

    def __call__(self, client, payload, *, deadline, compute_draft=False, delete_after=True):
        assert compute_draft
        self.payloads.append(payload)
        if self.fail:
            raise self.fail
        a, b = datetime.fromisoformat(payload["start_date"]), datetime.fromisoformat(payload["end_date"])
        rows = [dict(r) for r in self.rows
                if a <= datetime.fromisoformat(r["timestamp_range"]["first_detected"]) < b]
        return AsyncQueryResult(rows=rows, matches_count=len(rows), flows_count=len(rows),
                                capped=len(rows) >= payload["max_results"])


@pytest.fixture
def pce(monkeypatch):
    fake = FakePce([row(1, 25, allow=[ALLOW], conns=3), row(2, 26, allow=[ALLOW], conns=4),
                    row(3, 26, decision="blocked_by_boundary", deny=[DENY], conns=2),
                    row(4, 27, decision="potentially_blocked", conns=5, src_app="Batch", port=1433)])
    monkeypatch.setattr(rule_usage, "run_traffic_query", fake)
    monkeypatch.setattr(rule_usage, "fetch_rule_sets", lambda client, pversion, *, deadline: RULE_SETS)
    monkeypatch.setattr(rule_usage, "fetch_policy_names",
                        lambda client, pversion, *, deadline: PolicyNames(labels={}, names={}))
    monkeypatch.setattr(rule_usage, "fetch_pending", lambda client, *, deadline: [])
    return fake


@pytest.fixture
def ctx(tmp_path):
    return configured_ctx(tmp_path)


def test_hits_counted_per_rule(ctx, pce):
    u = rule_usage.rule_usage(ctx, start=START, end=END, now=NOW)
    assert (u.hits[ALLOW].flows, u.hits[ALLOW].connections) == (2, 7)
    assert u.hits[ALLOW].top_pairs == [("Web", "DB", 7)]
    assert IDLE not in u.hits and set(u.rules) == {ALLOW, IDLE, DENY}


def test_pair_counted_once(ctx, pce):
    """Both VENs reported the same connection: one connection, both ends' rules."""
    a = row(9, 25, allow=[ALLOW], conns=6, direction="outbound")
    b = row(9, 25, allow=[ALLOW], conns=6, direction="inbound")
    pce.rows = [a, b]
    u = rule_usage.rule_usage(ctx, start=START, end=END, now=NOW)
    assert (u.hits[ALLOW].flows, u.hits[ALLOW].connections) == (1, 6)


def test_deny_rule_hits(ctx, pce):
    u = rule_usage.rule_usage(ctx, start=START, end=END, now=NOW)
    assert (u.hits[DENY].flows, u.hits[DENY].connections) == (1, 2)


def test_no_rule_groups(ctx, pce):
    u = rule_usage.rule_usage(ctx, start=START, end=END, now=NOW)
    assert [(g.src_app, g.dst_app, g.port, g.connections) for g in u.no_rule] == [("Batch", "DB", 1433, 5)]


def test_windows_are_utc_days(ctx, pce):
    """The PCE keeps traffic by UTC day; a window touching two days comes back as one record per connection holding
    both days' counts, dated from the first (lab and SaaS, 2026-11-14) — in days of a zone eight hours ahead every
    day after the first was skipped as a record of the day before. A window is a UTC day, asked to its last second."""
    rule_usage.rule_usage(ctx, start=START, end=END, now=NOW)
    assert [(p["start_date"], p["end_date"]) for p in pce.payloads] == [
        ("2026-10-25T00:00:00Z", "2026-10-25T23:59:59Z"), ("2026-10-26T00:00:00Z", "2026-10-26T23:59:59Z"),
        ("2026-10-27T00:00:00Z", "2026-10-27T23:59:59Z")]
    assert all(p["max_results"] == rule_usage.PER_QUERY for p in pce.payloads)
    pce.payloads.clear()
    start = START + timedelta(hours=16)
    rule_usage.rule_usage(ctx, start=start, end=start + timedelta(days=1), now=NOW)
    assert [(p["start_date"], p["end_date"]) for p in pce.payloads] == [
        ("2026-10-25T16:00:00Z", "2026-10-25T23:59:59Z"), ("2026-10-26T00:00:00Z", "2026-10-26T16:00:00Z")]


def test_capped_window_halved_then_truncated(ctx, pce, monkeypatch):
    monkeypatch.setattr(rule_usage, "PER_QUERY", 1)
    pce.rows = [row(i, 25, allow=[ALLOW]) for i in range(4)]
    u = rule_usage.rule_usage(ctx, start=START, end=START + timedelta(days=1), now=NOW)
    # only the half holding the rows splits again: the day, then 00-12, 00-06, 03-06 (three splits), cut short
    assert u.truncated == [(datetime(2026, 10, 25, 3, tzinfo=UTC), datetime(2026, 10, 25, 6, tzinfo=UTC))]
    assert len(pce.payloads) == 1 + 2 + 2 + 2


def test_unsupported_when_update_rules_404(ctx, pce):
    pce.fail = PceQueryError("update_rules", 404)
    u = rule_usage.rule_usage(ctx, start=START, end=END, now=NOW)
    assert u.unsupported and u.hits == {}


def test_query_failure_raises(ctx, pce):
    pce.fail = PceQueryError("poll", 500)
    with pytest.raises(PceQueryError):
        rule_usage.rule_usage(ctx, start=START, end=END, now=NOW)


def test_pending_parsed():
    body = {"rule_sets": [{"href": "/orgs/1/sec_policy/draft/rule_sets/663", "name": "G_Deny",
                           "update_type": "create", "updated_at": "2026-08-04T02:19:25.504Z"}], "ip_lists": []}
    assert parse_pending(body) == [PendingItem(kind="rule_sets", href="/orgs/1/sec_policy/draft/rule_sets/663",
                                               name="G_Deny", update_type="create",
                                               updated_at="2026-08-04T02:19:25.504Z")]


def test_no_rule_total_counts_every_group(ctx, pce, monkeypatch):
    """Lab 2026-10-29: the KPI added up only the 50 groups shown."""
    monkeypatch.setattr(rule_usage, "NO_RULE_TOP", 1)
    pce.rows = [row(5, 25, decision="potentially_blocked", conns=5, port=1433),
                row(6, 25, decision="potentially_blocked", conns=2, port=22)]
    u = rule_usage.rule_usage(ctx, start=START, end=END, now=NOW)
    assert len(u.no_rule) == 1 and u.no_rule_connections == 7


# ── final review (Codex, 2026-10-30) ─────────────────────────────────────────

def test_record_in_two_windows_counted_once(ctx, pce, monkeypatch):
    """Review #1: a daily-bucket record overlaps both halves of a split day; it belongs to the window holding its
    first sighting and is counted there only."""
    monkeypatch.setattr(rule_usage, "PER_QUERY", 2)
    r = row(1, 25, allow=[ALLOW], conns=6)
    r["timestamp_range"] = {"first_detected": "2026-10-25T01:00:00Z", "last_detected": "2026-10-25T23:00:00Z"}

    def answer_overlap(client, payload, **kw):
        pce.payloads.append(payload)
        a, b = datetime.fromisoformat(payload["start_date"]), datetime.fromisoformat(payload["end_date"])
        rows = [dict(r)] if a < datetime(2026, 10, 25, 23, tzinfo=UTC) and b > datetime(2026, 10, 25, 1, tzinfo=UTC) \
            else []
        rows += [row(50 + i, 25) for i in range(2)] if (b - a).days >= 1 else []  # the whole day caps: split
        return AsyncQueryResult(rows=rows, matches_count=len(rows), flows_count=len(rows), capped=len(rows) >= 2)
    monkeypatch.setattr(rule_usage, "run_traffic_query", answer_overlap)
    u = rule_usage.rule_usage(ctx, start=START, end=START + timedelta(days=1), now=NOW)
    assert (u.hits[ALLOW].flows, u.hits[ALLOW].connections) == (1, 6)


def test_rules_counted_by_decision(ctx, pce):
    """Review #2: allowed across a boundary is not the Deny Rule blocking it; blocked by an override deny is not the
    allow rule allowing it."""
    pce.rows = [row(1, 25, decision="allowed_across_boundary", allow=[ALLOW], deny=[DENY], conns=3),
                row(2, 25, decision="blocked_by_override_deny", allow=[IDLE], conns=2)]
    pce.rows[1]["override_deny_rules"] = [{"href": DENY}]
    u = rule_usage.rule_usage(ctx, start=START, end=END, now=NOW)
    assert u.hits[ALLOW].connections == 3 and IDLE not in u.hits
    assert u.hits[DENY].connections == 2  # the override deny that did block


def test_undetermined_not_no_rule(ctx, pce):
    """Review #3: no draft decision says nothing about rules; counted apart and said."""
    pce.rows = [row(1, 25, decision="unknown", conns=6)]
    u = rule_usage.rule_usage(ctx, start=START, end=END, now=NOW)
    assert u.no_rule_connections == 0 and u.undetermined_connections == 6


def test_what_no_rule_can_act_on_or_the_ven_lets_through_is_not_missing_a_rule(ctx, pce):
    """.106, one day: of 5.5 million connections "no rule allows", 1.2 million were between two addresses without a VEN,
    0.5 million the VENs let through by themselves, and 0.1 million were a firewall's records of replies."""
    no_ven = row(5, 27, decision="potentially_blocked", conns=100, port=8443)
    for end in ("src", "dst"):
        no_ven[end]["workload"]["managed"] = False
    no_ven |= {"client_type": "flowlink", "policy_decision": "unknown"}
    built_in = row(6, 27, decision="potentially_blocked", conns=30, port=53) | {"policy_decision": "allowed"}
    built_in_in = row(6, 27, decision="potentially_blocked", conns=30, port=53, direction="inbound") | {
        "policy_decision": "allowed"}
    one_end = row(7, 27, decision="potentially_blocked", conns=4, port=1521) | {"policy_decision": "allowed"}
    out_only = row(8, 27, decision="potentially_blocked", conns=8, port=53) | {"policy_decision": "allowed"}
    out_only["dst"]["workload"]["managed"] = False
    pce.rows += [no_ven, built_in, built_in_in, one_end, out_only]
    for r in pce.rows[:4]:
        r["policy_decision"] = "potentially_blocked"
    u = rule_usage.rule_usage(ctx, start=START, end=END, now=NOW)
    assert (u.no_rule_connections, u.built_in_connections, u.no_ven_connections) == (9, 38, 100)
    # 1521: the destination has a VEN that reported nothing, so nothing says it lets the connection in
    assert {(g.src_app, g.port) for g in u.no_rule} == {("Batch", 1433), ("Web", 1521)}


def test_a_network_devices_record_of_a_reply_is_no_connection(ctx, pce):
    first = datetime(2026, 10, 27, 5, tzinfo=UTC)
    asked = raw_flow(7, first, first + timedelta(minutes=1), direction="outbound", port=443) | {
        "client_type": "server", "policy_decision": "potentially_blocked", "draft_policy_decision": "potentially_blocked",
        "num_connections": 2}
    reply = raw_flow(8, first, first + timedelta(minutes=1), direction="outbound", port=40123) | {
        "client_type": "flowlink", "policy_decision": "unknown", "state": "snapshot",
        "draft_policy_decision": "potentially_blocked", "num_connections": 50}
    reply["src"], reply["dst"] = asked["dst"], asked["src"]
    pce.rows[:] = [asked, reply]
    assert rule_usage.rule_usage(ctx, start=START, end=END, now=NOW).no_rule_connections == 2


def test_replies_are_judged_with_one_read_per_pair_of_hosts(ctx):
    """.106: a read per candidate made a week of rule usage run past 20 minutes; its candidates are a few pairs' thousands."""
    from illumio_ops.domain.flows import normalize_flow, record_key
    from illumio_ops.services.flowsource import record_echoes
    first = datetime(2026, 10, 27, 5, tzinfo=UTC)
    records = {}
    for i in range(50):
        raw = raw_flow(1, first + timedelta(minutes=i), first + timedelta(minutes=i), direction="outbound", port=40000 + i)
        r = normalize_flow(raw | {"client_type": "flowlink", "policy_decision": "unknown"})
        records[record_key(r)] = r
    reads = []
    with ctx.flows().connect() as conn:
        conn.set_trace_callback(lambda sql: reads.append(sql) if "FROM flows" in sql else None)
        record_echoes(conn, records)
    assert len(reads) == 2  # the two directions
