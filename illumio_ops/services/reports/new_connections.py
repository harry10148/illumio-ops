"""The new connections report (spec §6.5.5 分析): every source → destination × port/protocol whose first sighting
in the connection baseline falls in the period, with its management-port class and newest reported decision."""
from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, tzinfo
from typing import Any

from illumio_ops.domain.report import (
    Column,
    Finding,
    Kpi,
    ReportDocument,
    Section,
    TableBlock,
    TextBlock,
)
from illumio_ops.domain.values import DYNAMIC_PORTS_FROM, Language, Severity
from illumio_ops.services.analysis.context import LateralContext, load_lateral_context
from illumio_ops.services.context import AppContext
from illumio_ops.services.reports import reads
from illumio_ops.services.reports.common import (
    DECISION_KEYS,
    PORT_CLASS_KEYS,
    host_key,
    host_keys,
    host_name,
    port_text,
    tr,
    traced_host_names,
)
from illumio_ops.services.reports.generate import (
    coverage_text,
    previous_period,
    traffic_covered,
)
from illumio_ops.services.reports.registry import BuildInput
from illumio_ops.store.flowdb.db import db_time

ROW_LIMIT = 100_000
FINDING_PAIRS = 3  # connections a finding names; the rest are counted
ADMIN_ROW_LIMIT = 5_000
TOP = 20
DYNAMIC_FROM = DYNAMIC_PORTS_FROM
# Connections on a dynamic port or with no port (ICMP) are left out of every number and list, and counted aside.
_ELIGIBLE = f"port >= 0 AND port < {DYNAMIC_FROM}"
_WINDOW = f"first_seen >= ? AND first_seen < ? AND {_ELIGIBLE}"


def _where(lc: LateralContext, kind: str) -> tuple[str, list[Any]]:
    if kind == "admin":
        return reads.port_clause([(e.port, e.proto) for e in lc.admin_ports.entries])
    if kind == "critical":
        keys = sorted(k for k, h in lc.hosts.items() if h.critical)
        return (f"dst_key IN ({','.join('?' * len(keys))})" if keys else "0"), list(keys)
    if kind == "unmanaged_source":
        return "src_key LIKE 'ip:%'", []
    return "1", []


def _count(conn: sqlite3.Connection, lc: LateralContext, kind: str, start: datetime, end: datetime) -> int:
    clause, params = _where(lc, kind)
    return int(conn.execute(f"SELECT COUNT(*) FROM connection_baseline WHERE {_WINDOW} AND {clause}",
                            [db_time(start), db_time(end), *params]).fetchone()[0])


KINDS = ("new", "admin", "critical", "unmanaged_source")


@dataclass(frozen=True)
class NewCounts:
    """How many connections first appeared in a period, per kind, and in the period before it; with what the
    baseline they are read from cannot say. Counted here for this report and for the weekly overview."""
    now: dict[str, int]
    before: dict[str, int | None]  # None: the previous period cannot be compared with
    prev_start: datetime
    prev_known: bool
    partial: str | None  # the period starts before what the baseline keeps: the sentence saying so
    accumulating: str | None  # the baseline is not full yet: the sentence saying so

    @property
    def note(self) -> str | None:
        return " ".join(x for x in (self.partial, self.accumulating) if x) or None


def previous_known(ctx: AppContext, prev_start: datetime, start: datetime, *, now: datetime) -> bool:
    """The previous period's new connections can be counted: the baseline still keeps it and its traffic was all
    collected."""
    # The baseline keeps a connection only while it was seen within baseline_days: older periods are partial.
    baseline_days = ctx.settings.current().collection.retention.baseline_days
    kept_from = ctx.traffic_floor(baseline_days, now)  # an on-demand pull holds its whole baseline
    return prev_start >= kept_from and traffic_covered(ctx, prev_start, start, now=now)


def count_new(ctx: AppContext, conn: sqlite3.Connection, lc: LateralContext, *, start: datetime, end: datetime,
              tz: tzinfo | None, now: datetime, lang: Language, kinds: Sequence[str] = KINDS) -> NewCounts:
    """The period's new connections of each kind, and the previous period's where it is known. `conn`: a read of
    ctx's flow store (reads.reading)."""
    prev_start, _ = previous_period(start, end, tz)
    prev_known = previous_known(ctx, prev_start, start, now=now)
    baseline_days = ctx.settings.current().collection.retention.baseline_days
    kept_from = ctx.traffic_floor(baseline_days, now)
    return NewCounts(
        now={k: _count(conn, lc, k, start, end) for k in kinds},
        before={k: _count(conn, lc, k, prev_start, start) if prev_known else None for k in kinds},
        prev_start=prev_start, prev_known=prev_known,
        partial=tr(lang, "rpt_new_older_than_baseline", days=baseline_days) if start < kept_from else None,
        accumulating=None if lc.baseline_full() else tr(
            lang, "detector_baseline_accumulating", days=f"{lc.baseline_days:.0f}", required=lc.baseline_required))


