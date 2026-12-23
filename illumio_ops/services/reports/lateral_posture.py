"""The lateral movement posture report (spec §6.5.5 flagship): exposure now and after enforcement, the critical
assets and where to cut, the period's detections, cross-environment management connections, and directory and
authentication traffic (roadmap: P5 adds that section). Every number comes from what the analysis jobs stored;
nothing is recomputed here."""
from __future__ import annotations

import dataclasses
import json
import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any

from illumio_ops.domain.exposure import GRAPH_COUNTED, stored_metric
from illumio_ops.domain.focus import exposure_items
from illumio_ops.domain.identity import key_outside
from illumio_ops.domain.lateral import HostInfo
from illumio_ops.domain.report import (
    CAVEATS_MAX,
    FINDING_HOSTS_MAX,
    BarBlock,
    Column,
    Finding,
    Kpi,
    ReportDocument,
    Section,
    TableBlock,
    TextBlock,
)
from illumio_ops.domain.values import FocusKind, IngestSource, Language, Severity
from illumio_ops.services.analysis.anomaly_inputs import directory_servers
from illumio_ops.services.analysis.context import LateralContext, load_lateral_context
from illumio_ops.services.analysis.lateral_defaults import Initiator, lateral_defaults
from illumio_ops.services.collect.mode import collects
from illumio_ops.services.context import AppContext
from illumio_ops.services.coverage import store_coverage
from illumio_ops.services.ondemand import ONDEMAND_MAX_ROWS, OnDemandFailed, pull_period
from illumio_ops.services.reports import method, reads
from illumio_ops.services.reports.common import (
    DECISION_KEYS,
    analysis_window,
    detector_name,
    earlier_record,
    host_key,
    host_keys,
    host_name,
    port_text,
    ports_text,
    tr,
    traced_host_names,
    workload_hrefs,
)
from illumio_ops.services.reports.detections import detection_content
from illumio_ops.services.reports.generate import (
    coverage_text,
    keeps_traffic,
    ondemand_lines,
    previous_period,
    traffic_covered,
)
from illumio_ops.services.reports.hints import hint
from illumio_ops.services.reports.registry import (
    BuildInput,
    _prepare_exposure,
    baseline_lead,
)
from illumio_ops.services.reports.render_html import fmt_time
from illumio_ops.services.reports.visibility import visibility_sections
from illumio_ops.store.flowdb import analysis
from illumio_ops.store.flowdb.db import db_day

DETECTION_ROWS = 1000
REACH_ROWS = 50
DIRECTORY_SOURCES = 20
STALE_AFTER = timedelta(hours=2)  # the exposure job runs hourly; older means at least one run was missed
FINDING_KINDS = {FocusKind.DETECTION.value: "rpt_action_detection",
                 FocusKind.EXPOSURE_ASSET.value: "rpt_action_exposure_asset",
                 FocusKind.PIVOT_HOST.value: "rpt_action_pivot_host",
                 FocusKind.CROSS_ENV.value: "rpt_action_cross_env"}
# The thing to do each kind of finding belongs to: (code, its one sentence).
FINDING_ACTIONS = {FocusKind.DETECTION.value: ("lat_detection", "rpt_act_lat_detection"),
                   FocusKind.EXPOSURE_ASSET.value: ("lat_exposure_asset", "rpt_act_lat_exposure_asset"),
                   FocusKind.PIVOT_HOST.value: ("lat_pivot_host", "rpt_act_lat_pivot_host"),
                   FocusKind.CROSS_ENV.value: ("lat_cross_env", "rpt_act_lat_cross_env")}
FINDINGS_MAX = 5  # findings the report lists: the first items of the focus list, after merging those that read alike
DIRECTORY_DETECTORS = ("auth_to_non_dc", "new_dc_client", "directory_surge")
EDGE_STATE_KEYS = {k: DECISION_KEYS[k] for k in ("allowed", "potentially_blocked", "unknown")}


def _snapshot_on_or_before(snaps: Sequence[tuple[str, dict[str, Any]]], day: str) -> tuple[str, dict[str, Any]] | None:
    found = None
    for d, metrics in snaps:
        if d <= day:
            found = (d, metrics)
    return found


def _with_exposure(focus: Mapping[str, Any] | None, exposure: Mapping[str, Any] | None,
                   baseline_full: bool, name: Callable[[str], str]) -> dict[str, Any] | None:
    """The focus list, plus the report's own pivots, critical assets reached and cross-environment connections when
    the list was made without an exposure (lightweight mode computes one for the report only): the report then lists
    them as findings, as the focus list would have, instead of "nothing to act on" beside them (.135, 2026-12-09).
    `name`: how the report's tables name a host (a workload the inventory lacks by what the flows called it), so that
    a finding names the host its table row does."""
    if exposure is None or ((focus or {}).get("sources_status") or {}).get("exposure") == "ok":
        return dict(focus) if focus is not None else None
    keys = {str(h["key"]) for h in exposure.get("hosts") or () if h.get("pivot_now")}
    keys |= {str(a["key"]) for a in exposure.get("assets") or () if a.get("sources_now")}
    added = [{"kind": i.kind.value, "severity": i.severity.value, "title_key": i.title_key, "why_key": i.why_key,
              "params": dict(i.params)}
             for i in exposure_items(exposure, names={k: name(k) for k in keys}, baseline_full=baseline_full)]
    return {**(focus or {}), "items": [*((focus or {}).get("items") or ()), *added]}


def _after_period(focus: Mapping[str, Any] | None, base: AppContext, end: datetime) -> dict[str, Any] | None:
    """The focus list with the detections first seen after the period's end said to be (after_period: when) and put
    last. The list is of the latest analysis, some hours after the period ended: a detection of those hours stood
    among the findings of a report whose own tables said the period had none of its kind (6.30.0)."""
    if focus is None:
        return None
    items = [dict(i) for i in focus.get("items") or ()]
    prefix = "det|"
    marks = [str(i.get("fingerprint", "")).removeprefix(prefix) for i in items if i.get("kind") == FocusKind.DETECTION.value]
    with reads.reading(base) as conn:
        first = analysis.first_seen_of(conn, marks)
    for i in items:
        at = first.get(str(i.get("fingerprint", "")).removeprefix(prefix))
        if i.get("kind") == FocusKind.DETECTION.value and at is not None and at >= end:
            i["after_period"] = at.isoformat()
    return {**focus, "items": sorted(items, key=lambda i: "after_period" in i)}


