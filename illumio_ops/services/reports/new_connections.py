"""The new connections report (spec §6.5.5 分析): every source → destination × port/protocol whose first sighting
in the connection baseline falls in the period, with its management-port class and newest reported decision."""
from __future__ import annotations

import json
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
from illumio_ops.services.analysis.context import (
    LateralContext,
    baseline_before,
    load_lateral_context,
)
from illumio_ops.services.context import AppContext
from illumio_ops.services.flowsource import sources_without_ven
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


WORTH_ROWS = 1_000  # connections the "look at these first" list holds, the most serious first; the XLSX has them all


def _worth(lc: LateralContext) -> tuple[str, list[Any]]:
    """(why a new connection is looked at first, as an SQL expression: 0 into a critical asset, 1 a management port to a
    host inside, 2 from an address without a VEN into a managed host, 3 a management port to anywhere else, NULL: not
    one of these; its parameters). Until 6.21.0 the report listed the earliest 200 of them all: web browsing."""
    critical, critical_keys = _where(lc, "critical")
    admin, admin_params = _where(lc, "admin")
    managed = sorted(k for k, h in lc.hosts.items() if h.managed)
    inside = "dst_key IN (SELECT value FROM json_each(?))"  # one parameter: a fleet of thousands passes SQLite's limit
    listed = json.dumps(managed)
    why = (f"CASE WHEN {critical} THEN 0 WHEN {admin} AND {inside} THEN 1 WHEN src_key LIKE 'ip:%' AND {inside} THEN 2 "
           f"WHEN {admin} THEN 3 END")
    return (why, [*critical_keys, *admin_params, listed, listed, *admin_params])


def _count(conn: sqlite3.Connection, lc: LateralContext, kind: str, start: datetime, end: datetime) -> int:
    clause, params = _where(lc, kind)
    return int(conn.execute(f"SELECT COUNT(*) FROM connection_baseline WHERE {_WINDOW} AND {clause}",
                            [db_time(start), db_time(end), *params]).fetchone()[0])


KINDS = ("new", "admin", "critical", "unmanaged_source")
WORTH_KEYS = {0: "rpt_new_why_row_critical", 1: "rpt_new_why_row_admin", 2: "rpt_new_why_row_unmanaged",
              3: "rpt_new_why_row_admin_out"}  # what _worth gives -> its words