class _Builder:
    def __init__(self, inp: BuildInput) -> None:
        self.inp, self.lang = inp, inp.lang
        self.lc = load_lateral_context(inp.ctx, now=inp.now)
        self.removed_names: dict[str, str] = {}

    def t(self, msg: str, /, **params: object) -> str:
        return tr(self.lang, msg, **params)

    def name(self, key: str) -> str:
        return host_name(self.lc.hosts, key, self.lang, self.lc.address_hosts, self.removed_names)

    def port_class(self, port: int, proto: int) -> str:
        cls = self.lc.admin_ports.class_of(None if port < 0 else port, proto)
        return self.t(PORT_CLASS_KEYS[cls]) if cls is not None else ""

    def connection_rows(self, rows: Sequence[sqlite3.Row]) -> tuple[tuple[Any, ...], ...]:
        return tuple((self.name(r["src_key"]), self.name(r["dst_key"]), port_text(r["port"], r["proto"]),
                      self.port_class(r["port"], r["proto"]), r["first_seen"], r["last_seen"],
                      self.t(DECISION_KEYS.get(r["last_decision"] or "unknown", "decision_unknown")))
                     for r in rows)

    def connection_keys(self, rows: Sequence[sqlite3.Row]) -> dict[str, tuple[str | None, ...]]:
        """The host keys of connection_rows(rows), row for row."""
        hosts = self.lc.hosts
        return host_keys(src=(host_key(hosts, r["src_key"]) for r in rows),
                         dst=(host_key(hosts, r["dst_key"]) for r in rows))

    def columns(self) -> tuple[Column, ...]:
        return (Column(key="src", label=self.t("rpt_col_source"), kind="host"),
                Column(key="dst", label=self.t("rpt_col_destination"), kind="host"),
                Column(key="service", label=self.t("rpt_col_service")),
                Column(key="class", label=self.t("rpt_col_port_class")),
                Column(key="first", label=self.t("rpt_col_first_seen"), kind="time"),
                Column(key="last", label=self.t("rpt_col_last_seen"), kind="time"),
                Column(key="decision", label=self.t("rpt_col_last_decision")))

    def findings(self, admin_rows: Sequence[sqlite3.Row], *, unmanaged_sources: frozenset[str] = frozenset()
                 ) -> tuple[Finding, ...]:
        """New management connections into critical assets first, then from unmanaged sources: one finding per
        service of each kind (at most 5), with how many connections and up to FINDING_PAIRS of them named — a
        finding per connection filled the summary with five lines about the same port (6.6.0)."""
        groups: dict[tuple[int, int, int], list[sqlite3.Row]] = {}
        for r in admin_rows:
            dst = self.lc.hosts.get(r["dst_key"])
            if dst is not None and dst.critical:
                groups.setdefault((0, r["port"], r["proto"]), []).append(r)
            elif str(r["src_key"]).startswith("ip:") and str(r["src_key"]) not in unmanaged_sources:
                groups.setdefault((1, r["port"], r["proto"]), []).append(r)
        ordered = sorted(groups.items(), key=lambda kv: (kv[0][0], -len(kv[1]), kv[0][1], kv[0][2]))
        out = []
        for (rank, port, proto), rows in ordered[:5]:
            rows = sorted(rows, key=lambda r: r["first_seen"])
            pairs = "; ".join(f"{self.name(r['src_key'])} → {self.name(r['dst_key'])}" for r in rows[:FINDING_PAIRS])
            more = len(rows) - FINDING_PAIRS
            title = self.t("rpt_new_finding_service", n=len(rows), service=port_text(port, proto))
            first = f"{self.name(rows[0]['src_key'])} → {self.name(rows[0]['dst_key'])}"
            out.append(Finding(
                severity=Severity.HIGH if rank == 0 else Severity.MEDIUM, title=title,
                what=self.t("rpt_new_pairs_more", pairs=pairs, n=more) if more > 0 else self.t("rpt_new_pairs", pairs=pairs),
                why=self.t("rpt_new_why_critical" if rank == 0 else "rpt_new_why_unmanaged"),
                action=self.t("rpt_new_action"), action_code="new_connections",
                action_short=self.t("rpt_act_new_connections"),
                action_focus=self.t("rpt_new_focus", finding=title, pair=first)))
        return tuple(out)

    def limit_note(self, shown: int, total: int) -> str | None:
        return self.t("rpt_limit_earliest", shown=f"{shown:,}", total=f"{total:,}") if total > shown else None