def _findings(focus: Mapping[str, Any] | None, hosts: Mapping[str, HostInfo], lang: Language,
              address_hosts: Mapping[str, HostInfo] | None = None,
              removed: Mapping[str, str] | None = None, tz: tzinfo | None = None) -> tuple[Finding, ...]:
    def shown(value: object) -> object:
        # A host is named as an operator knows it, never by its href or its ip:<address> key; a removed one by the
        # name and address it had in the period (traced_host_names), not "removed workload …a8f1eb" (6.19.0 reader
        # test, .106)
        if isinstance(value, str) and (value in hosts or value.startswith("ip:") or "workloads/" in value):
            return host_name(hosts, value, lang, address_hosts, removed)
        return value
    # Items that read the same (the same detection seen again, chains from one host to one target through different
    # hosts) are one finding naming every host involved: the list in rank order, the first of them keeping its place.
    merged: dict[tuple[str, str, str], tuple[Severity, list[str], str, str]] = {}
    for item in (focus or {}).get("items") or ():
        action = FINDING_KINDS.get(item.get("kind"))
        if action is None:
            continue
        raw = item.get("params") or {}
        params = {k: shown(v) for k, v in raw.items() if not isinstance(v, (dict, list))}
        # a detection about an account (account_fanout) has the account as its subject, "host" included (domain.focus):
        # it is not a host to list ("win10-jd\\it_admin" among the hosts involved: 6.19.3 acceptance, .106)
        account = raw.get("account")
        named = [shown(raw[k]) for k in ("host", "via", "target", "asset") if isinstance(raw.get(k), str) and raw[k]
                 and not (k == "host" and raw[k] == account and shown(raw[k]) == raw[k] and raw[k] not in hosts)]
        named += [shown(v) for k in ("sample_targets", "sample_sources") for v in raw.get(k) or () if isinstance(v, str)]
        title, why = tr(lang, item["title_key"], **params), tr(lang, item["why_key"], **params)
        if item.get("after_period"):
            why = " ".join((tr(lang, "rpt_lat_finding_after_period", at=fmt_time(str(item["after_period"]), tz)), why))
        key = (item["kind"], title, why)
        if key in merged:
            merged[key][1].extend(str(n) for n in named)
            continue
        if len(merged) == FINDINGS_MAX:
            continue  # still read on: a later item may read as one already listed
        merged[key] = (Severity(item.get("severity", "medium")), [str(n) for n in named], title, why)
    out = []
    for (kind, _, _), (severity, named_all, title, why) in merged.items():
        involved = list(dict.fromkeys(named_all))
        code, short = FINDING_ACTIONS[kind]
        out.append(Finding(severity=severity, hosts=tuple(involved[:FINDING_HOSTS_MAX]),
                           hosts_more=max(0, len(involved) - FINDING_HOSTS_MAX), title=title, why=why,
                           action=tr(lang, FINDING_KINDS[kind]), action_code=code, action_short=tr(lang, short)))
    return tuple(out)


