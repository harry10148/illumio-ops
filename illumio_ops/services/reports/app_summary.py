"""The app summary report (spec §6.5 報表, 5.x app_summary): one application, named by the report filter's app
label (and environment, when given), matched exactly. Its traffic is split once: inbound (into the app from
elsewhere), outbound (from the app to elsewhere) and intra-app — 5.x listed intra-app traffic on both sides. Then
its policy impact, its hosts, its uncovered traffic and the rule findings over its flows only."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any

from illumio_ops.domain.filter import (
    EndpointFilter,
    FilterSpec,
    FlowCondition,
)
from illumio_ops.domain.report import (
    CAVEATS_MAX,
    Column,
    Kpi,
    ReportDocument,
    Section,
    ShareBlock,
    TableBlock,
    TextBlock,
)
from illumio_ops.domain.segment import GroupBy
from illumio_ops.domain.values import PolicyDecision, SegmentDimension, SegmentMetric
from illumio_ops.services.analysis.context import load_lateral_context
from illumio_ops.services.flowsource import DECIDED, FlowTotals, flow_totals
from illumio_ops.services.reports import findings, flowsections
from illumio_ops.services.reports.common import (
    DECISION_KEYS,
    decisions_share,
    host_keys,
    mode_word,
    tr,
)
from illumio_ops.services.reports.generate import (
    caveats_in_order,
    coverage_text,
    previous_period,
    traffic_covered,
)
from illumio_ops.services.reports.hints import hint
from illumio_ops.services.reports.registry import BuildInput

TOP = 30
UNCOVERED_TOP = 1000  # the not allowed pairs read, to be put beside the busiest ones and listed in the XLSX
APP = "app"
UNCOVERED = (PolicyDecision.POTENTIALLY_BLOCKED, PolicyDecision.BLOCKED)


def app_endpoint(cond: FlowCondition | None) -> EndpointFilter:
    """The app's end as the filter names it: every label condition on the side that names an app (the app,
    and an environment, role or other label that narrows it). registry.app_filter_ok has refused the rest."""
    for side in (cond.dst, cond.src) if cond is not None else ():
        if side is not None and any(lc.key == APP for lc in side.labels):
            return EndpointFilter(labels=side.labels)
    return EndpointFilter()


def _sides(inp: BuildInput, ep: EndpointFilter, start: datetime | None = None,
           end: datetime | None = None) -> dict[str, FilterSpec]:
    base = (inp.params.filter or FlowCondition()).model_copy(
        update={"src": None, "dst": None, "src_exclude": None, "dst_exclude": None})
    first, last = start or inp.start, end or inp.end

    def spec(**sides: EndpointFilter) -> FilterSpec:
        fields: dict[str, Any] = {**dict(base), **sides}
        return FilterSpec(start=first, end=last, **fields)
    return {"inbound": spec(dst=ep, src_exclude=ep), "outbound": spec(src=ep, dst_exclude=ep),
            "intra": spec(src=ep, dst=ep), "touching_dst": spec(dst=ep), "touching_src": spec(src=ep)}


def _sum(parts: list[FlowTotals]) -> dict[str, tuple[int, int]]:
    """decision -> (flows, connections) over disjoint parts."""
    out: dict[str, tuple[int, int]] = {}
    for t in parts:
        for d in t.by_decision:
            f, c = out.get(d.decision, (0, 0))
            out[d.decision] = (f + d.flows, c + d.connections)
    return out


def build_app_summary(inp: BuildInput) -> ReportDocument:
    lang = inp.lang

    def t(msg: str, /, **params: object) -> str:
        return tr(lang, msg, **params)

    lc = load_lateral_context(inp.ctx, now=inp.now)
    env_key = lc.settings.environment_label_key
    ep = app_endpoint(inp.params.filter)
    conds = {c.key: " / ".join(c.values) for c in ep.labels}
    app_name = conds.get(APP, "")
    title = t("rpt_app_title_env", app=app_name, env=conds[env_key]) if env_key in conds else \
        t("rpt_app_title", app=app_name)
    sides = _sides(inp, ep)
    parts = {k: flow_totals(inp.ctx, sides[k]) for k in ("inbound", "outbound", "intra")}
    decisions = _sum(list(parts.values()))
    flows = sum(f for f, _ in decisions.values())
    # The three parts are disjoint, so their decided and undecided flows add up to the app's.
    decided_flows = sum(p.decided_flows for p in parts.values())
    decided_connections = sum(p.decided_connections for p in parts.values())
    saw = flowsections.seen(*parts.values())
    # The app's flows in either direction, each once: what the three parts hold together (the rules read the same).
    touching = [sides["touching_dst"], sides["touching_src"]]
    no_flows = t("rpt_no_flows_filtered")
    no_decided = t("rpt_no_decided_flows")

    prev_start, _ = previous_period(inp.start, inp.end, inp.tz)
    before: dict[str, float | int | None] | None = None
    if traffic_covered(inp.ctx, prev_start, inp.start, now=inp.now, flows=True):
        prev = _sides(inp, ep, prev_start, inp.start)
        prev_parts = {k: flow_totals(inp.ctx, prev[k]) for k in ("inbound", "outbound", "intra")}
        before = _kpi_values(prev_parts, _sum(list(prev_parts.values())))
    now_v = _kpi_values(parts, decisions)

    # ── hosts ───────────────────────────────────────────────────────────────
    hosts = sorted((h for h in lc.hosts.values() if h.managed and ep.labels
                    and all(h.labels.get(c.key) in c.values for c in ep.labels)),
                   key=lambda h: h.hostname or h.key)
    modes = Counter(h.enforcement_mode for h in hosts)
    host_table = TableBlock(
        title=t("rpt_app_tbl_hosts"),
        columns=(Column(key="host", label=t("rpt_col_host"), kind="host"), Column(key="env", label=env_key),
                 Column(key="mode", label=t("rpt_col_enforcement_mode"))),
        rows=tuple((h.hostname or h.key, h.labels.get(env_key) or t("rpt_no_label"),
                    mode_word(lang, h.enforcement_mode) if h.enforcement_mode else "—") for h in hosts),
        total_rows=len(hosts), empty_text=t("rpt_app_no_hosts"), host_keys=host_keys(host=(h.key for h in hosts)))

    kpis = (
        # None with traffic: the share, when none of the app's flows carries a decision
        *(Kpi(key=k, label=t(label), value=now_v[k] if flows else None,
              previous=before[k] if before is not None else None,
              note=no_flows if not flows else no_decided if now_v[k] is None else None,
              unit="percent" if k == "allowed_pct" else "count",
              better="higher" if k == "allowed_pct" else "lower" if k == "pb_connections" else "neutral")
          for k, label in (("inbound_connections", "rpt_app_kpi_inbound"), ("outbound_connections", "rpt_app_kpi_outbound"),
                           ("intra_connections", "rpt_app_kpi_intra"), ("allowed_pct", "rpt_sec_kpi_allowed_pct"),
                           ("pb_connections", "rpt_wk_kpi_pb_connections"))),
        Kpi(key="hosts", label=t("rpt_app_kpi_hosts"), value=len(hosts), previous=None),
        # a share of no hosts is not a number: left out, and the data notes say the app has no managed host (6.6.0).
        # No previous period: the daily snapshot the security risk report compares with holds no labels, so the
        # app's hosts of that day cannot be told (this report always has a filter).
        *((Kpi(key="enforced_hosts_pct", label=t("rpt_sec_kpi_enforced_hosts"), unit="percent", better="higher",
               value=round(100 * modes["full"] / len(hosts), 1), previous=None,
               note=t("rpt_sec_selective_beside", n=modes["selective"]) if modes["selective"] else None),)
          if hosts else ()),
    )

    def peer_ranking(title_key: str, side: str, dim: SegmentDimension, *, uncovered: bool = False,
                     limit: int = TOP) -> TableBlock:
        return flowsections.ranking(
            inp, title=t(title_key), spec=sides[side], decisions=UNCOVERED if uncovered else (),
            metric=SegmentMetric.CONNECTIONS, limit=limit,
            group_by=(GroupBy(dimension=dim, label_key=APP), GroupBy(dimension=dim, label_key=env_key),
                      GroupBy(dimension=SegmentDimension.SERVICE)),
            columns=(Column(key="peer", label=t("rpt_col_peer_app")), Column(key="env", label=env_key),
                     Column(key="service", label=t("rpt_col_service")),
                     Column(key="n", label=t("rpt_col_connections"), kind="number")))

    def dependencies(title_key: str, uncovered_key: str, side: str, dim: SegmentDimension) -> tuple[TableBlock, TableBlock]:
        """(who is on that side and how much of it nothing allows, the not allowed ones of the XLSX): two tables of
        the same connections until 6.21.0."""
        every = peer_ranking(title_key, side, dim)
        open_ = peer_ranking(uncovered_key, side, dim, uncovered=True, limit=UNCOVERED_TOP)
        not_allowed = {r[:3]: r[3] for r in open_.rows}
        # past the pairs read, one that is not in them is not known to be allowed
        missing = None if open_.limit_note else 0
        return every.model_copy(update={
            "columns": (*every.columns, Column(key="open", label=t("rpt_app_col_not_allowed"), kind="number")),
            "rows": tuple((*r, not_allowed.get(r[:3], missing)) for r in every.rows)}), open_.model_copy(
                update={"xlsx_only": True})

    def peer_link(side: str, dim: SegmentDimension, *, limit: int = TOP) -> str | None:
        """peer_ranking's segment, opened in the workbench."""
        return flowsections.link(
            inp, spec=sides[side], metric=SegmentMetric.CONNECTIONS,
            limit=limit, group_by=(GroupBy(dimension=dim, label_key=APP), GroupBy(dimension=SegmentDimension.SERVICE)))
    intra = flowsections.ranking(
        inp, title=t("rpt_app_tbl_intra"), spec=sides["intra"], metric=SegmentMetric.CONNECTIONS, limit=TOP,
        group_by=(GroupBy(dimension=SegmentDimension.SERVICE),),
        columns=(Column(key="service", label=t("rpt_col_service")),
                 Column(key="n", label=t("rpt_col_connections"), kind="number")))

    def pct(n: int, d: int) -> str:
        return f"{100 * n / d:.1f}%" if d else "—"
    # The three decisions and their shares of the app's decided flows; the flows without a decision are no row:
    # the sentence under the table says how many there are and which chapter lists them.
    order = DECIDED if decided_flows else ()
    impact = TableBlock(
        title=t("rpt_app_tbl_impact"),
        columns=(Column(key="decision", label=t("rpt_col_decision")),
                 Column(key="flows", label=t("rpt_col_flows"), kind="number"),
                 Column(key="connections", label=t("rpt_col_connections"), kind="number"),
                 Column(key="share", label=t("rpt_col_share_flows"))),
        rows=tuple((t(DECISION_KEYS[d]), decisions.get(d, (0, 0))[0], decisions.get(d, (0, 0))[1],
                    pct(decisions.get(d, (0, 0))[0], decided_flows)) for d in order),
        total_rows=len(order), empty_text=no_decided if flows else no_flows, xlsx_only=bool(order))
    impact_blocks: tuple[TableBlock | TextBlock | ShareBlock, ...] = (decisions_share(
        lang, t("rpt_app_chart_impact"), ((d, decisions.get(d, (0, 0))[1]) for d in order),
        saw.undecided.connections if flows else 0, no_flows), impact)
    if decided_connections:  # a share of the decided connections; without one there is no share to say
        impact_blocks += (TextBlock(paragraphs=(t(
            "rpt_app_impact_text", allowed=pct(decisions.get("allowed", (0, 0))[1], decided_connections),
            pb=f"{decisions.get('potentially_blocked', (0, 0))[1]:,}"),)),)
    impact_blocks += flowsections.decided_note(lang, saw.undecided)

    outcomes = findings.run_rules(inp.ctx, touching,
                                  inp.ctx.settings.current().reports.rule_thresholds, lang,
                                  now=inp.now, scoped=True) if flows else []
    # An application is an app in an environment: one named by its app alone adds up every environment it runs in.
    envs = sorted({h.labels.get(env_key) or t("rpt_no_label") for h in hosts})
    merged = (t("rpt_app_caveat_envs", key=env_key, envs=t("rpt_list_sep").join(envs)),) \
        if env_key not in conds and len(envs) > 1 else ()
    filter_line = flowsections.filter_text(inp.params.filter, lang)
    cov = coverage_text(inp.ctx, inp.start, inp.end, lang, now=inp.now, tz=inp.tz, flows=True)
    quality = (*cov.lines,
               *((t("rpt_quality_filter", filter=filter_line),) if filter_line else ()),
               t("rpt_app_quality_split"), t("rpt_trf_quality_counts"))
    return ReportDocument(
        report_type=inp.params.report_type, lang=lang, title=title, period_start=inp.start, period_end=inp.end,
        generated_at=inp.now, pce_label=inp.pce_label, kpis=kpis,
        findings=findings.as_findings(outcomes, lang),
        caveats=(*merged, *caveats_in_order(gaps=cov.caveats, undecided=flowsections.undecided_caveat(lang, saw))
                 )[:CAVEATS_MAX],
        data_quality=(*quality, *(() if hosts else (hint(lang, "rpt_hint_pending_app_hosts", labels=", ".join(f"{k}={v}" for k, v in conds.items())),)),
                      *flowsections.no_links_note(inp)),
        sections=(
            Section(id="impact", title=t("rpt_app_sec_impact"), blocks=impact_blocks),
            Section(id="inbound", title=t("rpt_app_sec_inbound"), intro=t("rpt_app_inbound_intro"),
                    blocks=dependencies("rpt_app_tbl_inbound", "rpt_app_tbl_uncovered_in", "inbound",
                                        SegmentDimension.SRC_LABEL),
                    workbench_link=peer_link("inbound", SegmentDimension.SRC_LABEL)),
            Section(id="outbound", title=t("rpt_app_sec_outbound"), intro=t("rpt_app_outbound_intro"),
                    blocks=dependencies("rpt_app_tbl_outbound", "rpt_app_tbl_uncovered_out", "outbound",
                                        SegmentDimension.DST_LABEL),
                    workbench_link=peer_link("outbound", SegmentDimension.DST_LABEL)),
            Section(id="intra", title=t("rpt_app_sec_inside"), intro=t("rpt_app_hosts_intro"), blocks=(intra, host_table),
                    workbench_link=flowsections.link(inp, spec=sides["intra"], metric=SegmentMetric.CONNECTIONS,
                                                     limit=TOP, group_by=(GroupBy(dimension=SegmentDimension.SERVICE),))),
            *flowsections.monitor_only_section(inp, touching, saw, hosts=lc.hosts, brief=True),
            *findings.unevaluated_section(outcomes, lang,
                                          title=t("rpt_rules_sec_unevaluated"), intro=t("rpt_app_findings_intro"),
                                          table_title=t("rpt_rules_tbl_unevaluated"), evaluated=bool(flows))))


def _kpi_values(parts: dict[str, FlowTotals],
                decisions: dict[str, tuple[int, int]]) -> dict[str, float | int | None]:
    """The connection counts are what was seen; the share is of the connections with a decision, None when the app
    has none (a share of nothing is not 0%)."""
    decided = sum(p.decided_connections for p in parts.values())
    return {"inbound_connections": parts["inbound"].connections, "outbound_connections": parts["outbound"].connections,
            "intra_connections": parts["intra"].connections,
            "allowed_pct": round(100 * decisions.get("allowed", (0, 0))[1] / decided, 1) if decided else None,
            "pb_connections": decisions.get("potentially_blocked", (0, 0))[1]}