def build_new_connections(inp: BuildInput) -> ReportDocument:
    b = _Builder(inp)
    lc = b.lc
    window = [db_time(inp.start), db_time(inp.end)]
    kinds = KINDS if lc.settings.critical_assets else tuple(k for k in KINDS if k != "critical")
    with reads.reading(inp.ctx) as conn:
        counted = count_new(inp.ctx, conn, lc, start=inp.start, end=inp.end, tz=inp.tz, now=inp.now, lang=inp.lang)
        now_counts, before = counted.now, counted.before
        prev_start, prev_known = counted.prev_start, counted.prev_known
        left_out = int(conn.execute(
            f"SELECT COUNT(*) FROM connection_baseline WHERE first_seen >= ? AND first_seen < ? AND NOT ({_ELIGIBLE})",
            window).fetchone()[0])
        by_service = conn.execute(f"SELECT port, proto, COUNT(*) AS n FROM connection_baseline WHERE {_WINDOW} "
                                  "GROUP BY port, proto ORDER BY n DESC, port LIMIT ?", [*window, TOP]).fetchall()
        services_total = conn.execute(f"SELECT COUNT(*) FROM (SELECT 1 FROM connection_baseline WHERE {_WINDOW} "
                                      "GROUP BY port, proto)", window).fetchone()[0]
        by_dst = conn.execute(f"SELECT dst_key, COUNT(*) AS n, COUNT(DISTINCT src_key) FROM connection_baseline "
                              f"WHERE {_WINDOW} GROUP BY dst_key ORDER BY n DESC, dst_key LIMIT ?",
                              [*window, TOP]).fetchall()
        dst_total = conn.execute(f"SELECT COUNT(DISTINCT dst_key) FROM connection_baseline WHERE {_WINDOW}",
                                 window).fetchone()[0]
        clause, params = _where(lc, "admin")
        admin_rows = conn.execute(f"SELECT * FROM connection_baseline WHERE {_WINDOW} AND {clause} "
                                  "ORDER BY first_seen, src_key LIMIT ?", [*window, *params, ADMIN_ROW_LIMIT]).fetchall()
        all_rows = conn.execute(f"SELECT * FROM connection_baseline WHERE {_WINDOW} ORDER BY first_seen, src_key "
                                "LIMIT ?", [*window, ROW_LIMIT]).fetchall()
        # Seen in the previous period and not since this one began (5.x baseline drift's vanished pairs).
        gone_where = f"last_seen >= ? AND last_seen < ? AND {_ELIGIBLE}"
        gone_window = [db_time(prev_start), db_time(inp.start)]
        gone_total = int(conn.execute(f"SELECT COUNT(*) FROM connection_baseline WHERE {gone_where}",
                                      gone_window).fetchone()[0]) if prev_known else 0
        gone_rows = conn.execute(f"SELECT * FROM connection_baseline WHERE {gone_where} ORDER BY last_seen, src_key "
                                 "LIMIT ?", [*gone_window, ROW_LIMIT]).fetchall() if prev_known else []
    period_keys = {str(r["dst_key"]) for r in by_dst}
    period_keys.update(str(r[key]) for rows in (admin_rows, all_rows) for r in rows
                       for key in ("src_key", "dst_key"))
    b.removed_names = traced_host_names(inp.ctx, period_keys, inp.start, inp.end, inp.lang)
    accumulating = counted.accumulating
    labels = {"new": "rpt_new_kpi_new", "admin": "rpt_new_kpi_admin", "critical": "rpt_new_kpi_critical",
              "unmanaged_source": "rpt_new_kpi_unmanaged_source"}
    partial, note = counted.partial, counted.note
    kpis = tuple(Kpi(key=k, label=b.t(labels[k]), value=now_counts[k], previous=before[k], better="lower",
                     note=note) for k in kinds)
    empty = b.t("rpt_new_none")
    service_table = TableBlock(title=b.t("rpt_new_tbl_by_service"), columns=(
        Column(key="service", label=b.t("rpt_col_service")), Column(key="class", label=b.t("rpt_col_port_class")),
        Column(key="count", label=b.t("rpt_col_new_connections"), kind="number")),
        rows=tuple((port_text(r[0], r[1]), b.port_class(r[0], r[1]), r[2]) for r in by_service),
        total_rows=int(services_total), empty_text=empty,
        limit_note=b.t("rpt_limit_top", shown=len(by_service), total=services_total)
        if services_total > len(by_service) else None)
    dst_table = TableBlock(title=b.t("rpt_new_tbl_by_destination"), columns=(
        Column(key="dst", label=b.t("rpt_col_destination"), kind="host"),
        Column(key="count", label=b.t("rpt_col_new_connections"), kind="number"),
        Column(key="sources", label=b.t("rpt_col_distinct_sources"), kind="number")),
        rows=tuple((b.name(r[0]), r[1], r[2]) for r in by_dst), total_rows=int(dst_total), empty_text=empty,
        host_keys=host_keys(dst=(host_key(lc.hosts, r[0]) for r in by_dst)), host_section="connections",
        limit_note=b.t("rpt_limit_top", shown=len(by_dst), total=dst_total) if dst_total > len(by_dst) else None)
    admin_table = TableBlock(title=b.t("rpt_new_tbl_admin"), columns=b.columns(),
                             rows=b.connection_rows(admin_rows), total_rows=max(now_counts["admin"], len(admin_rows)),
                             host_keys=b.connection_keys(admin_rows), host_section="connections",
                             empty_text=b.t("rpt_new_admin_none"),
                             limit_note=b.limit_note(len(admin_rows), now_counts["admin"]))
    all_table = TableBlock(title=b.t("rpt_new_tbl_all"), columns=b.columns(), rows=b.connection_rows(all_rows),
                           host_keys=b.connection_keys(all_rows), host_section="connections",
                           total_rows=max(now_counts["new"], len(all_rows)), empty_text=empty,
                           limit_note=b.limit_note(len(all_rows), now_counts["new"]))
    gone_blocks: tuple[TableBlock | TextBlock, ...]
    if prev_known:
        gone_blocks = (TableBlock(title=b.t("rpt_new_tbl_disappeared"), columns=b.columns(),
                                  rows=b.connection_rows(gone_rows), total_rows=max(gone_total, len(gone_rows)),
                                  host_keys=b.connection_keys(gone_rows), host_section="connections",
                                  empty_text=b.t("rpt_new_disappeared_none"),
                                  limit_note=b.limit_note(len(gone_rows), gone_total)),)
    else:
        gone_blocks = (TextBlock(paragraphs=(b.t("rpt_new_disappeared_unknown"),)),)
    cov = coverage_text(inp.ctx, inp.start, inp.end, inp.lang, now=inp.now, tz=inp.tz)
    quality = [*cov.lines]
    if not lc.settings.critical_assets:
        quality.append(b.t("rpt_hint_unset_critical_assets_new"))
    if partial:
        quality.append(partial)
    if accumulating:
        quality.append(accumulating)
    if left_out:
        quality.append(b.t("rpt_new_left_out", n=f"{left_out:,}", port=DYNAMIC_FROM))
    from illumio_ops.services.reports.unmanaged import build_unmanaged_content
    unmanaged = build_unmanaged_content(inp)
    all_findings = (*b.findings(admin_rows, unmanaged_sources=unmanaged.finding_sources), *unmanaged.findings)
    severity_rank = {Severity.CRITICAL: 0, Severity.HIGH: 1, Severity.MEDIUM: 2, Severity.LOW: 3}
    all_findings = tuple(sorted(all_findings, key=lambda finding: severity_rank[finding.severity])[:8])
    data_quality = tuple(dict.fromkeys((*quality, *unmanaged.data_quality)))
    return ReportDocument(
        report_type=inp.params.report_type, lang=inp.lang, title=b.t("rpt_title_new_connections"),
        period_start=inp.start, period_end=inp.end, generated_at=inp.now, pce_label=inp.pce_label,
        kpis=(*kpis, *unmanaged.kpis), findings=all_findings, data_quality=data_quality, caveats=cov.caveats,
        sections=(Section(id="by_service", title=b.t("rpt_new_sec_by_service"), intro=b.t("rpt_new_intro"),
                          blocks=(service_table,)),
                  Section(id="by_destination", title=b.t("rpt_new_sec_by_destination"), blocks=(dst_table,)),
                  Section(id="admin", title=b.t("rpt_new_sec_admin"), blocks=(admin_table,)),
                  Section(id="all", title=b.t("rpt_new_sec_all"), blocks=(all_table,)),
                  Section(id="disappeared", title=b.t("rpt_new_sec_disappeared"),
                          intro=b.t("rpt_new_disappeared_intro", port=DYNAMIC_FROM), blocks=gone_blocks),
                  *unmanaged.sections))
