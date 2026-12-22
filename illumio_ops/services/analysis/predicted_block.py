"""Predicted blocks (spec §6.5.3 預計阻擋, §6.6 F1): the PCE recomputes a filter's flows against the draft
policy (async query, then update_rules, about a minute), and each flow is shown with the deny rules that
would block it. Not stored: the answer changes with every draft edit (spec §6.4)."""
from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from illumio_ops.domain.filter import (
    FilterSpec,
    FlowCondition,
    ip_list_hrefs,
    label_group_hrefs,
    matches,
    service_hrefs,
    to_pce_payload,
)
from illumio_ops.domain.flows import (
    FlowRecord,
    FlowShapeError,
    group_pairs,
    normalize_flow,
    record_key,
)
from illumio_ops.domain.policy import DraftView, RuleRef, index_rules, parse_draft
from illumio_ops.domain.values import KNOWN_DRAFT_POLICY_DECISIONS, CapabilityState
from illumio_ops.pce.async_query import PceQueryError, run_traffic_query
from illumio_ops.pce.policy import fetch_policy_names, fetch_rule_sets
from illumio_ops.services.collect.windows import asked_end, day_end
from illumio_ops.services.context import AppContext
from illumio_ops.services.flowsource import FlowRow, pair_row, records_into_workloads
from illumio_ops.store.flowdb import capabilities, ip_lists, policy_objects
from illumio_ops.store.flowdb.db import StaleGeneration

_ALWAYS = (datetime(1970, 1, 1, tzinfo=UTC), datetime(9999, 1, 1, tzinfo=UTC))
DECIDED = KNOWN_DRAFT_POLICY_DECISIONS - {"unknown"}  # a draft decision the PCE gave


class PredictedRow(BaseModel):
    flow: FlowRow
    draft_decision: str
    blocking_rules: list[str]
    allow_rules: list[str]
    essential_service_rules: list[str]


