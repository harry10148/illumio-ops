"""The VEN status report (spec §6.5 報表, §6.5.5 營運: ven_status with tampering and its known causes): which VENs
are online, which went quiet and when, which do not have their policy, what versions, systems and modes the fleet
runs, and which hosts show tampering no known cause explains. From the current inventory; one definition each for
online, version, operating system and mode (5.x had two of each)."""
from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from illumio_ops.domain.report import (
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
from illumio_ops.domain.values import (
    SEVERITY_ORDER,
    IngestSource,
    Language,
    ReportType,
    Severity,
)
from illumio_ops.services.analysis.context import load_lateral_context
from illumio_ops.services.analysis.tamper import list_annotations
from illumio_ops.services.context import AppContext
from illumio_ops.services.reports import reads
from illumio_ops.services.reports.common import (
    BUCKET_PART,
    MODE_KEYS,
    host_key,
    host_keys,
    mode_word,
    modes_share,
    sync_state_name,
    tamper_pattern_name,
    tr,
)
from illumio_ops.services.reports.hints import hint
from illumio_ops.services.reports.history import previous_values
from illumio_ops.services.reports.registry import BuildInput
from illumio_ops.services.reports.render_html import fmt_time
from illumio_ops.store.flowdb import (
    analysis,
    ingest_state,
    labels,
    ven_compat,
    workloads,
)
from illumio_ops.store.flowdb.ven_compat import VenCompat
from illumio_ops.store.flowdb.workloads import WorkloadRow

ONLINE_WITHIN = timedelta(hours=1)
DAY = timedelta(hours=24)
IN_SYNC = frozenset({"applied", "synced"})
MODES = ("full", "selective", "visibility_only", "idle")
OUT_OF_CONTACT = ("lost_24h", "lost_48h", "long_offline")
_KPI_KEYS = {"managed": "rpt_ven_kpi_managed", "online": "rpt_ven_kpi_online",
             "not_online": "rpt_ven_kpi_not_online", "lost_24h": "rpt_ven_kpi_lost_24h",
             "lost_48h": "rpt_ven_kpi_lost_48h", "long_offline": "rpt_ven_kpi_long_offline",
             "status_unknown": "rpt_ven_kpi_status_unknown", "sync_problems": "rpt_ven_kpi_sync_problems",
             "unexplained_tamper": "rpt_ven_kpi_unexplained_tamper"}
_BUCKET_KEYS = {"lost_24h": "rpt_ven_bucket_24h", "lost_48h": "rpt_ven_bucket_48h",
                "long_offline": "rpt_ven_bucket_long"}
COMPAT_STATES = ("pass", "warn", "fail", "unknown", "na")
_COMPAT_KEYS = {"pass": "rpt_ven_compat_pass", "warn": "rpt_ven_compat_warn", "fail": "rpt_ven_compat_fail",
                "unknown": "rpt_ven_compat_unknown", "na": "rpt_ven_compat_na"}
_QUALIFY = {"green": "pass", "yellow": "warn", "red": "fail"}
COMPAT_ISSUES_SHOWN = 3
# The checks of the lab PCE 26.2.20's compatibility report for Linux; any other reads as its name split at underscores.
_COMPAT_CHECK_KEYS = {"required_packages_installed": "rpt_ven_check_packages",
                      "ipsec_service_enabled": "rpt_ven_check_ipsec",
                      "ipv4_forwarding_enabled": "rpt_ven_check_ipv4_forwarding",
                      "ipv6_forwarding_enabled": "rpt_ven_check_ipv6_forwarding",
                      "iptables_rule_cnt": "rpt_ven_check_iptables", "ip6tables_rule_cnt": "rpt_ven_check_ip6tables",
                      "routing_table_conflict": "rpt_ven_check_routing"}
_PROBLEM_KEYS = {"sync_state": "rpt_ven_problem_sync_state", "fw_stale": "rpt_ven_problem_fw_stale",
                 "behind": "rpt_ven_problem_behind", "never_applied": "rpt_ven_problem_never_applied",
                 "health": "rpt_ven_problem_health"}


def is_endpoint(w: WorkloadRow) -> bool:
    """A laptop or desktop by its operating system (win-x86_64-client, macOS-…), not a server: switched off or taken
    away is what it does every day, so its silence is not a server's."""
    os_id = (w.os_id or "").lower()
    return os_id.startswith("macos") or (os_id.startswith("win") and "client" in os_id)


def _when(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def bucket(w: WorkloadRow, now: datetime) -> str:
    """online, lost_24h, lost_48h, long_offline, or unknown (no heartbeat reported: never counted as offline)."""
    beat = _when(w.last_heartbeat_at)
    if beat is None:
        return "unknown"
    # As of the inventory read that copied the heartbeat (once an hour by default; the VEN beats every few minutes):
    # aged against the clock instead, a whole fleet read 58 minutes ago showed as lost. The read's own age is shown
    # beside the counts (fleet overview fetched_at, the report's inventory time).
    read = _when(w.fetched_at)
    age = (min(now, read) if read is not None else now) - beat
    if w.online == 1 and age <= ONLINE_WITHIN:
        return "online"
    return "lost_24h" if age <= DAY else "lost_48h" if age <= 2 * DAY else "long_offline"


def problems(w: WorkloadRow) -> list[str]:
    """Policy sync problems of an online VEN; fields it did not report are not held against it."""
    out = []
    if w.policy_sync_state is not None and w.policy_sync_state not in IN_SYNC:
        out.append("sync_state")
    if w.fw_config_current == 0:
        out.append("fw_stale")
    received, applied = _when(w.policy_received_at), _when(w.policy_applied_at)
    if w.agent_status is not None and applied is None:
        out.append("never_applied")
    elif received is not None and applied is not None and received > applied:
        out.append("behind")
    health: Any = json.loads(w.agent_health_json) if w.agent_health_json else []
    if any(isinstance(h, Mapping) and str(h.get("severity", "")).lower() in ("error", "warning") for h in health):
        out.append("health")
    return out


def compat_state(report: VenCompat | None, mode: str | None) -> str:
    """pass, warn or fail from the qualify status of the PCE's compatibility report (green, yellow, red); unknown when
    the PCE has none or it was not read yet; na for a host not in Idle (the PCE writes the report while a VEN is in
    Idle, so a report kept from before is a leftover, and the collector asks only about a host in Idle)."""
    if mode != "idle":
        return "na"
    status = (report.qualify_status or "").lower() if report is not None else ""
    return _QUALIFY.get(status, "unknown")


@dataclass(frozen=True)
class Fleet:
    """The managed hosts as the inventory has them now, and what the VEN status report says of them: read once, by
    this report and by the weekly overview, so the two cannot count a host differently."""
    hosts: list[WorkloadRow]
    sets: dict[int, dict[str, str]]  # label set -> its labels
    name: dict[str, str]  # href -> the host's name
    buckets: dict[str, str]  # href -> bucket()
    counts: Counter[str]  # hosts per bucket
    trouble: dict[str, list[str]]  # online hosts with policy sync problems -> problems()
    tamper: Any  # the tamper analysis' stored result; None before its first run
    tamper_hosts: list[Any]
    unexplained: int  # hosts with tampering no known cause explains in the last 7 days
    report_of: dict[str, VenCompat | None]  # href -> the PCE's compatibility report of its VEN
    compat: dict[str, str]  # href -> compat_state()
    compat_counts: Counter[str]
    computed_at: str | None  # the tamper analysis' last run
    run_error: str | None
    known: bool  # the inventory has been collected: before that, no host here says nothing about the hosts there are
    collected_at: str | None  # when it was

    def offline(self) -> list[WorkloadRow]:
        """The hosts out of contact, the latest heartbeat first."""
        return sorted((w for w in self.hosts if self.buckets[w.href] in _BUCKET_KEYS),
                      key=lambda w: w.last_heartbeat_at or "", reverse=True)


def read_fleet(ctx: AppContext, now: datetime) -> Fleet:
    with reads.reading(ctx) as conn:
        fleet = [w for w in workloads.all_workloads(conn) if w.managed]
        sets = labels.label_sets(conn, {w.label_set for w in fleet if w.label_set is not None})
        reports = ven_compat.by_ven(conn)
        inventory = ingest_state.get(conn, IngestSource.INVENTORY)
        tamper_row = analysis.read_result(conn, "tamper")
        computed_at, run_error = reads.analysis_state(conn, "tamper")
    name = {w.href: w.hostname or w.href.rsplit("/", 1)[-1] for w in fleet}
    buckets = {w.href: bucket(w, now) for w in fleet}
    trouble = {w.href: problems(w) for w in fleet if buckets[w.href] == "online"}
    tamper = json.loads(tamper_row["result_json"]) if tamper_row is not None else None
    tamper_hosts = list((tamper or {}).get("hosts") or ())
    report_of = {w.href: reports.get(w.ven_href) if w.ven_href else None for w in fleet}
    compat = {w.href: compat_state(report_of[w.href], w.enforcement_mode) for w in fleet}
    return Fleet(hosts=fleet, sets=sets, name=name, buckets=buckets, counts=Counter(buckets.values()),
                 trouble={h: p for h, p in trouble.items() if p}, tamper=tamper, tamper_hosts=tamper_hosts,
                 unexplained=sum(1 for h in tamper_hosts if int(h.get("unexplained_7d") or 0) > 0),
                 report_of=report_of, compat=compat, compat_counts=Counter(compat.values()),
                 computed_at=computed_at, run_error=run_error,
                 known=bool(fleet) or (inventory is not None and inventory.last_ok_at is not None),
                 collected_at=max((w.fetched_at for w in fleet), default=None) or (
                     inventory.last_ok_at.isoformat() if inventory is not None and inventory.last_ok_at else None))


def ven_findings(fleet: Fleet, lang: Language) -> list[Finding]:
    """What the fleet's state asks an operator to do, most severe first. Each finding counts the rows of a table of
    the VEN status report; none of them means that report says nothing needs action."""
    def t(msg: str, /, **params: object) -> str:
        return tr(lang, msg, **params)
    counts, compat_counts, offline = fleet.counts, fleet.compat_counts, fleet.offline()
    found: list[Finding] = []
    if offline:
        # the one out of contact the longest, among those whose last heartbeat is known
        # a server before a laptop
        oldest_out = min((w for w in offline if w.last_heartbeat_at),
                         key=lambda w: (is_endpoint(w), w.last_heartbeat_at or ""), default=None)
        endpoints = sum(1 for w in offline if is_endpoint(w))
        # a server out of contact for two days is high; a laptop is not one until someone asks for it
        server_out = any(not is_endpoint(w) and fleet.buckets[w.href] == "long_offline" for w in offline)
        found.append(Finding(
            severity=Severity.HIGH if server_out else Severity.MEDIUM,
            title=t("rpt_ven_find_offline_title", n=f"{len(offline):,}"),
            what=t("rpt_ven_find_offline_what", servers=len(offline) - endpoints, endpoints=endpoints,
                   d1=counts["lost_24h"], d2=counts["lost_48h"], old=counts["long_offline"]),
            why=t("rpt_ven_find_offline_why"), action=t("rpt_ven_find_offline_action"), action_code="ven_offline",
            action_short=t("rpt_act_ven_offline"),
            action_focus=t("rpt_ven_find_offline_focus", host=fleet.name[oldest_out.href]) if oldest_out else ""))
    if fleet.unexplained:
        found.append(Finding(severity=Severity.HIGH, title=t("rpt_ven_find_tamper_title", n=f"{fleet.unexplained:,}"),
                             what=t("rpt_ven_find_tamper_what"), why=t("rpt_ven_find_tamper_why"),
                             action=t("rpt_ven_find_tamper_action"), action_code="ven_tamper",
                             action_short=t("rpt_act_ven_tamper")))
    if fleet.trouble:
        found.append(Finding(severity=Severity.MEDIUM, title=t("rpt_ven_find_sync_title", n=f"{len(fleet.trouble):,}"),
                             why=t("rpt_ven_find_sync_why"), action=t("rpt_ven_find_sync_action"),
                             action_code="ven_sync", action_short=t("rpt_act_ven_sync")))
    not_passed = compat_counts["warn"] + compat_counts["fail"]
    if not_passed:
        found.append(Finding(
            # the title says which results there are: a warning is not a failure (6.19.0 reader test)
            severity=Severity.MEDIUM,
            title=t("rpt_ven_find_compat_title_warn", n=f"{not_passed:,}") if not compat_counts["fail"]
            else t("rpt_ven_find_compat_title", n=f"{not_passed:,}") if not compat_counts["warn"]
            else t("rpt_ven_find_compat_title_mixed", n=f"{not_passed:,}"),
            what=t("rpt_ven_find_compat_what", warn=compat_counts["warn"], fail=compat_counts["fail"]),
            why=t("rpt_ven_find_compat_why"), action=t("rpt_ven_find_compat_action"), action_code="ven_compat",
            action_short=t("rpt_act_ven_compat")))
    found.sort(key=lambda f: -SEVERITY_ORDER.index(f.severity))
    return [f.model_copy(update={"home": ReportType.VEN_STATUS}) for f in found]


def build_ven_status(inp: BuildInput) -> ReportDocument:
    lang, now = inp.lang, inp.now

    def t(msg: str, /, **params: object) -> str:
        return tr(lang, msg, **params)

    lc = load_lateral_context(inp.ctx, now=now)
    env_key = lc.settings.environment_label_key
    state = read_fleet(inp.ctx, now)
    fleet, sets, name, buckets, counts, trouble = (state.hosts, state.sets, state.name, state.buckets, state.counts,
                                                   state.trouble)
    tamper, tamper_hosts, unexplained = state.tamper, state.tamper_hosts, state.unexplained
    report_of, compat, compat_counts = state.report_of, state.compat, state.compat_counts
    computed_at, run_error = state.computed_at, state.run_error
    values: dict[str, int | None] = {
        "managed": len(fleet), "online": counts["online"],
        "not_online": sum(counts[b] for b in OUT_OF_CONTACT), "lost_24h": counts["lost_24h"],
        "lost_48h": counts["lost_48h"], "long_offline": counts["long_offline"], "status_unknown": counts["unknown"],
        "sync_problems": len(trouble), "unexplained_tamper": unexplained if tamper is not None else None}
    before = previous_values(inp)
    # the tampering number and section come from the tamper analysis: left out until it has run (6.6.0)
    kpis = tuple(Kpi(key=k, label=t(label), value=values[k], previous=(before or {}).get(k),
                     better="higher" if k in ("managed", "online") else "lower")
                 for k, label in _KPI_KEYS.items() if values[k] is not None and state.known)

    def stamp(value: str | None) -> str | None:
        return value or None  # time columns: the renderers show it in the display zone; missing stays blank
    offline = sorted(state.offline(), key=is_endpoint)  # servers first, each kind by its latest heartbeat
    offline_table = TableBlock(
        title=t("rpt_ven_tbl_offline"),
        columns=(Column(key="host", label=t("rpt_col_host"), kind="host"),
                 Column(key="kind", label=t("rpt_ven_col_kind")),
                 Column(key="bucket", label=t("rpt_ven_col_bucket")),
                 Column(key="heartbeat", label=t("rpt_ven_col_heartbeat"), kind="time"),
                 Column(key="sync", label=t("rpt_ven_col_sync")), Column(key="version", label=t("rpt_ven_col_version"))),
        rows=tuple((name[w.href], t("rpt_ven_kind_endpoint" if is_endpoint(w) else "rpt_ven_kind_server"), t(_BUCKET_KEYS[buckets[w.href]]), stamp(w.last_heartbeat_at),
                    sync_state_name(lang, w.policy_sync_state), w.ven_version or "—") for w in offline),
        total_rows=len(offline), empty_text=t("rpt_ven_none_offline" if state.known else "rpt_ven_quality_no_inventory"),
        host_keys=host_keys(host=(w.href for w in offline)), host_section="status")
    no_label = t("rpt_no_label")

    def app_env(w: WorkloadRow) -> str:
        lab = sets.get(w.label_set, {}) if w.label_set is not None else {}
        return f"{lab.get('app') or no_label} ({lab.get(env_key) or no_label})"

    def compat_cell(w: WorkloadRow) -> str:
        state, report = t(_COMPAT_KEYS[compat[w.href]]), report_of[w.href]
        issues = report.issues if report is not None and compat[w.href] in ("warn", "fail") else ()
        if not issues:
            return state
        names = [t(_COMPAT_CHECK_KEYS[i]) if i in _COMPAT_CHECK_KEYS else i.replace("_", " ")
                 for i in issues[:COMPAT_ISSUES_SHOWN]]
        shown = t("rpt_ven_compat_sep").join(names)
        more = len(issues) - COMPAT_ISSUES_SHOWN
        return t("rpt_ven_compat_issues", state=state, issues=f"{shown} +{more}" if more > 0 else shown)
    online = sorted((w for w in fleet if buckets[w.href] == "online"), key=lambda w: name[w.href])
    online_table = TableBlock(
        title=t("rpt_ven_tbl_online"),
        columns=(Column(key="host", label=t("rpt_col_host"), kind="host"),
                 Column(key="app", label=t("rpt_col_app_env")),
                 Column(key="version", label=t("rpt_ven_col_version")), Column(key="os", label=t("rpt_ven_col_os")),
                 Column(key="mode", label=t("rpt_ven_col_mode")),
                 Column(key="heartbeat", label=t("rpt_ven_col_heartbeat"), kind="time"),
                 Column(key="sync", label=t("rpt_ven_col_sync")), Column(key="compat", label=t("rpt_ven_col_compat"))),
        rows=tuple((name[w.href], app_env(w), w.ven_version or "—", w.os_id or "—",
                    mode_word(lang, w.enforcement_mode) if w.enforcement_mode in MODE_KEYS else t("rpt_ven_unknown"),
                    stamp(w.last_heartbeat_at), sync_state_name(lang, w.policy_sync_state), compat_cell(w))
                   for w in online),
        total_rows=len(online), empty_text=t("rpt_ven_none_online"),
        host_keys=host_keys(host=(w.href for w in online)), host_section="status", xlsx_only=True)
    # of the hosts online, the page lists the ones something is wrong with (here and under policy sync)
    checked = sorted((w for w in fleet if compat[w.href] in ("warn", "fail")), key=lambda w: (
        compat[w.href] != "fail", name[w.href]))
    checked_table = TableBlock(
        title=t("rpt_ven_tbl_checked"),
        columns=(Column(key="host", label=t("rpt_col_host"), kind="host"), Column(key="app", label=t("rpt_col_app_env")),
                 Column(key="compat", label=t("rpt_ven_col_compat"))),
        rows=tuple((name[w.href], app_env(w), compat_cell(w)) for w in checked), total_rows=len(checked),
        empty_text=t("rpt_ven_none_checked"), host_keys=host_keys(host=(w.href for w in checked)),
        host_section="status")
    # the states, reporting first; the hosts of each are counted in the numbers above (and listed in the tables)
    state_share = ShareBlock(title=t("rpt_wk_chart_ven_state"), empty_text=t("rpt_ven_none_hosts"), parts=tuple(
        Share(label=t(_KPI_KEYS["status_unknown" if b == "unknown" else b]), value=counts[b], tone=BUCKET_PART[b])
        for b in BUCKET_PART))
    compat_table = TableBlock(
        title=t("rpt_ven_tbl_compat"),
        columns=(Column(key="state", label=t("rpt_ven_col_compat")),
                 Column(key="n", label=t("rpt_col_managed_hosts"), kind="number")),
        rows=tuple((t(_COMPAT_KEYS[c]), compat_counts[c]) for c in COMPAT_STATES), total_rows=len(COMPAT_STATES),
        empty_text=t("rpt_ven_none_hosts"), xlsx_only=bool(fleet))
    by_href = {w.href: w for w in fleet}
    sync_rows = sorted(trouble.items(), key=lambda kv: name[kv[0]])
    sync_table = TableBlock(
        title=t("rpt_ven_tbl_sync"),
        columns=(Column(key="host", label=t("rpt_col_host"), kind="host"),
                 Column(key="problems", label=t("rpt_ven_col_problems")),
                 Column(key="sync", label=t("rpt_ven_col_sync")),
                 Column(key="received", label=t("rpt_ven_col_received"), kind="time"),
                 Column(key="applied", label=t("rpt_ven_col_applied"), kind="time")),
        rows=tuple((name[h], ", ".join(t(_PROBLEM_KEYS[p]) for p in ps), sync_state_name(lang, by_href[h].policy_sync_state),
                    stamp(by_href[h].policy_received_at), stamp(by_href[h].policy_applied_at)) for h, ps in sync_rows),
        total_rows=len(sync_rows), empty_text=t("rpt_ven_none_sync"),
        host_keys=host_keys(host=(h for h, _ in sync_rows)), host_section="status")

    def tally(title: str, label: str, keyfn: Any) -> TableBlock:
        c = Counter(keyfn(w) or t("rpt_ven_unknown") for w in fleet)
        rows = tuple(sorted(c.items(), key=lambda kv: (-kv[1], kv[0])))
        return TableBlock(title=title, columns=(Column(key="k", label=label),
                                                Column(key="n", label=t("rpt_col_managed_hosts"), kind="number")),
                          rows=rows, total_rows=len(rows), empty_text=t("rpt_ven_none_hosts"))
    versions = tally(t("rpt_ven_tbl_versions"), t("rpt_ven_col_version"), lambda w: w.ven_version)
    systems = tally(t("rpt_ven_tbl_os"), t("rpt_ven_col_os"), lambda w: w.os_id)

    groups: dict[str, Counter[str]] = {}
    for w in fleet:
        groups.setdefault(app_env(w), Counter())[w.enforcement_mode if w.enforcement_mode in MODES else "unknown"] += 1

    def pct(n: int, d: int) -> str:
        return f"{100 * n / d:.1f}%" if d else "—"
    ordered = sorted(groups.items(), key=lambda kv: (-sum(kv[1].values()), kv[0]))
    modes = TableBlock(
        title=t("rpt_sec_tbl_enforcement"),
        columns=(Column(key="app", label=t("rpt_col_app_env")),
                 Column(key="hosts", label=t("rpt_col_managed_hosts"), kind="number"),
                 *(Column(key=m, label=mode_word(lang, m), kind="number") for m in MODES),
                 Column(key="unknown", label=t("rpt_ven_unknown"), kind="number"),
                 Column(key="enforced", label=t("rpt_col_enforced_pct"))),
        rows=tuple((g, sum(c.values()), *(c[m] for m in MODES), c["unknown"],
                    pct(c["full"], sum(c.values()))) for g, c in ordered),
        # the security risk report prints it, with what to do about it
        total_rows=len(ordered), empty_text=t("rpt_ven_none_hosts"), xlsx_only=bool(ordered))

    tamper_blocks: tuple[TableBlock | TextBlock, ...]
    if tamper is None:
        tamper_blocks = ()
    else:
        notes = list_annotations(inp.ctx)
        # printed: the hosts with a record in the last 7 days (the analysis lists the unexplained first); the others'
        # last one is weeks old
        tamper_hosts = sorted(tamper_hosts, key=lambda h: not int(h.get("n_7d") or 0))
        recent = sum(1 for h in tamper_hosts if int(h.get("n_7d") or 0))
        tamper_blocks = (TableBlock(
            title=t("rpt_ven_tbl_tamper"),
            columns=(Column(key="host", label=t("rpt_col_host"), kind="host"),
                     Column(key="n60", label=t("rpt_ven_col_tamper_60d"), kind="number"),
                     Column(key="n7", label=t("rpt_ven_col_tamper_7d"), kind="number"),
                     Column(key="unexplained", label=t("rpt_ven_col_unexplained"), kind="number"),
                     Column(key="pattern", label=t("rpt_ven_col_pattern")),
                     Column(key="last", label=t("rpt_ven_col_last"), kind="time")),
            rows=tuple((h.get("hostname") or name.get(str(h.get("href")), str(h.get("href"))), int(h.get("n_60d") or 0),
                        int(h.get("n_7d") or 0), int(h.get("unexplained_7d") or 0), tamper_pattern_name(lang, h.get("pattern")),
                        stamp(h.get("last_at"))) for h in tamper_hosts),
            total_rows=len(tamper_hosts), empty_text=t("rpt_ven_none_tamper"),
            html_rows=recent if recent < len(tamper_hosts) else None, html_rows_always=True,
            html_note=t("rpt_ven_tamper_older", n=len(tamper_hosts) - recent) if recent < len(tamper_hosts) else None,
            host_keys=host_keys(host=(host_key(name, h.get("href")) for h in tamper_hosts)), host_section="tamper"),
            TextBlock(paragraphs=(t("rpt_ven_tamper_known", n=len(notes)),)))

    quality = [t("rpt_ven_quality_inventory", at=fmt_time(state.collected_at, inp.tz)) if state.collected_at else t("rpt_ven_quality_no_inventory"),
               t("rpt_ven_quality_online"), t("rpt_ven_quality_compat", n=compat_counts["unknown"])]
    oldest = min((r.report_at for h, r in report_of.items() if r is not None and r.report_at
                  and compat[h] != "na"), default=None)
    if oldest:
        quality.append(t("rpt_ven_quality_compat_oldest", at=fmt_time(oldest, inp.tz)))
    if computed_at:
        quality.append(t("rpt_quality_analysis_at", at=fmt_time(computed_at, inp.tz)))
    if run_error:
        quality.append(t("rpt_quality_analysis_failed", error=run_error[:200]))
    if counts["unknown"]:
        quality.append(t("rpt_ven_quality_unknown", n=counts["unknown"]))
    found = ven_findings(state, lang)
    return ReportDocument(
        report_type=inp.params.report_type, lang=lang, title=t("rpt_title_ven_status"), period_start=inp.start,
        period_end=inp.end, generated_at=now, pce_label=inp.pce_label, kpis=kpis, findings=tuple(found),
        findings_pending=(*(() if state.known else (t("rpt_wk_pending_vens"),)),
                          *((t("rpt_analysis_tamper"),) if tamper is None else ())),
        data_quality=(*quality, *(() if tamper is not None else (hint(lang, "rpt_hint_pending_ven_tamper"),))),
        # nothing read yet: every table would say that nothing is wrong
        sections=() if not state.known else (Section(id="online", title=t("rpt_ven_sec_state"),
                          blocks=(state_share, modes_share(lang, t("rpt_wk_chart_modes"), sum(groups.values(), Counter()),
                                                           t("rpt_ven_none_hosts")), online_table, modes)),
                  Section(id="offline", title=t("rpt_ven_sec_offline"), intro=t("rpt_ven_offline_intro"),
                          blocks=(offline_table,)),
                  Section(id="sync", title=t("rpt_ven_sec_sync"), intro=t("rpt_ven_sync_intro"), blocks=(sync_table,)),
                  Section(id="compat", title=t("rpt_ven_sec_compat"), intro=t("rpt_ven_online_intro"),
                          blocks=(checked_table, compat_table)),
                  Section(id="versions", title=t("rpt_ven_sec_versions"), blocks=(versions, systems)),
                  *((Section(id="tamper", title=t("rpt_ven_sec_tamper"), intro=t("rpt_ven_tamper_intro"),
                             blocks=tamper_blocks),) if tamper is not None else ())))
