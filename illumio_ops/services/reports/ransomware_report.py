"""The ransomware protection report (spec §6.5.6): the PCE's own judgement — services, severities, protection states,
exposure — with the three action lists the traffic overlay gives (fix first, block now, suspicious), each host's
score taken apart, the allow rules behind the deductions, and the trend from the daily snapshots. A host whose PCE
score contradicts its own services is flagged and left out of the ranking."""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from typing import Any

from loguru import logger

from illumio_ops.domain.ransomware import UNENFORCED_MODES
from illumio_ops.domain.report import (
    BarBlock,
    ChartTone,
    Column,
    Finding,
    Kpi,
    ReportDocument,
    Section,
    Share,
    ShareBlock,
    TableBlock,
    TextBlock,
)
from illumio_ops.domain.values import IngestSource, Severity
from illumio_ops.services.analysis.ransomware import host_ransomware
from illumio_ops.services.collect.mode import collects
from illumio_ops.services.reports import reads
from illumio_ops.services.reports.common import (
    MODE_KEYS,
    host_key,
    host_keys,
    mode_word,
    port_text,
    rule_label,
    severity_name,
    tr,
)
from illumio_ops.services.reports.generate import previous_period
from illumio_ops.services.reports.history import previous_values
from illumio_ops.services.reports.registry import BuildInput
from illumio_ops.services.reports.render_html import fmt_time
from illumio_ops.store.flowdb import analysis, ransomware
from illumio_ops.store.flowdb.db import db_day

LIST_ROWS = 100
ALLOW_HOSTS = 20  # hosts of the fix-first list whose allow rules are looked up (one Rule Search per service)
_LISTS = (("priority", "priority", "rpt_rw_sec_priority", "rpt_rw_priority_intro", "rpt_rw_none_priority"),
          ("safe", "safe_to_block", "rpt_rw_sec_safe", "rpt_rw_safe_intro", "rpt_rw_none_safe"),
          ("suspicious", "suspicious", "rpt_rw_sec_suspicious", "rpt_rw_suspicious_intro", "rpt_rw_none_suspicious"))
_STATUS_KEYS = {"error": "rpt_rw_allow_error", "partial": "rpt_rw_allow_partial"}
# "How to read this report": (term, what it means, what to do with it)
_TERMS = (("rpt_rw_col_pce_percent", "rpt_rw_term_pce_means", "rpt_rw_term_pce_use"),
          ("rpt_rw_col_computed", "rpt_rw_term_computed_means", "rpt_rw_term_computed_use"),
          ("rpt_rw_col_exposure", "rpt_rw_term_exposure_means", "rpt_rw_term_exposure_use"),
          ("rpt_rw_col_contradiction", "rpt_rw_term_contradiction_means", "rpt_rw_term_contradiction_use"))
# The groups the traffic sorts the open services into, as the page's one table names them: (list, its name).
_GROUPS = tuple((key, title) for _, key, title, _, _ in _LISTS)
_GROUP_PART: dict[str, ChartTone] = {"priority": "crit", "safe_to_block": "warn-soft", "suspicious": "warn",
                                     "idle": "neutral"}
_SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}
NAMES_SHOWN = 5  # service names in a host's explanation; the rest are counted
_EXPOSURE_KEYS = {"fully_protected": "rpt_rw_exposure_fully_protected"}


def _open(s: Mapping[str, Any]) -> bool:
    """Unprotected as the vendor counts it for the host's mode (the analysis's effective coverage)."""
    cov = s.get("coverage")
    return cov == 0.0 if isinstance(cov, (int, float)) else s.get("protection_state") == "unprotected"


def _idle(s: Mapping[str, Any]) -> bool:
    """Not sorted, yet known: nothing runs on the port (the PCE's "inactive") and nobody connected over the whole
    period watched. Not "cannot tell" (.106 2026-12-09: 1,016 of 1,122 unprotected services were these)."""
    return (s.get("traffic") == "unknown" and s.get("recent_sources") == 0
            and str(s.get("port_status") or "").lower() == "inactive")


def _state_key(state: object) -> str:
    s = str(state or "")
    return ("rpt_rw_state_protected" if s.startswith("protected") else "rpt_rw_state_unprotected"
            if s == "unprotected" else "rpt_rw_state_unknown")