class _Builder:
    def __init__(self, inp: BuildInput) -> None:
        self.inp, self.lang = inp, inp.lang
        self.base = inp.install or inp.ctx
        self._named: dict[str, str] = {}
        self.earlier: set[str] = set()  # removed Workloads whose name a managed host holds now (earlier_record)
        self.named: dict[str, str] = {}
        self.lc: LateralContext = load_lateral_context(inp.ctx, now=inp.now)
        self.critical_set = bool(self.lc.settings.critical_assets)
        # the exposure was computed for this report from the period's pulled traffic, as of the period's end
        self.exposure_pulled = False
        self.exposure_partial = False  # ... of which a part could not be read: its numbers are compared with none
        # On-demand pulls build against a throwaway traffic store, but detection availability belongs to the
        # install's configured collection mode, just as it does in run_detection().
        install = inp.install or inp.ctx
        self.detections_need_mode = not collects(install.settings.current(), IngestSource.TRAFFIC)

    def t(self, msg: str, /, **params: object) -> str:
        return tr(self.lang, msg, **params)

    def name(self, key: str) -> str:
        if key in self.named:
            return self.named[key]
        host = self.lc.hosts.get(key)
        if (host is not None and host.hostname) or key.startswith("ip:"):
            return host_name(self.lc.hosts, key, self.lang, self.lc.address_hosts)
        # not in the inventory (an unmanaged Workload, say): what the flows called it, as the workbench says it —
        # the inventory alone called it "removed" (6.15.0 on .106)
        if key not in self._named:
            from illumio_ops.services.hosts import display_names
            self._named[key] = display_names(self.inp.ctx, {key}, lang=self.lang).get(key) or host_name(
                self.lc.hosts, key, self.lang, self.lc.address_hosts)
        return self._named[key]

    def keys(self, **columns: Iterable[object]) -> dict[str, tuple[str | None, ...]]:
        """host_keys of a table's host columns, from what each row's cell was named from (a detection's subject may
        be an account: no key for that cell)."""
        return host_keys(**{col: (host_key(self.lc.hosts, k) for k in keys) for col, keys in columns.items()})


    # ── key metrics ──────────────────────────────────────────────────────────
    def kpis(self, exposure: Mapping[str, Any] | None, snaps: Sequence[tuple[str, dict[str, Any]]],
             detections_now: int, detections_before: int | None, detections_high: int = 0,
             set_aside: str | None = None, exposure_reason: str | None = None) -> tuple[Kpi, ...]:
        """set_aside: the note that the detection count leaves out the old rules' detections (method.py)."""
        inp = self.inp
        last_day = db_day(inp.end - timedelta(microseconds=1))
        prev_day = db_day(inp.start - timedelta(microseconds=1))
        last = _snapshot_on_or_before([s for s in snaps if s[0] >= db_day(inp.start)], last_day)
        before = _snapshot_on_or_before(snaps, prev_day)
        previous = None if before is None else before[1]
        computed = str((exposure or {}).get("computed_at") or "")
        at = fmt_time(computed, inp.tz)
        # an analysis made more than a period after the period ended is the state now, not the period's: nothing
        # is compared with the period before it (6.19.5 review: an old period regenerated in December compared
        # December's analysis with a snapshot from before that period, as "the previous period")
        made = datetime.fromisoformat(computed) if computed else None
        if made is not None and made.tzinfo is None:
            made = made.replace(tzinfo=UTC)
        of_period = made is not None and made - inp.end <= inp.end - inp.start

        recount: dict[str, Callable[[], int | None]] = {
                   "pivots_now": lambda: sum(1 for h in (exposure or {}).get("hosts") or () if h.get("pivot_now")),
                   "assets_reachable_now": lambda: sum(1 for a in (exposure or {}).get("assets") or ()
                                                       if a.get("sources_now")),
                   "cross_env_edges": lambda: (exposure or {}).get("cross_env_total")}

        def metric(key: str, metric_key: str, label_key: str) -> Kpi | None:
            """None when the number is not there (6.6.0): an exposure not computed yet, or — for the reachable
            assets — no critical asset chosen. The data notes say which (quality).

            One source on the page: the sections and the findings can only read the latest analysis, so the key
            numbers do too whenever there is one (6.19.4 reader test, .106: 12 cross-environment pairs from the
            period's last snapshot above, 13 in the table and the finding below, the note between them unread). The
            stored snapshots give only the previous number, counted alike (stored_metric)."""
            if exposure_reason is not None:
                value, prev = None, None
            elif exposure is not None:
                value, prev = recount[metric_key](), stored_metric(previous, metric_key) if of_period else None
            else:
                value, prev = stored_metric(None if last is None else last[1], metric_key), stored_metric(previous,
                                                                                                         metric_key)
            if value is None and exposure_reason is None:
                return None
            return Kpi(key=key, label=self.t(label_key), value=value, previous=None if self.exposure_partial else prev,
                       better="lower", note=exposure_reason, comparable=not self.exposure_partial)

        graph_keys = {"assets_reachable": "assets_reachable_now", "pivots": "pivots_now", "cross_env": "cross_env_edges"}
        assets = metric("assets_reachable", "assets_reachable_now", "rpt_lat_kpi_assets_reachable") \
            if self.critical_set else None
        pivots = metric("pivots", "pivots_now", "rpt_lat_kpi_pivots")
        cross = metric("cross_env", "cross_env_edges", "rpt_lat_kpi_cross_env")
        graph = [k for k in (assets, pivots, cross) if k is not None]
        if exposure is not None and graph:
            # one note, under the first of the numbers it names: under each it was said three times, and under the
            # first alone it read as about that one (6.19.5 preview and review)
            sep = "、" if self.lang is Language.ZH_TW else ", "
            # the first number's name leads the line its note is printed on ("<name>: <note>"): the others named
            # a pulled period's exposure is its own, recomputed up to its end: not "the latest analysis"
            with_key, alone_key = (("rpt_lat_kpi_period_with", "rpt_lat_kpi_period") if self.exposure_pulled
                                   else ("rpt_lat_kpi_latest_with", "rpt_lat_kpi_latest"))
            parts = [self.t(with_key, names=sep.join(k.label for k in graph[1:]), at=at)
                     if len(graph) > 1 else self.t(alone_key, at=at)]
            if not of_period:
                parts.append(self.t("rpt_lat_kpi_not_of_period"))
            else:
                if before is not None and any(k.previous is not None for k in graph):
                    parts.append(self.t("rpt_lat_kpi_prev_day", day=before[0]))
                recounted = [k for k in graph if k.previous is None and previous is not None
                             and previous.get(graph_keys[k.key]) is not None]
                if recounted:
                    parts.append(self.t("rpt_lat_kpi_prev_recounted", names=sep.join(k.label for k in recounted),
                                        version=GRAPH_COUNTED))
            first = graph[0]
            noted = first.model_copy(update={"note": self.joined(*parts)})
            assets, pivots, cross = (noted if k is first else k for k in (assets, pivots, cross))

        return (
            *((assets,) if assets is not None else ()),
            *((pivots,) if pivots is not None else ()),
            *((cross,) if cross is not None else ()),
            # how many are high or critical, and that each is a signal to check: "388 new detections" alone read
            # as 388 intrusions (6.19.1 reader test, .106 zh and en)
            # all left out (made by the old rules): no number, not a 0 read as "nothing found"
            *((Kpi(key="new_detections", label=self.t("rpt_det_kpi_new"),
                   value=detections_now if detections_now or set_aside is None else None,
                   previous=detections_before, better="lower",
                   note=self.joined(self.t("rpt_lat_kpi_detections_note", high=f"{detections_high:,}")
                                    if detections_now else None, set_aside)),) if not self.detections_need_mode else ()),
        )

    # ── sections ─────────────────────────────────────────────────────────────
    def exposure_section(self, exposure: Mapping[str, Any] | None,
                         snaps: Sequence[tuple[str, dict[str, Any]]]) -> Section | None:
        title = self.t("rpt_lat_sec_exposure")
        if exposure is None:
            return None
        hosts = exposure.get("hosts") or ()
        rows = (
            (self.t("rpt_lat_row_hosts"), exposure.get("nodes"), exposure.get("nodes")),
            (self.t("rpt_lat_row_edges"), exposure.get("edges_now"), exposure.get("edges_enforced")),
            (self.t("rpt_lat_row_pivots"), sum(1 for h in hosts if h.get("pivot_now")),
             sum(1 for h in hosts if h.get("pivot_enforced"))),
            (self.t("rpt_lat_row_max_reach"), max((h.get("reach_now", 0) for h in hosts), default=0),
             max((h.get("reach_enforced", 0) for h in hosts), default=0)),
        )
        table = TableBlock(title=self.t("rpt_lat_tbl_now_vs_enforced"), columns=(
            Column(key="metric", label=self.t("rpt_col_metric")),
            Column(key="now", label=self.t("rpt_col_now"), kind="number"),
            Column(key="enforced", label=self.t("rpt_col_enforced"), kind="number")),
            rows=rows, total_rows=len(rows), empty_text="")
        # a day counted another way (the internet in it, before 6.19.4) is a gap, not a bar beside this graph's
        in_period = [(d, stored_metric(m, "edges_now")) for d, m in snaps if db_day(self.inp.start) <= d]
        counted = any(v is not None for _, v in in_period)
        trend = BarBlock(title=self.t("rpt_lat_trend_edges"),
                         points=tuple((d[5:], v) for d, v in in_period) if counted else (),
                         empty_text=self.t("rpt_lat_trend_recounted", version=GRAPH_COUNTED) if in_period
                         else self.t("rpt_lat_trend_none"))
        intro = self.t("rpt_lat_exposure_intro", hops=exposure.get("hops"),
                       days=(datetime.fromisoformat(exposure["observation_to"])
                             - datetime.fromisoformat(exposure["observation_from"])).days)
        # the host pairs without a decision beside the table they change (6.19.1: a reader met them in the data
        # notes, pages after the table, and could not tell why the two columns differ)
        if exposure.get("unknown_edges"):
            intro += " " + self.t("rpt_lat_unknown_edges", n=exposure["unknown_edges"])
        if counted and any(v is None for _, v in in_period):
            intro += " " + self.t("rpt_lat_trend_gaps", version=GRAPH_COUNTED)
        return Section(id="exposure", title=title, intro=intro, blocks=(table, trend))

    def assets_section(self, exposure: Mapping[str, Any] | None) -> Section | None:
        title = self.t("rpt_lat_sec_assets")
        if exposure is None or not self.critical_set:  # no asset chosen: the section has no subject
            return None
        rows = []
        assets = sorted(exposure.get("assets") or (), key=lambda a: (-a.get("sources_now", 0), a["key"]))
        for a in assets:
            path = min(a.get("paths") or [[]], key=len)
            cuts = "; ".join(self.t("rpt_lat_cut_edge" if c["kind"] == "edge" else "rpt_lat_cut_node",
                                    src=self.name(c["src"]), dst=self.name(c.get("dst") or ""),
                                    ports=ports_text(c.get("ports")), asset=self.name(a["key"]),
                                    before=c["before"], after=c["after"]) for c in a.get("cuts") or ())
            rows.append((self.name(a["key"]), a.get("sources_now"), a.get("sources_enforced"),
                         " → ".join(self.name(k) for k in path), cuts or self.t("rpt_lat_no_cut")))
        empty = self.t("rpt_lat_assets_none")
        table = TableBlock(title=title, columns=(
            Column(key="asset", label=self.t("rpt_col_asset"), kind="host"),
            Column(key="now", label=self.t("rpt_col_sources_now"), kind="number"),
            Column(key="enforced", label=self.t("rpt_col_sources_enforced"), kind="number"),
            Column(key="path", label=self.t("rpt_col_shortest_path")),
            Column(key="cut", label=self.t("rpt_col_suggested_cut"))),
            rows=tuple(rows), total_rows=len(rows), empty_text=empty,
            host_keys=self.keys(asset=(a["key"] for a in assets)), host_section="connections")
        return Section(id="assets", title=title, intro=self.t("rpt_lat_assets_intro"), blocks=(table,))

    def reach_section(self, exposure: Mapping[str, Any] | None) -> Section | None:
        """The hosts that reach the most, the pivots among them first: one list (two until 6.21.0, with the pivots in
        both)."""
        title = self.t("rpt_lat_sec_reach")
        if exposure is None:
            return None
        hosts = sorted(exposure.get("hosts") or (), key=lambda h: (
            not h.get("pivot_now"), not h.get("pivot_enforced"), -h.get("reach_now", 0), h["key"]))
        shown = [h for h in hosts if h.get("reach_now") or h.get("pivot_now") or h.get("pivot_enforced")]

        def pivot(h: Mapping[str, Any]) -> str:
            if h.get("pivot_now"):
                return self.t("rpt_lat_pivot_both" if h.get("pivot_enforced") else "rpt_lat_pivot_now")
            return self.t("rpt_lat_pivot_after_only") if h.get("pivot_enforced") else ""
        rows = tuple((self.name(h["key"]), pivot(h), h.get("reach_now"), h.get("reach_enforced"))
                     for h in shown[:REACH_ROWS])
        table = TableBlock(title=title, columns=(
            Column(key="host", label=self.t("rpt_col_host"), kind="host"),
            Column(key="pivot", label=self.t("rpt_col_pivot")),
            Column(key="now", label=self.t("rpt_col_reach_now"), kind="number"),
            Column(key="enforced", label=self.t("rpt_col_reach_enforced"), kind="number")),
            rows=rows, total_rows=len(shown), empty_text=self.t("rpt_lat_reach_none"),
            host_keys=self.keys(host=(h["key"] for h in shown[:REACH_ROWS])), host_section="connections",
            limit_note=self.t("rpt_limit_top", shown=len(rows), total=len(shown)) if len(shown) > len(rows) else None)
        intro = self.t("rpt_lat_reach_intro", hops=exposure.get("hops"),
                       now=sum(1 for h in hosts if h.get("pivot_now")),
                       after=sum(1 for h in hosts if h.get("pivot_enforced")))
        # rows that are earlier records of a host now known by another key: the same machine may be listed twice
        # (6.19.3 acceptance, .106: "ca (earlier record …)" five times beside ca)
        if n := sum(1 for h in shown if earlier_record(str(h["key"]), self.earlier, self.lc.address_hosts)):
            intro += " " + self.t("rpt_lat_reach_earlier", n=n, total=len(shown))
        # addresses on the internet that connected in: said, or they read as hosts of the estate (.135: six)
        if n := sum(1 for h in shown if key_outside(str(h["key"]))):
            intro += " " + self.t("rpt_lat_reach_internet", n=n)
        return Section(id="reach", title=title, intro=intro, blocks=(table,))

    def findings_note(self, counts: Mapping[str, tuple[int, int]]) -> str:
        """How the findings were chosen, beside how many detections the period has: the findings are the first items
        of the focus list, so a period with hundreds of detections lists a few (6.19.0 reader test). Nothing in a
        lightweight install (no detector) or a period without detections."""
        total = sum(n for n, _ in counts.values())
        if self.detections_need_mode or not total:
            return ""
        return self.t("rpt_lat_findings_note", n=FINDINGS_MAX, total=total, high=sum(h for _, h in counts.values()),
                      section=self.t("rpt_det_sec_list"))

    def joined(self, *notes: str | None) -> str | None:
        parts = [n for n in notes if n]
        return (("" if self.lang is Language.ZH_TW else " ").join(parts)) or None

    def cross_env_section(self, exposure: Mapping[str, Any] | None) -> Section | None:
        title = self.t("rpt_lat_sec_cross_env")
        if exposure is None:
            return None
        edges = exposure.get("cross_env") or ()
        total = int(exposure.get("cross_env_total") or len(edges))
        rows = tuple((self.name(e["src"]), e.get("src_env"), self.name(e["dst"]), e.get("dst_env"),
                      ports_text(e.get("ports")), self.t(EDGE_STATE_KEYS.get(e.get("state", ""), "decision_unknown")))
                     for e in edges)
        table = TableBlock(title=title, columns=(
            Column(key="src", label=self.t("rpt_col_source"), kind="host"),
            Column(key="src_env", label=self.t("rpt_col_source_env")),
            Column(key="dst", label=self.t("rpt_col_destination"), kind="host"),
            Column(key="dst_env", label=self.t("rpt_col_destination_env")),
            Column(key="ports", label=self.t("rpt_col_ports")),
            Column(key="state", label=self.t("rpt_col_decision"))),
            rows=rows, total_rows=max(total, len(rows)), empty_text=self.t("rpt_lat_cross_env_none"),
            host_keys=self.keys(src=(e["src"] for e in edges), dst=(e["dst"] for e in edges)),
            host_section="connections",
            limit_note=self.t("rpt_limit_top", shown=len(rows), total=total) if total > len(rows) else None)
        return Section(id="cross_env", title=title,
                       intro=self.t("rpt_lat_cross_env_intro", key=self.lc.settings.environment_label_key),
                       blocks=(table,))

    def directory_section(self) -> Section:
        inp, lc = self.inp, self.lc
        title = self.t("rpt_lat_sec_directory")
        ds = directory_servers(inp.ctx, lc, lc.admin_ports, since=inp.start)
        servers: list[tuple[str, int | None, str]] = []
        ordered, declared_ips = sorted(ds.servers, key=self.name), sorted(ds.ips)
        # row for row; a declared range is not one address, so it has no host page
        server_keys = [*ordered, *(None if "/" in ip else f"ip:{ip}" for ip in declared_ips)]
        for key in ordered:
            basis = ("rpt_lat_dir_both" if key in ds.inferred and key in ds.declared
                     else "rpt_lat_dir_inferred" if key in ds.inferred else "rpt_lat_dir_declared")
            servers.append((self.name(key), ds.sources.get(key, 0), self.t(basis)))
        servers += [(ip, None, self.t("rpt_lat_dir_declared_ip")) for ip in declared_ips]
        server_table = TableBlock(title=self.t("rpt_lat_tbl_directory_servers"), columns=(
            Column(key="server", label=self.t("rpt_col_server"), kind="host"),
            Column(key="sources", label=self.t("rpt_col_sources_in_period"), kind="number"),
            Column(key="basis", label=self.t("rpt_col_basis"))),
            rows=tuple(servers), total_rows=len(servers), empty_text=self.t("rpt_lat_dir_none"),
            host_keys=self.keys(server=server_keys), host_section="connections")
        prev_start, _ = previous_period(inp.start, inp.end, inp.tz)
        prev_known = traffic_covered(inp.ctx, prev_start, inp.start, now=inp.now)
        with reads.reading(self.base) as conn:
            dets, det_total = analysis.detections_first_seen_between(conn, inp.start, inp.end, limit=DETECTION_ROWS)
        with reads.reading(inp.ctx) as conn:
            days = reads.utc_days(inp.start, inp.end)
            prev_days = reads.utc_days(prev_start, inp.start)
            top = reads.rollup_sources_on_ports(conn, days, ds.ports, limit=DIRECTORY_SOURCES) if ds.ports else []
            prev = reads.rollup_connections_of(conn, prev_days, ds.ports, [s for s, _ in top]) if ds.ports else {}
        directory_ports = {p for p, _ in ds.ports}
        relevant = [r for r in dets if r["detector"] in DIRECTORY_DETECTORS
                    or (r["detector"] == "suspicious_tool"
                        and json.loads(r["summary_json"]).get("port") in directory_ports)]
        det_table = TableBlock(title=self.t("rpt_lat_tbl_directory_detections"), columns=(
            Column(key="detector", label=self.t("rpt_col_detector")),
            Column(key="subject", label=self.t("rpt_col_subject"), kind="host"),
            Column(key="detail", label=self.t("rpt_col_detail")),
            Column(key="first", label=self.t("rpt_col_first_seen"), kind="time")),
            rows=tuple((detector_name(self.lang, r["detector"]), self.name(r["subject_key"]),
                        self._detail(json.loads(r["summary_json"])), r["first_seen"]) for r in relevant),
            # among the detections the report lists already
            total_rows=len(relevant), empty_text=self.t("rpt_lat_dir_detections_none"), xlsx_only=True,
            host_keys=self.keys(subject=(r["subject_key"] for r in relevant)), host_section="connections",
            limit_note=self.t("rpt_limit_detections_read", n=DETECTION_ROWS, total=det_total)
            if det_total > len(dets) else None)
        source_rows: list[tuple[str, int, int | None, str]] = []
        for src, n in top:
            if not prev_known:  # the previous period was not (fully) collected: nothing to compare with
                source_rows.append((self.name(src), n, None, self.t("rpt_kpi_no_previous")))
                continue
            before = prev.get(src, 0)
            source_rows.append((self.name(src), n, before, self._change(n, before)))
        # printed: the sources that are new on these ports or at least doubled; the others are as busy as last period
        # (.106: 16 rows within 4% of it), counted here and listed in the XLSX
        jumped = [not prev_known or prev.get(src, 0) * 2 <= n for src, n in top]
        order = sorted(range(len(top)), key=lambda i: not jumped[i])
        top, source_rows = [top[i] for i in order], [source_rows[i] for i in order]
        steady = len(top) - sum(jumped)
        source_table = TableBlock(title=self.t("rpt_lat_tbl_directory_sources"), columns=(
            Column(key="source", label=self.t("rpt_col_source"), kind="host"),
            Column(key="now", label=self.t("rpt_col_connections"), kind="number"),
            Column(key="before", label=self.t("rpt_col_connections_previous"), kind="number"),
            Column(key="change", label=self.t("rpt_col_change"))),
            rows=tuple(source_rows), total_rows=len(source_rows), empty_text=self.t("rpt_lat_dir_sources_none"),
            host_keys=self.keys(source=(src for src, _ in top)), host_section="connections",
            html_rows=len(top) - steady if steady else None, html_rows_always=True,
            html_note=self.t("rpt_lat_dir_sources_steady", n=steady) if steady else None,
            limit_note=self.t("rpt_lat_dir_sources_top", n=DIRECTORY_SOURCES)
            if len(source_rows) == DIRECTORY_SOURCES else None)
        intro = self.t("rpt_lat_directory_intro", ports=", ".join(port_text(p, q) for p, q in ds.ports))
        detector_tables = () if self.detections_need_mode else (det_table,)
        return Section(id="directory", title=title, intro=intro,
                       blocks=(server_table, *detector_tables, source_table))

    def _change(self, n: int, before: int) -> str:
        """A source's change against the previous period, in per cent below twice: "0.9 times" on twenty rows of
        0.88 to 0.91 read as one rounded trend (6.19.4 reader test, .135)."""
        if before == 0:
            return self.t("rpt_lat_dir_prev_none")
        if n >= 2 * before:
            return self.t("rpt_lat_dir_times", x=f"{n / before:.1f}")
        pct = round(abs(n - before) * 100 / before)
        if pct == 0:
            return self.t("rpt_lat_dir_same" if n == before else "rpt_lat_dir_under_one")
        return self.t("rpt_lat_dir_more" if n > before else "rpt_lat_dir_less", pct=pct)

    def initiators_section(self) -> Section:
        """Who initiates management-port connections in the period (spec §6.5.7): the rankings the lateral
        movement page shows, from the same function, with how much of that traffic carries each field."""
        inp = self.inp
        d = lateral_defaults(inp.ctx, start=inp.start, end=inp.end, now=inp.now)

        def share(n: int) -> str:
            return f"{n:,} ({100 * n / d.flows:.1f}%)" if d.flows else "0 (0.0%)"

        def table(key: str, title_key: str, col_key: str, rows: Sequence[Initiator], none_key: str, *,
                  xlsx_only: bool = False) -> TableBlock:
            more, capped = d.more.get(key, 0), d.capped.get(key)
            notes = [self.t("rpt_limit_top_n", n=len(rows))] if more else []
            if capped:  # the read stopped there: more exist, uncounted (system accounts: not checked past it)
                notes.append(self.t("rpt_lat_init_capped_system" if key == "system_accounts" else "rpt_lat_init_capped",
                                    n=capped))
            return TableBlock(
                title=self.t(title_key), xlsx_only=xlsx_only,
                columns=(Column(key="name", label=self.t(col_key)),
                         Column(key="n", label=self.t("rpt_col_distinct_destinations"), kind="number")),
                rows=tuple((r.name, r.destinations) for r in rows), total_rows=len(rows) + more,
                empty_text=(self.t("rpt_lat_init_none_system_capped", n=capped)
                            if capped and key == "system_accounts" else self.t(none_key)),
                limit_note=" ".join(notes) or None)
        return Section(
            id="initiators", title=self.t("rpt_lat_sec_initiators"),
            intro=self.t("rpt_lat_initiators_intro", total=f"{d.flows:,}", user=share(d.with_user),
                         process=share(d.with_process)),
            blocks=(table("users", "rpt_lat_tbl_init_users", "rpt_col_user", d.users, "rpt_lat_init_none_users"),
                    table("processes", "rpt_lat_tbl_init_processes", "rpt_col_process", d.processes,
                          "rpt_lat_init_none_processes"),
                    table("system_accounts", "rpt_lat_tbl_init_system", "rpt_col_user", d.system_accounts,
                          "rpt_lat_init_none_system", xlsx_only=True)))

    def _detail(self, summary: Mapping[str, Any]) -> str:
        parts = []
        if summary.get("target"):
            parts.append(self.t("rpt_detail_target", target=summary["target"]))
        if summary.get("port") is not None:
            parts.append(self.t("rpt_detail_port", port=summary["port"]))
        if summary.get("process"):
            parts.append(self.t("rpt_detail_process", process=summary["process"]))
        if summary.get("connections") is not None:
            parts.append(self.t("rpt_detail_connections", n=summary["connections"]))
        return "; ".join(parts)

    def quality(self, exposure_row: Any, coverage: tuple[str, ...], *, exposure_unavailable: bool = False
                ) -> tuple[str, ...]:
        inp, lc = self.inp, self.lc
        lines = list(coverage)
        if not self.critical_set:
            lines.append(hint(self.lang, "rpt_hint_unset_critical_assets"))
        stale_admin = [f"{k}={v}" for which, k, v in lc.stale if which == "admin_groups"]
        if stale_admin and len(stale_admin) < len(lc.settings.admin_groups):  # some remain: the detection runs
            lines.append(hint(self.lang, "rpt_hint_unset_admin_groups_partly", labels=", ".join(stale_admin)))
        elif stale_admin:
            lines.append(hint(self.lang, "rpt_hint_unset_admin_groups_stale", labels=", ".join(stale_admin)))
        elif not lc.settings.admin_groups:
            lines.append(hint(self.lang, "rpt_hint_unset_admin_groups"))
        if exposure_row is None and not exposure_unavailable:
            lines.append(hint(self.lang, "rpt_hint_pending_exposure"))
        elif exposure_row is not None:
            computed = datetime.fromisoformat(exposure_row["computed_at"])
            age_hours = (inp.now - computed).total_seconds() / 3600
            # a pulled period's exposure is computed as of the period's end on purpose: not a stale analysis
            if inp.now - computed > STALE_AFTER and not self.exposure_pulled:
                lines.append(self.t("rpt_lat_exposure_stale", hours=f"{age_hours:.0f}"))
            result = json.loads(exposure_row["result_json"])
            if result.get("limits_hit"):
                lines.append(self.t("rpt_lat_limits_hit", what=", ".join(result["limits_hit"])))
        # the baseline still filling is said by the detection notes (detections.detection_content), once
        return tuple(lines)