@dataclass(frozen=True)
class NewCounts:
    """How many connections first appeared in a period, per kind, and in the period before it; with what the
    baseline they are read from cannot say. Counted here for this report and for the weekly overview."""
    now: dict[str, int]
    before: dict[str, int | None]  # None: the previous period cannot be compared with
    prev_start: datetime
    prev_known: bool
    partial: str | None  # the period starts before what the baseline keeps: the sentence saying so
    accumulating: str | None  # the baseline is not full yet, or was not all read: the sentence saying so
    comparable: bool = True  # Kpi.comparable: False when a pull did not read the whole baseline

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
    baseline_days = ctx.settings.current().collection.retention.baseline_days
    kept_from = ctx.traffic_floor(baseline_days, now)
    days = baseline_before(ctx, start, lc)
    full = days >= lc.baseline_required
    # a pull that did not read the whole baseline: the previous period, with still less before it, counts more as new
    prev_known = previous_known(ctx, prev_start, start, now=now) and (full or not ctx.ondemand)
    return NewCounts(
        now={k: _count(conn, lc, k, start, end) for k in kinds},
        before={k: _count(conn, lc, k, prev_start, start) if prev_known else None for k in kinds},
        prev_start=prev_start, prev_known=prev_known,
        partial=tr(lang, "rpt_new_older_than_baseline", days=baseline_days) if start < kept_from else None,
        accumulating=None if full else tr(
            lang, "detector_baseline_accumulating", days=f"{days:.0f}", required=lc.baseline_required),
        comparable=full or not ctx.ondemand)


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

    def findings(self, admin_rows: Sequence[sqlite3.Row], *, unmanaged_sources: frozenset[str] = frozenset(),
                 without_ven: frozenset[str] = frozenset(), baseline_full: bool = False) -> tuple[Finding, ...]:
        """New management connections into critical assets first, then from sources without a VEN (an address, or an
        unmanaged workload of the PCE), then between managed hosts: one finding per service of each kind (at most 5),
        with how many connections and up to FINDING_PAIRS of them named — a finding per connection filled the summary
        with five lines about the same port (6.6.0). The last two kinds were only in the table: a first page said
        nothing needs action above seven of them (6.30.0). Between managed hosts only once the baseline is full: until
        then every connection looks new. without_ven: the workloads the flows say have none (the inventory holds
        the managed ones only)."""
        groups: dict[tuple[int, int, int], list[sqlite3.Row]] = {}
        for r in admin_rows:
            src, dst = self.lc.hosts.get(r["src_key"]), self.lc.hosts.get(r["dst_key"])
            inside = dst is not None and dst.managed
            no_ven = inside and (str(r["src_key"]) in without_ven if src is None else not src.managed)
            if dst is not None and dst.critical:
                groups.setdefault((0, r["port"], r["proto"]), []).append(r)
            elif str(r["src_key"]).startswith("ip:") or no_ven:
                if str(r["src_key"]) not in unmanaged_sources:
                    groups.setdefault((1, r["port"], r["proto"]), []).append(r)
            elif inside and src is not None and baseline_full:  # a source not in the inventory: nothing says what it is
                groups.setdefault((2, r["port"], r["proto"]), []).append(r)
        ordered = sorted(groups.items(), key=lambda kv: (kv[0][0], -len(kv[1]), kv[0][1], kv[0][2]))
        out = []
        for (rank, port, proto), rows in ordered[:5]:
            rows = sorted(rows, key=lambda r: r["first_seen"])
            pairs = "; ".join(f"{self.name(r['src_key'])} → {self.name(r['dst_key'])}" for r in rows[:FINDING_PAIRS])
            more = len(rows) - FINDING_PAIRS
            title = self.t("rpt_new_finding_service", n=len(rows), service=port_text(port, proto))
            first = f"{self.name(rows[0]['src_key'])} → {self.name(rows[0]['dst_key'])}"
            out.append(Finding(
                severity=(Severity.HIGH, Severity.MEDIUM, Severity.LOW)[rank], title=title,
                what=self.t("rpt_new_pairs_more", pairs=pairs, n=more) if more > 0 else self.t("rpt_new_pairs", pairs=pairs),
                why=self.t(("rpt_new_why_critical", "rpt_new_why_unmanaged", "rpt_new_why_managed")[rank]),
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
        worth, worth_params = _worth(lc)
        worth_total = int(conn.execute(f"SELECT COUNT(*) FROM connection_baseline WHERE {_WINDOW} AND ({worth}) IS NOT NULL",
                                       [*window, *worth_params]).fetchone()[0])
        worth_rows = conn.execute(f"SELECT *, ({worth}) AS worth FROM connection_baseline WHERE {_WINDOW} AND ({worth}) "
                                  "IS NOT NULL ORDER BY worth, last_seen DESC, src_key, dst_key, port LIMIT ?",
                                  [*worth_params, *window, *worth_params, WORTH_ROWS]).fetchall()
        all_rows = conn.execute(f"SELECT * FROM connection_baseline WHERE {_WINDOW} ORDER BY first_seen, src_key "
                                "LIMIT ?", [*window, ROW_LIMIT]).fetchall()
        unlisted = {str(r["src_key"]) for r in admin_rows if not str(r["src_key"]).startswith("ip:")} - set(lc.hosts)
        without_ven = sources_without_ven(conn, unlisted, since=inp.start, until=inp.end)
        # Seen in the previous period and not since this one began (5.x baseline drift's vanished pairs).
        gone_where = f"last_seen >= ? AND last_seen < ? AND {_ELIGIBLE}"
        gone_window = [db_time(prev_start), db_time(inp.start)]
        gone_total = int(conn.execute(f"SELECT COUNT(*) FROM connection_baseline WHERE {gone_where}",
                                      gone_window).fetchone()[0]) if prev_known else 0
        gone_rows = conn.execute(f"SELECT * FROM connection_baseline WHERE {gone_where} ORDER BY last_seen, src_key "
                                 "LIMIT ?", [*gone_window, ROW_LIMIT]).fetchall() if prev_known else []
    period_keys = {str(r["dst_key"]) for r in by_dst}
    period_keys.update(str(r[key]) for rows in (admin_rows, worth_rows, all_rows) for r in rows
                       for key in ("src_key", "dst_key"))
    b.removed_names = traced_host_names(inp.ctx, period_keys, inp.start, inp.end, inp.lang)
    accumulating = counted.accumulating
    labels = {"new": "rpt_new_kpi_new", "admin": "rpt_new_kpi_admin", "critical": "rpt_new_kpi_critical",
              "unmanaged_source": "rpt_new_kpi_unmanaged_source"}
    partial, note = counted.partial, counted.note
    kpis = tuple(Kpi(key=k, label=b.t(labels[k]), value=now_counts[k], previous=before[k], better="lower",
                     note=note, comparable=counted.comparable) for k in kinds)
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
                             empty_text=b.t("rpt_new_admin_none"), xlsx_only=True,
                             limit_note=b.limit_note(len(admin_rows), now_counts["admin"]))
    all_table = TableBlock(title=b.t("rpt_new_tbl_all"), columns=b.columns(), rows=b.connection_rows(all_rows),
                           host_keys=b.connection_keys(all_rows), host_section="connections",
                           total_rows=max(now_counts["new"], len(all_rows)), empty_text=empty, xlsx_only=True,
                           limit_note=b.limit_note(len(all_rows), now_counts["new"]))
    worth_table = TableBlock(title=b.t("rpt_new_tbl_worth"), columns=(
        Column(key="why", label=b.t("rpt_new_col_why")), *(c for c in b.columns() if c.key not in ("class", "first"))),
        rows=tuple((b.t(WORTH_KEYS[r["worth"]]), row[0], row[1], row[2], *row[5:])
                   for r, row in zip(worth_rows, b.connection_rows(worth_rows), strict=True)),
        host_keys=b.connection_keys(worth_rows), host_section="connections",
        total_rows=max(worth_total, len(worth_rows)), empty_text=b.t("rpt_new_worth_none"),
        limit_note=b.t("rpt_limit_top", shown=f"{len(worth_rows):,}", total=f"{worth_total:,}")
        if worth_total > len(worth_rows) else None)
    # what stopped is a count on the page and a list in the XLSX: thousands of web addresses not visited again
    gone_blocks: tuple[TableBlock | TextBlock, ...]
    if prev_known:
        gone_blocks = (TextBlock(paragraphs=(b.t("rpt_new_disappeared_count", n=f"{gone_total:,}"),)),) if gone_total else ()
        gone_blocks += (TableBlock(title=b.t("rpt_new_tbl_disappeared"), columns=b.columns(),
                                  rows=b.connection_rows(gone_rows), total_rows=max(gone_total, len(gone_rows)),
                                  host_keys=b.connection_keys(gone_rows), host_section="connections",
                                  empty_text=b.t("rpt_new_disappeared_none"), xlsx_only=bool(gone_rows),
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
    all_findings = (*b.findings(admin_rows, unmanaged_sources=unmanaged.finding_sources, without_ven=without_ven,
                                baseline_full=accumulating is None),
                    *unmanaged.findings)
    severity_rank = {Severity.CRITICAL: 0, Severity.HIGH: 1, Severity.MEDIUM: 2, Severity.LOW: 3}
    all_findings = tuple(sorted(all_findings, key=lambda finding: severity_rank[finding.severity])[:8])
    data_quality = tuple(dict.fromkeys((*quality, *unmanaged.data_quality)))
    return ReportDocument(
        report_type=inp.params.report_type, lang=inp.lang, title=b.t("rpt_title_new_connections"),
        period_start=inp.start, period_end=inp.end, generated_at=inp.now, pce_label=inp.pce_label,
        kpis=(*kpis, *unmanaged.kpis), findings=all_findings, data_quality=data_quality, caveats=cov.caveats,
        sections=(Section(id="worth", title=b.t("rpt_new_sec_worth"),
                          intro=" ".join((b.t("rpt_new_intro"), b.t("rpt_new_worth_intro"))),
                          blocks=(worth_table, admin_table, all_table)),
                  Section(id="where", title=b.t("rpt_new_sec_where"), blocks=(service_table, dst_table)),
                  Section(id="disappeared", title=b.t("rpt_new_sec_disappeared"),
                          intro=b.t("rpt_new_disappeared_intro", port=DYNAMIC_FROM), blocks=gone_blocks),
                  *unmanaged.sections))