def _org_percent(summary: Mapping[str, Any]) -> float | None:
    rw = summary.get("ransomware")
    pct = rw.get("ransomware_protection_coverage_percent") if isinstance(rw, Mapping) else None
    return float(pct) if isinstance(pct, (int, float)) and not isinstance(pct, bool) else None


def ransomware_content(inp: BuildInput) -> ReportDocument:
    lang = inp.lang

    def t(msg: str, /, **params: object) -> str:
        return tr(lang, msg, **params)

    first_day, last_day = db_day(inp.start), db_day(inp.end - timedelta(microseconds=1))
    keeps_traffic = collects((inp.install or inp.ctx).settings.current(), IngestSource.TRAFFIC)
    base = inp.install or inp.ctx
    with reads.reading(base) as conn:
        row = analysis.read_result(conn, "ransomware")
        by_day = ransomware.protected_by_day(conn, first_day, last_day)
        orgs = ransomware.org_summaries(conn, last_day)
        computed_at, run_error = reads.analysis_state(conn, "ransomware")
    result: dict[str, Any] | None = json.loads(row["result_json"]) if row is not None else None
    status = None if result is None else "unsupported" if result.get("unsupported") else "ok"
    hosts: list[dict[str, Any]] = list((result or {}).get("hosts") or ())
    lists = {key: list((result or {}).get(key) or ()) for _, key, *_ in _LISTS}
    # The organisation summary of the period (its latest day), and of the period before: never an older reading.
    prev_first = db_day(previous_period(inp.start, inp.end, inp.tz)[0])
    readings = [(d, p) for d, s in orgs if (p := _org_percent(s)) is not None]
    org_reading = next(((d, p) for d, p in readings if d >= first_day), None)
    org_now = org_reading[1] if org_reading else None
    org_now_day = org_reading[0] if org_reading else None
    org_before_reading = next(((d, p) for d, p in readings if prev_first <= d < first_day), None)
    org_before = org_before_reading[1] if org_before_reading else None
    before = previous_values(inp)
    values: dict[str, float | int | None] = {
        "rw_rated_hosts": len(hosts), "rw_priority": len(lists["priority"]),
        "rw_safe_to_block": len(lists["safe_to_block"]), "rw_suspicious": len(lists["suspicious"]),
        "rw_contradictions": sum(1 for h in hosts if h.get("contradiction"))}
    ok = status == "ok"
    # Unprotected services nothing sorts: no traffic is kept for them (lightweight mode), so the three lists — which
    # sort by who used the port — stay empty. They are then shown as one list and counted as one number (6.6.0).
    unsorted_rows = [(h, s) for h in hosts for s in h.get("services") or ()
                     if _open(s) and s.get("traffic") == "unknown" and not _idle(s)]
    idle_rows = [(h, s) for h in hosts for s in h.get("services") or () if _open(s) and _idle(s)]
    sorted_any = any(_open(s) and s.get("traffic") != "unknown" for h in hosts for s in h.get("services") or ())
    one_list = ok and bool(unsorted_rows) and not idle_rows and not sorted_any and not any(lists.values())
    values["rw_unprotected"] = len(unsorted_rows)
    shown = (("rw_rated_hosts", "rw_unprotected", "rw_contradictions") if one_list else
             ("rw_rated_hosts", "rw_priority", "rw_safe_to_block", "rw_suspicious", "rw_contradictions"))
    labels = {"rw_rated_hosts": "rpt_rw_kpi_rated_hosts", "rw_priority": "rpt_rw_kpi_priority",
              "rw_safe_to_block": "rpt_rw_kpi_safe", "rw_suspicious": "rpt_rw_kpi_suspicious",
              "rw_contradictions": "rpt_rw_kpi_contradictions", "rw_unprotected": "rpt_rw_kpi_unprotected"}
    # Only state numbers from a completed PCE analysis are KPIs. The PCE's organisation figure is prose below.
    kpis = tuple(Kpi(key=k, label=t(labels[k]), value=values[k], previous=(before or {}).get(k), unit="count",
                     better="higher" if k == "rw_rated_hosts" else "lower")
                 for k in shown if values[k] is not None and ok)
    # The PCE's own organisation figure, said once in the part's opening; nothing when the PCE gave neither
    pce_sentence_key = ("rpt_rw_org_both" if org_now is not None and org_before is not None else
                        "rpt_rw_org_now" if org_now is not None else
                        "rpt_rw_org_before" if org_before is not None else None)
    pce_sentence = "" if pce_sentence_key is None else t(
        pce_sentence_key, now=f"{org_now:.1f}%" if org_now is not None else "", now_day=org_now_day or "",
        before=f"{org_before:.1f}%" if org_before is not None else "",
        before_day=org_before_reading[0] if org_before_reading else "")
    part_intro_key = "rpt_rw_part_intro_at" if computed_at else "rpt_rw_part_intro"
    part_intro = t(part_intro_key, at=fmt_time(computed_at, inp.tz) if computed_at else "")

    def name(r: Mapping[str, Any]) -> str:
        return str(r.get("hostname") or str(r.get("host") or r.get("href") or "").rsplit("/", 1)[-1])

    def host_of(r: Mapping[str, Any]) -> str | None:
        """The workload name(r) names: a list row carries it as `host`, a host of the analysis as `href`."""
        return host_key({}, r.get("host") or r.get("href"))

    def list_table(key: str, title: str, empty: str) -> TableBlock:
        items = lists[key]
        return TableBlock(
            title=title,
            columns=(Column(key="host", label=t("rpt_col_host"), kind="host"),
                     Column(key="service", label=t("rpt_col_name")),
                     Column(key="port", label=t("rpt_col_service")), Column(key="severity", label=t("rpt_col_severity")),
                     Column(key="sources", label=t("rpt_col_recent_sources"), kind="number")),
            host_keys=host_keys(host=(host_of(r) for r in items[:LIST_ROWS])), host_section="ransomware",
            rows=tuple((name(r), r.get("name"), port_text(r.get("port"), int(r["proto"]) if r.get("proto") is not None else None),
                        severity_name(lang, str(r.get("severity") or "").lower()), r.get("recent_sources"))
                       for r in items[:LIST_ROWS]),
            total_rows=len(items), empty_text=t(empty), xlsx_only=True,
            limit_note=t("rpt_limit_top_n", n=LIST_ROWS) if len(items) > LIST_ROWS else None)
    list_tables = tuple(list_table(key, t(title), empty) for _, key, title, _, empty in _LISTS)

    # One row per service, the most severe first and then the one on the most hosts: a row per host and service was
    # 1,808 rows in host order on the NFR PCE. Which hosts is in the hosts chapter (6.6.1).
    def by_service_table(rows: Sequence[tuple[Mapping[str, Any], Mapping[str, Any]]], title: str) -> TableBlock:
        on_hosts: dict[tuple[str, int | None, int, str], int] = {}
        for _, s in rows:
            which = (str(s.get("name")), s.get("port"), int(s.get("proto") or 0), str(s.get("severity") or "").lower())
            on_hosts[which] = on_hosts.get(which, 0) + 1
        by_service = sorted(on_hosts.items(), key=lambda kv: (_SEVERITY_RANK.get(kv[0][3], len(_SEVERITY_RANK)),
                                                              -kv[1], kv[0][0], str(kv[0][1]), kv[0][2]))
        return TableBlock(
            title=title,
            columns=(Column(key="service", label=t("rpt_col_name")), Column(key="port", label=t("rpt_col_service")),
                     Column(key="severity", label=t("rpt_col_severity")),
                     Column(key="hosts", label=t("rpt_rw_col_on_hosts"), kind="number")),
            rows=tuple((svc_name, port_text(port, proto), severity_name(lang, sev), n)
                       for (svc_name, port, proto, sev), n in by_service[:LIST_ROWS]),
            total_rows=len(by_service), empty_text="",
            limit_note=t("rpt_limit_top_n", n=LIST_ROWS) if len(by_service) > LIST_ROWS else None)
    # What to do with each open service, on the page once: one row per service and what it calls for, with the hosts
    # it is open on (6.22.0: three lists by host and a fourth by service took five pages). The lists by host are in
    # the XLSX.
    def by_action_table() -> TableBlock:
        rows: list[tuple[Any, ...]] = []
        for key, group in _GROUPS:
            found: dict[tuple[str, int | None, int, str], list[Mapping[str, Any]]] = {}
            for r in lists[key]:
                which = (str(r.get("name")), r.get("port"), int(r.get("proto") or 0), str(r.get("severity") or "").lower())
                found.setdefault(which, []).append(r)
            for (svc, port, proto, sev), on in sorted(found.items(), key=lambda kv: (
                    _SEVERITY_RANK.get(kv[0][3], len(_SEVERITY_RANK)), -len(kv[1]), kv[0][0], str(kv[0][1]), kv[0][2])):
                named = list(dict.fromkeys(name(r) for r in on))
                hosts_said = ", ".join(named[:NAMES_SHOWN])
                if len(named) > NAMES_SHOWN:
                    hosts_said = t("rpt_rw_hosts_more", names=hosts_said, n=len(named) - NAMES_SHOWN)
                rows.append((t(group), svc, port_text(port, proto), severity_name(lang, sev), len(named), hosts_said))
        return TableBlock(
            title=t("rpt_rw_tbl_actions"),
            columns=(Column(key="action", label=t("rpt_rw_col_action")), Column(key="service", label=t("rpt_col_name")),
                     Column(key="port", label=t("rpt_col_service")), Column(key="severity", label=t("rpt_col_severity")),
                     Column(key="n", label=t("rpt_rw_col_on_hosts"), kind="number"),
                     Column(key="hosts", label=t("rpt_rw_col_which_hosts"))),
            rows=tuple(rows), total_rows=len(rows), empty_text=t("rpt_rw_none_actions"))
    group_counts = {**{key: len(lists[key]) for key, _ in _GROUPS}, "idle": len(idle_rows)}
    actions_share = ShareBlock(title=t("rpt_rw_chart_actions"), empty_text=t("rpt_rw_none_actions"), parts=tuple(
        Share(label=t(label), value=group_counts[key], tone=_GROUP_PART[key])
        for key, label in (*_GROUPS, ("idle", "rpt_rw_sec_idle"))))
    unprotected_section = Section(id="unprotected", title=t("rpt_rw_sec_unprotected"),
                                  intro=t("rpt_rw_unprotected_intro"),
                                  blocks=(by_service_table(unsorted_rows, t("rpt_rw_sec_unprotected")),))
    # ── hosts, ranked by the computed share; contradictions last and flagged ─────
    def pct(v: Any) -> str:
        return f"{float(v):.1f}%" if isinstance(v, (int, float)) else "—"

    def explain(h: Mapping[str, Any]) -> str:
        """What the host's numbers mean, in words."""
        open_ = [s for s in h.get("services") or () if _open(s)]
        mode = str(h.get("enforcement_mode") or "")
        if mode in UNENFORCED_MODES:  # the vendor counts only Selective or Full hosts (user 2026-10-29)
            return t("rpt_rw_explain_unenforced", pce=pct(h.get("pce_percent")), mode=mode_word(lang, mode))
        if mode not in MODE_KEYS:  # review #6: no mode to judge by
            return t("rpt_rw_explain_mode_unknown", pce=pct(h.get("pce_percent")))
        if h.get("contradiction"):  # review #7: only Selective's gap is the Deny Rule coverage
            key = "rpt_rw_explain_contradiction" if mode == "selective" else "rpt_rw_explain_mismatch"
            return t(key, pce=pct(h.get("pce_percent")), computed=pct(h.get("computed_percent")),
                     mode=mode_word(lang, mode))
        if not open_:
            return t("rpt_rw_explain_protected")
        idle_n = sum(1 for s in open_ if _idle(s))
        # the services in use (or in no list) are named first: the idle ones are counted, and listed by service
        named = [s for s in open_ if not _idle(s)] if idle_n < len(open_) else open_
        names = list(dict.fromkeys(str(s.get("name")) for s in named))  # a service on TCP and UDP is named once
        shown = ", ".join(names[:NAMES_SHOWN])
        if len(names) > NAMES_SHOWN:
            shown = t("rpt_rw_names_more", names=shown, n=len(names) - NAMES_SHOWN)
        if idle_n == len(open_):  # nothing runs on them and nobody connected
            return t("rpt_rw_explain_open_idle", n=len(open_), names=shown)
        if idle_n:  # "see this host in Fix first" would send the reader to a few of them only
            return t("rpt_rw_explain_open_some_idle", n=len(open_), idle=idle_n, names=shown)
        if all(s.get("traffic") == "unknown" for s in open_):  # in no list: say why, as the data says it
            # recent_sources None: no traffic to sort by (none kept in lightweight mode; else the collection does not
            # cover the 30 days); 0: nobody connected, but the PCE did not say whether anything listens on the port
            if all(s.get("recent_sources") is not None for s in open_):
                key = "rpt_rw_explain_open_port_unknown"
            elif all(s.get("recent_sources") is None for s in open_):
                key = "rpt_rw_explain_open_partial" if keeps_traffic else "rpt_rw_explain_open_unsorted"
            else:
                key = "rpt_rw_explain_open_unsorted_mixed"
            return t(key, n=len(open_), names=shown)
        return t("rpt_rw_explain_open", n=len(open_), names=shown)

    def exposure(v: Any) -> str:
        if not v:
            return "—"
        key = _EXPOSURE_KEYS.get(str(v).lower())
        return t(key) if key else severity_name(lang, str(v).lower())
    ranked = sorted(hosts, key=lambda h: (bool(h.get("contradiction")), h.get("computed_percent") is None,
                                          h.get("computed_percent") or 0.0, name(h)))
    host_table = TableBlock(
        title=t("rpt_rw_tbl_hosts"),
        columns=(Column(key="host", label=t("rpt_col_host"), kind="host"),
                 Column(key="pce", label=t("rpt_rw_col_pce_percent")),
                 Column(key="computed", label=t("rpt_rw_col_computed")),
                 Column(key="exposure", label=t("rpt_rw_col_exposure")),
                 Column(key="unprotected", label=t("rpt_rw_col_unprotected"), kind="number"),
                 Column(key="contradiction", label=t("rpt_rw_col_contradiction")),
                 Column(key="explain", label=t("rpt_rdy_col_explain"))),
        rows=tuple((name(h), pct(h.get("pce_percent")), pct(h.get("computed_percent")),
                    exposure(h.get("pce_exposure")),
                    sum(1 for s in h.get("services") or () if _open(s)),
                    t("rpt_rw_contradiction_yes") if h.get("contradiction") else "", explain(h)) for h in ranked),
        total_rows=len(ranked), empty_text=t("rpt_rw_none_hosts"),
        host_keys=host_keys(host=(host_of(h) for h in ranked)), host_section="ransomware")
    every = [(h, s) for h in ranked for s in h.get("services") or ()]
    # A service that takes nothing off the host's score (contribution 0) is one of hundreds of identical rows: only
    # the ones that do are listed, and the rest are counted (6.6.0).
    def lowers(s: Mapping[str, Any]) -> bool:
        return isinstance(s.get("contribution"), (int, float)) and s["contribution"] > 0
    lowering = sum(1 for _, s in every if lowers(s))
    services = sorted(every, key=lambda hs: not lowers(hs[1]))  # stable: the ones that lower a score first
    service_table = TableBlock(
        title=t("rpt_rw_tbl_services"),
        columns=(Column(key="host", label=t("rpt_col_host"), kind="host"),
                 Column(key="service", label=t("rpt_col_name")),
                 Column(key="port", label=t("rpt_col_service")), Column(key="severity", label=t("rpt_col_severity")),
                 Column(key="weight", label=t("rpt_rw_col_weight"), kind="number"),
                 Column(key="state", label=t("rpt_rw_col_state")),
                 Column(key="coverage", label=t("rpt_rw_col_coverage")),
                 Column(key="contribution", label=t("rpt_rw_col_contribution"))),
        rows=tuple((name(h), s.get("name"), port_text(s.get("port"), int(s["proto"]) if s.get("proto") is not None else None),
                    severity_name(lang, str(s.get("severity") or "").lower()), s.get("weight"),
                    t(_state_key(s.get("protection_state"))),
                    pct(100 * s["coverage"]) if isinstance(s.get("coverage"), (int, float)) else "—",
                    f"{s['contribution']:.1f}" if isinstance(s.get("contribution"), (int, float)) else "—")
                   for h, s in services),
        total_rows=len(services), empty_text=t("rpt_rw_none_hosts"),
        host_keys=host_keys(host=(host_of(h) for h, _ in services)), host_section="ransomware", xlsx_only=True,
        # the HTML prints the rows that lower a score; every row is in the XLSX
        html_rows=lowering if lowering < len(services) else None,
        html_note=(t("rpt_rw_services_rest", n=f"{len(services) - lowering:,}") if lowering
                   else t("rpt_rw_none_contributing", n=f"{len(services):,}")) if lowering < len(services) else None,
        html_rows_always=True)  # also without an XLSX: the rows left out are identical (contribution 0)

    # ── allow rules behind the deductions, for the top hosts of the fix-first list ─────
    top_hosts: list[str] = list(dict.fromkeys(str(r.get("host")) for r in lists["priority"] if r.get("host")))
    allow_rows: list[tuple[str, str, str]] = []
    allow_keys: list[str | None] = []  # the host of each allow row
    names = {str(r.get("host")): name(r) for r in lists["priority"]}
    for href in top_hosts[:ALLOW_HOSTS]:
        try:
            found = host_ransomware(inp.ctx, href, now=inp.now, explain_allows=True)
        except Exception as exc:  # noqa: BLE001 - one host's lookup failing is said, the report goes on
            logger.warning("allow rules of {} could not be read: {}", href, exc)
            allow_rows.append((names[href], "—", t("rpt_rw_allow_error")))
            allow_keys.append(host_key({}, href))
            continue
        for key, rules in found.allow_rules.items():
            port, _, proto = key.partition("/")
            state = found.allow_status.get(key, "ok")
            text = (t(_STATUS_KEYS[state]) if state in _STATUS_KEYS and not rules
                    else "; ".join(rule_label(lang, r.ruleset_name, r.description, r.href) for r in rules)
                    or t("rpt_rw_allow_none"))
            if state == "error":
                text = t("rpt_rw_allow_error")
            allow_rows.append((names[href], port_text(int(port), int(proto) if proto is not None else None), text))
            allow_keys.append(host_key({}, href))
    allow_table = TableBlock(
        title=t("rpt_rw_tbl_allow"),
        columns=(Column(key="host", label=t("rpt_col_host"), kind="host"),
                 Column(key="port", label=t("rpt_col_service")), Column(key="rules", label=t("rpt_rw_col_rules"))),
        rows=tuple(allow_rows), total_rows=len(allow_rows), host_keys=host_keys(host=allow_keys),
        host_section="ransomware",
        # empty with a fix-first list: no service of its top hosts has a decision that lets sources in, so there is
        # no allow rule to look up (6.20.0, .106 and .135: every service "blocked_no_rule", read as "no service")
        empty_text=t("rpt_rw_none_allow") if not top_hosts else t("rpt_rw_none_allow_no_allowing"),
        limit_note=t("rpt_rw_allow_top", n=ALLOW_HOSTS) if len(top_hosts) > ALLOW_HOSTS else None)

    # ── trend ───────────────────────────────────────────────────────────────
    # The snapshots are per UTC day: every UTC day the period touches, both ends included.
    first, last = date.fromisoformat(first_day), date.fromisoformat(last_day)
    days = [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]
    points = tuple((d, round(100 * by_day[d][1] / by_day[d][0], 1) if d in by_day and by_day[d][0] else None)
                   for d in days)
    # a chart of zeros is folded as empty (finish.holds_nothing): its line then says the days were 0%, not that
    # there was no snapshot (6.20.0, .106 and .135: 7 snapshots at 0% read as "no daily snapshot"). No count of days:
    # the snapshots are per UTC day, so a 7-day period reads as 8 of them.
    trend = BarBlock(title=t("rpt_rw_bar_trend"), points=points,
                     empty_text=t("rpt_rw_trend_all_zero") if any(v is not None for _, v in points)
                     else t("rpt_rw_none_trend"))

    quality = [t("rpt_rw_quality_source_one" if one_list else "rpt_rw_quality_source"), t("rpt_rw_quality_approx", section=t("rpt_rw_part_title", title=t("rpt_rw_sec_hosts")))]
    if not ok:  # nothing was computed: the title, the reason, and nothing dressed up as a result
        # the notes on how the lists and scores are made describe what is not here, and why it is not is the security
        # risk report's own note (it names the number and the chapters left out): only a failed run is said here
        quality = []
        if run_error:
            quality.append(t("rpt_quality_analysis_failed", error=run_error[:200]))
        return ReportDocument(
            report_type=inp.params.report_type, lang=lang, title=t("rpt_title_ransomware"), period_start=inp.start,
            period_end=inp.end, generated_at=inp.now, pce_label=inp.pce_label, kpis=kpis, findings=(),
            findings_pending=(t("rpt_analysis_ransomware"),), data_quality=tuple(quality), sections=())
    if run_error:
        quality.append(t("rpt_quality_analysis_failed", error=run_error[:200]))
    if values["rw_contradictions"]:
        quality.append(t("rpt_rw_quality_contradictions", n=values["rw_contradictions"]))
    shown_terms = _TERMS
    terms = TableBlock(
        title=t("rpt_rw_tbl_terms"),
        columns=(Column(key="term", label=t("rpt_rw_col_term")), Column(key="means", label=t("rpt_rdy_col_means")),
                 Column(key="use", label=t("rpt_rw_col_use"))),
        rows=tuple((t(term), t(means), t(use)) for term, means, use in shown_terms), total_rows=len(shown_terms),
        empty_text="")
    findings: list[Finding] = []
    if ok and lists["priority"]:
        findings.append(Finding(severity=Severity.HIGH, title=t("rpt_rw_finding_priority", n=f"{len(lists['priority']):,}"),
                                why=t("rpt_rw_finding_priority_why"), action=t("rpt_rw_finding_priority_action"),
                                action_code="rw_priority", action_short=t("rpt_act_rw_priority")))
    unsorted = len(unsorted_rows)
    if ok and unsorted:  # lightweight mode keeps no traffic: the lists stay empty, the services do not go away
        findings.append(Finding(severity=Severity.MEDIUM, title=t("rpt_rw_finding_unsorted", n=f"{unsorted:,}"),
                                why=t("rpt_rw_finding_unsorted_why"), action=t("rpt_rw_finding_unsorted_action"),
                                action_code="rw_unsorted", action_short=t("rpt_act_rw_unsorted")))
    if ok and lists["safe_to_block"]:
        findings.append(Finding(severity=Severity.MEDIUM, title=t("rpt_rw_finding_safe", n=f"{len(lists['safe_to_block']):,}"),
                                why=t("rpt_rw_finding_safe_why"), action=t("rpt_rw_finding_safe_action"),
                                action_code="rw_safe", action_short=t("rpt_act_rw_safe")))
    if ok and idle_rows:  # no risk today, exposed as soon as something starts on the port
        findings.append(Finding(severity=Severity.LOW, title=t("rpt_rw_finding_idle", n=f"{len(idle_rows):,}"),
                                why=t("rpt_rw_finding_idle_why"), action=t("rpt_rw_finding_idle_action"),
                                action_code="rw_idle", action_short=t("rpt_act_rw_idle")))
    part_intro = " ".join(x for x in (part_intro, pce_sentence) if x)
    chapters: list[Section] = []
    if one_list:
        chapters.append(unprotected_section.model_copy(update={
            "id": "rw_unprotected", "intro": " ".join((part_intro, unprotected_section.intro or ""))}))
    else:
        idle_table = (by_service_table(idle_rows, t("rpt_rw_sec_idle")).model_copy(update={"xlsx_only": True}),) \
            if idle_rows else ()
        chapters.append(Section(
            id="rw_services", title=t("rpt_rw_sec_services"), intro=part_intro,
            blocks=(actions_share, TextBlock(paragraphs=(t("rpt_rw_actions_how"),)), by_action_table(),
                    *list_tables, *idle_table)))
    chapters.extend((
        Section(id="rw_hosts", title=t("rpt_rw_sec_hosts"), intro=t("rpt_rw_hosts_intro"),
                blocks=(host_table, service_table)),
        # with one list there is no fix-first list to look up allow rules for: no chapter, not an empty one that reads
        # as "computed, nothing found" (6.20.0, .135 lightweight: "no service on the fix-first list")
        *(() if one_list else (Section(id="rw_allow", title=t("rpt_rw_sec_allow"), intro=t("rpt_rw_allow_intro"),
                                       blocks=(allow_table,)),)),
        Section(id="rw_trend", title=t("rpt_rw_sec_trend"), intro=t("rpt_rw_trend_intro"), blocks=(trend,)),
    ))
    # In the security risk report these chapters sit among others: each title names the part ("Priority" alone read
    # as the report's, and so did "Trend" in the list of chapters with nothing this period)
    chapters = [c.model_copy(update={"title": t("rpt_rw_part_title", title=c.title)}) for c in chapters]
    return ReportDocument(
        report_type=inp.params.report_type, lang=lang, title=t("rpt_title_ransomware"), period_start=inp.start,
        period_end=inp.end, generated_at=inp.now, pce_label=inp.pce_label, kpis=kpis, findings=tuple(findings),
        data_quality=tuple(quality),
        # only the terms table is used: the security risk report's own "how" section has the intro
        sections=(Section(id="how", title=t("rpt_rdy_sec_how"),
                          blocks=(terms,)),
                  *chapters))