class PredictedBlock(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    rows: list[PredictedRow]
    rules: dict[str, RuleRef]
    capped: bool          # the PCE stopped at max_results
    limit_hit: bool       # more rows than `limit` were returned
    computed_at: datetime
    unsupported: bool     # this PCE does not recompute drafts (update_rules answers 404)
    missing_rules: list[str]  # rule hrefs a flow named that the draft no longer has


@dataclass
class _Recompute:
    at: datetime
    rows: Iterator[PredictedRow]  # each connection once, the residual filter applied
    rules: dict[str, RuleRef]
    capped: bool
    unsupported: bool
    gen: int


def draft_records(raws: list[dict[str, Any]]) -> tuple[list[FlowRecord], dict[str, DraftView]]:
    """The recomputed rows as flow records, with each record's draft decision and rules. Each PCE row is let go
    once read (the list is emptied): 200,000 of them are most of the memory a recompute holds."""
    views: dict[str, DraftView] = {}
    records: list[FlowRecord] = []
    raws.reverse()
    while raws:
        raw = raws.pop()
        try:
            rec = normalize_flow(raw)
        except FlowShapeError:
            continue
        records.append(rec)
        views[record_key(rec)] = parse_draft(raw)
    return records, views


# The PCE's "All Workloads" as a traffic query's destination: managed and unmanaged workloads, Kubernetes workloads
# among them. Lab 2026-12-03, 12 hours: the 4,132 records into a managed host all came back with it (164 of them into
# Kubernetes workloads), out of 7,860 instead of 20,409 records, in a third of the time.
ALL_WORKLOADS: list[list[dict[str, Any]]] = [[{"actors": "ams"}]]


def _recompute(ctx: AppContext, spec: FilterSpec, *, max_results: int, deadline_seconds: int,
               own_from: datetime | None = None, own_until: datetime | None = None,
               into_workloads: bool = False) -> _Recompute:
    """own_from / own_until: only the connections first seen at or after the one and before the other (one window
    of a period read in pieces: a record a day long comes back from both halves of a split day, one over midnight
    from both days, and the PCE's end is inclusive, so a sighting exactly at a split comes back from both sides —
    a connection belongs to the one piece holding its first sighting)."""
    at = datetime.now(UTC)
    fdb = ctx.flows()
    gen = fdb.generation  # noted before the settings it goes with: an answer from a switched-away PCE is dropped
    settings = ctx.settings.current()
    # a window ending at a UTC midnight is asked to the second before: the end is inclusive, and 00:00:00 belongs
    # to the day after (collect/windows.py)
    asked = spec.model_copy(update={"end": asked_end(spec.start, spec.end)})
    payload, residual = to_pce_payload(asked, max_results=max_results, query_name="illumio-ops predicted blocks",
                                       label_hrefs={})
    # into_workloads: only the flows into a workload are of use (the readiness count, _Tally.add) — asked of the PCE
    # when no destination condition is pushed already (one there is ANDed by the PCE's own rules, not added here)
    if into_workloads and payload["destinations"]["include"] == [[]]:
        payload["destinations"]["include"] = ALL_WORKLOADS
    # The PCE answered the time window (a daily flow bucket may reach past it); only the conditions it could
    # not take are checked here.
    residual = residual.model_copy(update={"start": _ALWAYS[0], "end": _ALWAYS[1]})
    with fdb.connect() as conn:
        nets = ip_lists.networks(conn, ip_list_hrefs(residual))
        groups = policy_objects.label_groups(conn, label_group_hrefs(residual))
        ports = policy_objects.service_ports(conn, service_hrefs(residual))
    deadline = time.monotonic() + deadline_seconds
    with ctx.pce_client(settings.pce) as client:
        try:
            result = run_traffic_query(client, payload, deadline=deadline, compute_draft=True)
        except PceQueryError as exc:
            if exc.stage == "update_rules" and exc.status == 404:
                with fdb.writing(gen) as conn:
                    capabilities.record(conn, "draft_recompute", CapabilityState.UNSUPPORTED,
                                        "update_rules answered 404", at)
                return _Recompute(at=at, rows=iter(()), rules={}, capped=False, unsupported=True, gen=gen)
            raise
        rules = index_rules(fetch_rule_sets(client, "draft", deadline=deadline),
                            **fetch_policy_names(client, "draft", deadline=deadline).__dict__)
    records, views = draft_records(result.rows)

    def rows() -> Iterator[PredictedRow]:
        # A connection both VENs reported is one row with both ends' attributes, filtered as such (P3 final
        # review #13); its draft evidence is both ends' rules.
        for primary, partner in group_pairs(records):
            first = primary.first_detected if partner is None else min(primary.first_detected, partner.first_detected)
            if (own_from is not None and first < own_from) or (own_until is not None and first >= own_until):
                continue
            flow = pair_row(primary, partner)
            if not matches(residual, flow.model_dump(), ip_lists=nets, label_groups=groups, services=ports):
                continue
            ends = [views[record_key(primary)]] + ([views[record_key(partner)]] if partner is not None else [])
            decision = next((v.draft_decision for v in ends if v.draft_decision.startswith("blocked")),
                            ends[0].draft_decision)
            yield PredictedRow(
                flow=flow, draft_decision=decision,
                blocking_rules=_union(h for v in ends for h in v.deny_rule_hrefs + v.override_deny_hrefs),
                allow_rules=_union(h for v in ends for h in v.allow_rule_hrefs),
                essential_service_rules=_union(h for v in ends for h in v.essential_service_rules))
    return _Recompute(at=at, rows=rows(), rules=rules, capped=result.capped, unsupported=False, gen=gen)


def predict_blocks(ctx: AppContext, spec: FilterSpec, *, limit: int = 1000, max_results: int = 200_000,
                   deadline_seconds: int = 900) -> PredictedBlock:
    rc = _recompute(ctx, spec, max_results=max_results, deadline_seconds=deadline_seconds)
    if rc.unsupported:
        return PredictedBlock(rows=[], rules={}, capped=False, limit_hit=False, computed_at=rc.at, unsupported=True,
                              missing_rules=[])
    rows = list(rc.rows)
    if ctx.flows().generation != rc.gen:
        raise StaleGeneration
    named = {h for r in rows for h in (*r.blocking_rules, *r.allow_rules)}
    return PredictedBlock(rows=rows[:limit], rules={h: rc.rules[h] for h in sorted(named) if h in rc.rules},
                          capped=rc.capped, limit_hit=len(rows) > limit, computed_at=rc.at, unsupported=False,
                          missing_rules=sorted(named - rc.rules.keys()))


class PredictedGroup(BaseModel):
    dst_app: str | None
    rule_href: str
    flows: int
    connections: int


class PredictedSummary(BaseModel):
    """A draft recompute counted by destination app and blocking rule (the readiness report): the rows are
    counted as they come and not kept."""
    model_config = ConfigDict(arbitrary_types_allowed=True)
    groups: list[PredictedGroup]  # most connections first
    rules: dict[str, RuleRef]
    blocked_flows: int
    blocked_connections: int
    undetermined_flows: int  # the PCE gave no draft decision: zero blocked is then not a confirmed answer
    capped: bool  # still incomplete: a window at the row limit that could not be split further (see truncated)
    computed_at: datetime
    unsupported: bool
    missing_rules: list[str]
    queries: int = 1  # recomputes asked of the PCE: one for the whole period, more when it was read in pieces
    truncated: list[tuple[datetime, datetime]] = []  # the pieces that still came back at the row limit
    unread: list[tuple[datetime, datetime]] = []  # the pieces not asked: the time the summary may take was up


MAX_SPLITS = 3  # a UTC day at the row limit is halved this many times (three hours a piece), as rule_usage
# A window the store holds more records of (into a workload: flowsource.records_into_workloads) than this share of the
# row limit is split without asking the PCE: it would stop at the limit, and a query that does takes the longest (lab
# .106: about 90 seconds, against 30 to 45 for one under it).
EXPECTED_SHARE = 0.9


class _Tally:
    def __init__(self) -> None:
        self.counts: dict[tuple[str | None, str], list[int]] = {}
        self.flows = self.connections = self.undetermined = self.queries = 0
        self.rules: dict[str, RuleRef] = {}
        self.truncated: list[tuple[datetime, datetime]] = []
        self.unread: list[tuple[datetime, datetime]] = []
        self.unsupported = False  # the PCE has no draft recompute (update_rules answered 404): nothing more is asked

    def add(self, rc: _Recompute, app_key: str) -> None:
        for row in rc.rows:
            # a Deny Rule acts at whichever end has a VEN: the source's stops a connection out to a switch as well
            # (lab .106: 60 000 of the 64 000 a draft rule would block in a week were out to network devices)
            # — to a workload: other addresses are not asked for (ALL_WORKLOADS), nor counted when a filter brings them.
            if row.flow.dst_href is None or not (row.flow.dst_managed or row.flow.src_managed):
                continue
            if row.draft_decision not in DECIDED:
                self.undetermined += 1
                continue
            if not row.draft_decision.startswith("blocked"):
                continue
            self.flows += 1
            self.connections += row.flow.num_connections
            for href in row.blocking_rules or ["?"]:
                c = self.counts.setdefault((row.flow.dst_labels.get(app_key), href), [0, 0])
                c[0] += 1
                c[1] += row.flow.num_connections
        self.rules.update(rc.rules)


def _walk(ctx: AppContext, spec: FilterSpec, a: datetime, b: datetime, depth: int, tally: _Tally, *,
          own_from: datetime | None, own_until: datetime | None = None, app_key: str, max_results: int,
          deadline_seconds: int, gen: int, stop_at: float, expected: Callable[[datetime, datetime], int]) -> None:
    if time.monotonic() >= stop_at:  # no new query once the time is up: the piece is named as not read
        tally.unread.append((a, b))
        return
    split = depth < MAX_SPLITS and expected(a, b) > max_results * EXPECTED_SHARE
    if not split:
        rc = _recompute(ctx, spec.model_copy(update={"start": a, "end": b}), max_results=max_results,
                        deadline_seconds=deadline_seconds, own_from=own_from, own_until=own_until,
                        into_workloads=True)
        if rc.gen != gen:
            raise StaleGeneration
        tally.queries += 1
        if rc.unsupported:
            tally.unsupported = True
            return
        if not (rc.capped and depth < MAX_SPLITS):
            if rc.capped:
                tally.truncated.append((a, b))
            tally.add(rc, app_key)
            return
        del rc  # not held while the halves are read
    mid = a + (b - a) / 2
    for x, y, f, u in ((a, mid, own_from, mid), (mid, b, mid, own_until)):
        if not tally.unsupported:
            _walk(ctx, spec, x, y, depth + 1, tally, own_from=f, own_until=u, app_key=app_key,
                  max_results=max_results, deadline_seconds=deadline_seconds, gen=gen, stop_at=stop_at,
                  expected=expected)


def predicted_summary(ctx: AppContext, spec: FilterSpec, *, app_key: str = "app", max_results: int = 200_000,
                      deadline_seconds: int = 900, budget_seconds: int | None = None) -> PredictedSummary:
    """One recompute for the whole period; when the PCE stops at `max_results` (its answer is then a part, and
    which part is the PCE's choice) the period is read again a UTC day at a time, a day at the limit halved up to
    MAX_SPLITS times, and the pieces added — each connection once, in the piece holding its first sighting. What
    still comes back at the limit is kept and named in `truncated`. `deadline_seconds` is each recompute's own.
    A connection whose two ends' records fall in different pieces (seen by one VEN just before a split and by the
    other just after) is counted once per end: the pieces are paired apart, as in rule_usage.
    Only the flows into a workload are asked for (ALL_WORKLOADS): the others are not counted. A window the store
    already holds more of than the PCE would give back is not asked but split (EXPECTED_SHARE), when the report has no
    filter of its own. `budget_seconds`: no
    query starts after this long (one running then finishes); the pieces left are named in `unread`, so the counts
    are then a floor. Lab .106, 2026-12-03..12-10: every query at the limit took about 90 seconds and its afternoons came
    back at the limit even three hours at a time; at the first day's pace the week would have taken about an hour
    and a half (the run was stopped after its first day)."""
    tally = _Tally()
    stop_at = time.monotonic() + budget_seconds if budget_seconds is not None else float("inf")
    at, gen = datetime.now(UTC), ctx.flows().generation

    sized = spec.condition() == FlowCondition()  # the store's count is of every record: a filtered report is not sized by it

    def expected(a: datetime, b: datetime) -> int:
        return records_into_workloads(ctx, a, b) if sized else 0
    walk = expected(spec.start, spec.end) > max_results * EXPECTED_SHARE
    if not walk:
        rc = _recompute(ctx, spec, max_results=max_results, deadline_seconds=deadline_seconds, into_workloads=True)
        at, gen = rc.at, rc.gen
        tally.queries = 1
        tally.unsupported = rc.unsupported
        if rc.capped and not rc.unsupported:
            del rc  # not held while the days are read
            walk = True
        else:
            tally.add(rc, app_key)
    if walk:
        cur = spec.start
        while cur < spec.end and not tally.unsupported:
            nxt = min(day_end(cur), spec.end)  # a UTC day (collect/windows.py): its records are that day's alone
            _walk(ctx, spec, cur, nxt, 0, tally, own_from=None if cur == spec.start else cur, app_key=app_key,
                  max_results=max_results, deadline_seconds=deadline_seconds, gen=gen, stop_at=stop_at,
                  expected=expected)
            cur = nxt
    unsupported = tally.unsupported
    if ctx.flows().generation != gen:
        raise StaleGeneration
    named = {h for _, h in tally.counts if h != "?"}
    groups = sorted((PredictedGroup(dst_app=app, rule_href=h, flows=f, connections=n)
                     for (app, h), (f, n) in tally.counts.items()),
                    key=lambda g: (-g.connections, g.dst_app or "", g.rule_href))
    return PredictedSummary(groups=groups, rules={h: tally.rules[h] for h in sorted(named) if h in tally.rules},
                            blocked_flows=tally.flows, blocked_connections=tally.connections,
                            undetermined_flows=tally.undetermined, capped=bool(tally.truncated),
                            computed_at=at, unsupported=unsupported, missing_rules=sorted(named - tally.rules.keys()),
                            queries=tally.queries, truncated=tally.truncated, unread=tally.unread)


def _union(hrefs: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(hrefs))