def _made_after(row: Any, end: datetime, period: timedelta) -> bool:
    """The analysis in `row` was made more than a period after `end`: it describes a later state."""
    made = datetime.fromisoformat(str(row["computed_at"]))
    return (made if made.tzinfo is not None else made.replace(tzinfo=UTC)) - end > period


def _unavailable_section(b: _Builder, reason: str) -> Section:
    """The traffic chapters when the exposure could not be read: one chapter says why and names the ones left out
    (the same sentence under each of them was read seven times)."""
    keys = (*(("rpt_lat_sec_assets",) if b.critical_set else ()), "rpt_lat_sec_reach",
            "rpt_lat_sec_cross_env", "rpt_lat_sec_initiators", "rpt_lat_sec_directory")
    zh = b.lang is Language.ZH_TW
    names = ("、" if zh else ", ").join(f"〈{b.t(k)}〉" if zh else f"“{b.t(k)}”" for k in keys)
    return Section(id="exposure", title=b.t("rpt_lat_sec_exposure"), blocks=(TextBlock(paragraphs=(
        b.t("rpt_lat_exposure_unavailable", reason=reason),
        b.t("rpt_lat_exposure_unavailable_left_out", sections=names))),))


def build_lateral_posture(inp: BuildInput) -> ReportDocument:
    base = inp.install or inp.ctx
    # The exposure traffic store may be a temporary pull; detection records and alert history always belong to the
    # install and are built once from it.
    detection_doc = detection_content(dataclasses.replace(inp, ctx=base), base)
    if keeps_traffic(base, inp.start, inp.now):
        return _build_lateral_posture(inp, base, base, None, (), detection_doc)

    # own_traffic deliberately keeps this report out of the generator's archive-flow path: older exposure periods
    # are queried from the PCE, as in weekly_overview; the detections still come from the install's event store.
    lead = baseline_lead(base.settings.current())
    try:
        with pull_period(base, start=inp.start - lead, end=inp.end, now=inp.now, about=inp.start) as res:
            notes = ondemand_lines(res, inp.start, inp.end, inp.lang, inp.tz)
            if res.unread_from is not None and res.unread_from <= inp.start:
                reason = tr(inp.lang, "rpt_wk_reason_capped", n=f"{ONDEMAND_MAX_ROWS:,}")
                return _build_lateral_posture(inp, base, None, reason, notes, detection_doc)
            if res.earliest is None:
                reason = tr(inp.lang, "rpt_wk_reason_none")
                return _build_lateral_posture(inp, base, None, reason, notes, detection_doc)
            # as of the period's end: the pulled traffic ends there, and a graph read back from now found none of
            # it for an older period (6.20.0, .106: a 10/26–11/01 report showed 0 hosts beside 118 admin flows)
            _prepare_exposure(res.ctx, inp.end)
            settings = base.settings.current()
            days = min(settings.lateral.observation_days, settings.collection.retention.baseline_days)
            window = (inp.end - timedelta(days=days), inp.end)
            with res.ctx.flows().connect() as conn:
                gaps = store_coverage(conn, IngestSource.TRAFFIC, window, floor=window[0]).gaps
            missing = sum((b - a for a, b, _ in gaps), timedelta(0))
            short = (tr(inp.lang, "rpt_lat_caveat_exposure_short", days=days,
                        have=max(0, math.floor((window[1] - window[0] - missing) / timedelta(days=1)))),
                     ) if missing >= timedelta(hours=1) else ()
            return _build_lateral_posture(inp, base, res.ctx, None, notes, detection_doc, short)
    except OnDemandFailed:
        reason = tr(inp.lang, "rpt_wk_reason_failed")
        return _build_lateral_posture(inp, base, None, reason, (), detection_doc)


def _build_lateral_posture(inp: BuildInput, base: Any, exposure_ctx: Any | None, exposure_reason: str | None,
                           pull_notes: tuple[str, ...], detection_doc: ReportDocument,
                           exposure_short: tuple[str, ...] = ()) -> ReportDocument:
    build_inp = dataclasses.replace(inp, ctx=exposure_ctx or base, install=base)
    b = _Builder(build_inp)
    b.exposure_pulled = exposure_ctx is not None and exposure_ctx is not base
    b.exposure_partial = bool(exposure_short)
    period = inp.end - inp.start
    with reads.reading(build_inp.ctx) as conn:
        exposure_row = analysis.read_result(conn, "exposure")
        snaps = analysis.lateral_snapshots(conn, db_day(inp.start - period - timedelta(days=1)),
                                           db_day(inp.end - timedelta(microseconds=1)))
    with reads.reading(base) as conn:
        focus_row = analysis.read_focus(conn)
        counts = analysis.detection_counts(conn, inp.start, inp.end)
        before = sum(n for n, _ in analysis.detection_counts(
            conn, previous_period(inp.start, inp.end, inp.tz)[0], inp.start).values())
        rows, _total = analysis.detections_first_seen_between(conn, inp.start, inp.end, limit=DETECTION_ROWS)
        set_aside = method.set_aside(conn, inp.start, inp.end)
    prev_start, _ = previous_period(inp.start, inp.end, inp.tz)
    # Detections and daily snapshots recorded before the counting rules changed keep the old count (method.py):
    # nothing is compared with them.
    ch = method.change(base)
    snaps = [s for s in snaps if not method.counted_before(
        ch, datetime.fromisoformat(f"{s[0]}T00:00:00+00:00") + timedelta(days=1))]
    if not traffic_covered(base, prev_start, inp.start, now=inp.now) or method.counted_before(ch, prev_start):
        before_count: int | None = None
    else:
        before_count = before
    exposure = json.loads(exposure_row["result_json"]) if exposure_row is not None else None
    focus = json.loads(focus_row["result_json"]) if focus_row is not None else None

    hrefs = workload_hrefs(exposure) | workload_hrefs(focus)
    hrefs.update(str(r["subject_key"]) for r in rows if str(r["subject_key"]).startswith("/orgs/"))
    # only the removed workloads the traffic names: every other host keeps how name() says it (an address keeps its
    # "now <host>" note). The exposure graph reads further back than the period, so a host it names that the
    # period does not is named from the graph's window.
    b.named = traced_host_names(base, hrefs, inp.start, inp.end, inp.lang,
                                 fallback=analysis_window(exposure_row), earlier=b.earlier)
    cov = coverage_text(build_inp.ctx, inp.start, inp.end, inp.lang, now=inp.now, tz=inp.tz)
    quality = [*b.quality(exposure_row, cov.lines, exposure_unavailable=exposure_reason is not None), *pull_notes]
    quality.extend(detection_doc.data_quality)
    quality = list(dict.fromkeys(quality))
    if focus_row is None:
        quality.append(hint(inp.lang, "rpt_hint_pending_focus", what=b.t("rpt_analysis_focus")))
    # The focus list and an install's exposure are the latest analysis: the state now. A period that ended more than
    # a period before they were made is not described by them, so they make none of its findings (6.20.0, .106: a
    # 10/26–11/01 report listed December's 13 cross-environment pairs beside its own 0); a pulled period's exposure
    # is its own and still does.
    focus_old = focus_row is not None and _made_after(focus_row, inp.end, period)
    if focus_row is not None and focus_old:
        focus = {"items": []}
        quality.append(b.t("rpt_lat_focus_not_of_period", at=fmt_time(str(focus_row["computed_at"]), inp.tz)))
    elif exposure_reason is not None and focus is not None:
        focus = {**focus, "items": [item for item in focus.get("items", ())
                                    if item.get("kind") == FocusKind.DETECTION.value]}
    exposure_old = exposure_row is not None and _made_after(exposure_row, inp.end, period)
    finding_exposure = None if exposure_reason is not None or exposure_old else exposure
    found = _findings(_after_period(_with_exposure(focus, finding_exposure, b.lc.baseline_full(), b.name), base, inp.end),
                      b.lc.hosts, inp.lang, b.lc.address_hosts, b.named, inp.tz)
    pending = tuple(b.t(key) for key, row in (("rpt_analysis_exposure", exposure_row),
                                               ("rpt_analysis_focus", focus_row)) if row is None)
    if focus_old and not found:  # none listed because the list is not of this period: not "nothing to act on"
        pending = (*pending, b.t("rpt_analysis_focus"))
    return ReportDocument(
        report_type=inp.params.report_type, lang=inp.lang, title=b.t("rpt_title_lateral_posture"),
        period_start=inp.start, period_end=inp.end, generated_at=inp.now, pce_label=inp.pce_label,
        kpis=(*b.kpis(exposure, snaps, sum(n for n, _ in counts.values()), before_count,
                      sum(h for _, h in counts.values()),
                      method.set_aside_kpi_note(ch, set_aside, sum(n for n, _ in counts.values()), inp.lang, inp.tz),
                      exposure_reason=(tr(inp.lang, "rpt_lat_exposure_unavailable", reason=exposure_reason)
                                       if exposure_reason is not None else None)),
              *(k for k in detection_doc.kpis if k.key not in {"new_detections"})),
        findings=found,
        findings_pending=tuple(x for x in pending if not (exposure_reason is not None and x == b.t("rpt_analysis_exposure"))),
        data_quality=tuple(quality),
        findings_note=b.findings_note(counts),
        # The lightweight caveat is the one statement about detectors that did not run; a second "things to do"
        # sentence here repeated it on the first page.
        findings_off=(),
        # no critical asset chosen: the reader would take "no asset reachable" from a report that cannot say it
        # (6.19.0 reader test, .106) — said before the numbers, after what the coverage asks first
        # a lightweight install never runs the detectors: said before the numbers, since "no detections" read as
        # "checked, nothing found" when it was said only after the things to do (6.19.1 reader test, .135)
        caveats=(*exposure_short, *(() if not b.detections_need_mode else (b.t("rpt_lat_caveat_no_detections"),)), *cov.caveats,
                 *(() if b.critical_set else (b.t("rpt_lat_caveat_no_assets"),)))[:CAVEATS_MAX],
        sections=tuple(s for s in (
            *((b.exposure_section(exposure, snaps), b.assets_section(exposure), b.reach_section(exposure)) if exposure_reason is None else (_unavailable_section(b, exposure_reason),)),
            *detection_doc.sections,
            *((b.cross_env_section(exposure), b.initiators_section(), b.directory_section())
              if exposure_reason is None else ()),
            *visibility_sections(inp)) if s is not None))

