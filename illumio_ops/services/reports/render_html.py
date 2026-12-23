"""ReportDocument -> one self-contained HTML file in the report shell (5.x report_shell.css / report_table.js,
copied from src/report/exporters/assets at 9ad38389; the column fitting in report_table.js is v6's). Every value
from the PCE or the store is escaped here; truncation follows the rules in domain.report and is always stated.

The page, top to bottom (UI redesign spec §9.1; each part has a data-role): the cover with the one-sentence
conclusion; "know this before reading the numbers" (caveats); the three lead numbers (lead-kpis, their notes under
the row in lead-notes); the things to do first (top-actions); every finding as a card (findings); the other numbers
(other-kpis); the contents; the sections; and last the part "how to read this report" — the builder's `how` section,
the data notes (a section this renderer writes, id `notes`) and the sections that hold nothing."""
from __future__ import annotations

import html
import math
import re
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, tzinfo
from functools import cache
from importlib import resources
from unicodedata import east_asian_width

from illumio_ops.domain.actions import TopAction, action_number, top_actions
from illumio_ops.domain.conclusion import REPORT_TITLE_KEYS
from illumio_ops.domain.report import (
    BAR_POINT_CAP,
    CELL_SOFT_MAX,
    HTML_ROW_CAP,
    PRINT_ROW_CAP,
    BarBlock,
    Cell,
    Column,
    Finding,
    Kpi,
    RankBlock,
    ReportDocument,
    Section,
    ShareBlock,
    TableBlock,
    TextBlock,
    period_text,
)
from illumio_ops.domain.values import Language, ReportType, Severity
from illumio_ops.i18n import translate
from illumio_ops.services.reports import glossary
from illumio_ops.services.reports.common import host_url
from illumio_ops.services.reports.finish import NOT_RUN_REASONS, NOTHING, UNEVALUATED
from illumio_ops.services.reports.sheets import sheet_names
from illumio_ops.services.reports.svg import (
    bar_svg,
    rank_bar_svg,
    share_svg,
    swatch_svg,
)

SEVERITY_TONE = {Severity.CRITICAL: "crit", Severity.HIGH: "crit", Severity.MEDIUM: "warn", Severity.LOW: "info"}
# The top rule of the first page shows the report's highest severity (spec §8); no finding: grey.
TOP_RULE = {Severity.CRITICAL: "crit", Severity.HIGH: "high", Severity.MEDIUM: "medium", Severity.LOW: "low"}
SEVERITY_RANK = (Severity.LOW, Severity.MEDIUM, Severity.HIGH, Severity.CRITICAL)
WIDE_COLUMNS = 9  # report_shell.css: tables this wide get a landscape print page
LEAD_KPIS = 3  # the numbers the first page leads with (finish() puts the type's lead numbers first)
# Section ids with a fixed place: the rules that were not evaluated close the ordinary sections; `how`, the data
# notes and the sections that hold nothing are the closing part, in that order.
HOW, NOTES, TERMS = "how", "notes", "terms"
BETTER_KEYS = {"higher": "rpt_kpi_better_higher", "lower": "rpt_kpi_better_lower"}  # neutral: nothing is said
_SLOT = "\ufffc"  # stands in a translated sentence for markup put in after escaping
_CSS = """
/* The console's light palette (UI redesign spec §7, §8): the same greys, ink and severity colours as the GUI. */
:root {
  --canvas: #F4F6F8; --surface-2: #F4F6F8; --text-1: #111827; --text-2: #374151; --text-3: #4B5563;
  --line: #E5E7EB; --line-soft: #F0F2F5; --track: #E5E7EB; --accent: #2563EB; --accent-fg: #1D4ED8;
  --tone-crit-border: #FCA5A5; --tone-crit-fg: #B91C1C; --tone-crit-bg: #FEF2F2;
  --tone-warn-border: #FDBA74; --tone-warn-fg: #C2410C; --tone-warn-bg: #FFF7ED;
  --tone-info-border: #CBD5E1; --tone-info-fg: #4B5563; --tone-info-bg: #F8FAFC;
  --tone-ok-border: #86EFAC; --tone-ok-fg: #15803D; --tone-ok-bg: #F0FDF4;
}
.cover { border-top: 6px solid #9CA3AF; }
.cover[data-top="crit"] { border-top-color: #B91C1C; }
.cover[data-top="high"] { border-top-color: #C2410C; }
.cover[data-top="medium"] { border-top-color: #A16207; }
.cover[data-top="low"] { border-top-color: #4B5563; }
.conclusion { font-size: 1.35em; line-height: 1.5; font-weight: 600; color: var(--text-1); margin: 0.6em 0 0.8em; }
.mitre-chips { margin-top: 4px; display: flex; flex-wrap: wrap; gap: 4px; }
.host-chips { display: flex; flex-wrap: wrap; gap: 4px 6px; align-items: baseline; }
.host-chip { display: inline-block; max-width: 100%; padding: 1px 8px; border-radius: 999px; font-weight: 600;
  color: var(--accent-fg); background: var(--surface-2); border: 1px solid var(--line); overflow-wrap: anywhere; }
@media print {
  thead { display: table-header-group; }
  tr { break-inside: avoid; }
  .print-btn { display: none; }
}
.report-bars rect { fill: var(--tone-info-border); }
.report-bars text { fill: var(--ink); }
.kpi-trend { font-size: 0.8em; color: var(--tone-neutral-fg); }
.kpi-note { font-size: 0.8em; color: var(--tone-neutral-fg); }
/* A long table may break across printed pages (rows still never split; the header repeats): the shell keeps a
   panel whole, which moved every long table to a fresh page and left the page before it blank. One cut on paper to its
   first PRINT_ROW_CAP rows is a short table there: whole, with the sentence that says so. */
@media print { .report-table-panel--long:not(:has(table[data-print-cap])) { break-inside: auto; } }

/* ── stage 3a: the first page, the cards, the closing part ─────────────────────────────────────────────── */
/* A label that may hold Chinese is not letter-spaced ("期 間"). */
html[lang="zh-TW"] .cover-eyebrow, html[lang="zh-TW"] .cover-meta dt, html[lang="zh-TW"] .kpi-label,
html[lang="zh-TW"] .th-label, html[lang="zh-TW"] .toc h2, html[lang="zh-TW"] .badge,
html[lang="zh-TW"] .print-btn { letter-spacing: 0; }
.first-page, .findings, .other-kpis { grid-column: 1 / -1; min-width: 0; margin: 0 0 var(--space-7); }
.first-page a, .findings a, a[data-role="host-link"] { color: var(--text-1); text-decoration: underline;
  text-decoration-color: #8A8F91; text-underline-offset: 3px; }
.caveats { border-left: 3px solid var(--accent-fg); background: var(--surface-2); padding: 10px 14px;
  margin: 0 0 var(--space-6); font-size: var(--fs-ui); overflow-wrap: anywhere; }
.caveats strong { display: block; }
.caveats p { margin: 2px 0 0; }
/* One row, as many equal cells as there are numbers (three at most); the cells of a row are as tall as the tallest.
   A narrow screen stacks them (each as tall as the tallest, by grid-auto-rows); paper keeps the row. */
.lead-kpis { display: grid; grid-auto-flow: column; grid-auto-columns: minmax(0, 1fr); gap: 12px; margin: 0 0 8px; }
.lead-meaning { font-size: var(--fs-mini); color: var(--text-2); line-height: 1.45; }
.lead-kpi { border: 1px solid var(--line); border-radius: 8px; padding: 14px 16px; min-width: 0;
  display: flex; flex-direction: column; gap: 4px; break-inside: avoid; }
.lead-label { font-size: var(--fs-body); color: var(--text-2); overflow-wrap: anywhere; }
.lead-value { font-size: 30px; font-weight: 600; line-height: 1.2; font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere; color: var(--text-1); }
.lead-change { font-size: var(--fs-body); color: var(--text-3); }
.lead-change[data-trend="better"] { color: var(--tone-ok-fg); }
.lead-change[data-trend="worse"] { color: var(--tone-crit-fg); }
.lead-better { font-size: var(--fs-mini); color: var(--text-3); }
.lead-notes { font-size: var(--fs-body); color: var(--text-3); margin: 0 0 var(--space-6); overflow-wrap: anywhere; }
.lead-notes p { margin: 2px 0; }
.verdict p { margin: 0 0 6px; color: var(--text-1); font-weight: 600; }
.findings-note { font-size: var(--fs-body); color: var(--text-3); margin: 0 0 var(--space-4); overflow-wrap: anywhere; }
@media screen and (max-width: 820px) {
  .lead-kpis { grid-auto-flow: row; grid-auto-rows: 1fr; }
  .finding dl { grid-template-columns: minmax(0, 1fr); }
}
.top-actions { margin: var(--space-6) 0 0; }
.top-actions > h2, .findings > h2, .other-kpis > h2 { font-size: var(--fs-lead); margin: 0 0 10px; break-after: avoid; }
.top-actions ol { list-style: none; margin: 0 0 8px; padding: 0; display: grid; gap: 8px; }
.top-action { display: grid; grid-template-columns: 24px minmax(0, 1fr); gap: 10px; background: var(--surface-2);
  border-radius: 8px; padding: 12px 14px; break-inside: avoid; }
.action-num { width: 24px; height: 24px; border-radius: 50%; background: var(--text-1); color: #FFFFFF;
  font-weight: 600; font-size: 13px; display: grid; place-items: center; }
.action-body { min-width: 0; overflow-wrap: anywhere; }
.action-short { font-weight: 600; }
.action-focus { font-weight: 600; }
.finding-lines { list-style: none; margin: 0 0 8px; padding: 0; }
.finding-lines li { padding: 6px 0; border-bottom: 1px solid var(--line-soft); overflow-wrap: anywhere;
  break-inside: avoid; }
.notes-more summary { cursor: pointer; color: var(--text-3); }
.top-actions p { margin: 4px 0 0; }
.finding { border: 1px solid var(--line); border-radius: 8px; padding: 14px 16px; margin: 0 0 10px;
  break-inside: avoid; }
.finding h3 { margin: 0 0 8px; font-size: var(--fs-ui); overflow-wrap: anywhere; }
.finding dl { display: grid; grid-template-columns: 8.5em minmax(0, 1fr); gap: 4px 12px; margin: 0;
  font-size: var(--fs-body); }
.finding dt { color: var(--text-3); }
.finding dd { margin: 0; min-width: 0; overflow-wrap: anywhere; }
.part-title { margin: 0 0 var(--space-6); padding-top: var(--space-5); border-top: 1px solid var(--line);
  font-size: var(--fs-lead); break-after: avoid; }
.toc li.toc-part { padding: var(--space-4) 0 var(--space-2); font-size: var(--fs-mini); color: var(--text-3);
  font-weight: 600; }
.notes-list { margin: 0; padding-left: 1.2em; overflow-wrap: anywhere; }
/* report_table.js narrows a column to the longest word of its header and cells before it lets a table scroll;
   a table that only fits that way (it marks it) draws its share bars half as long. */
.report-table--tight .share-bar { width: 36px; }
.notes-list li { margin: 0 0 4px; }
.report-table .short { white-space: nowrap; }
/* 6.19.0: the meaning of the words a reader new to Illumio meets */
.terms { margin: 0; display: grid; grid-template-columns: minmax(7em, max-content) minmax(0, 1fr);
  gap: 4px 14px; overflow-wrap: anywhere; }
.terms dt { font-weight: 600; }
.terms dd { margin: 0; }
.terms > div { display: contents; }
.terms > div > :is(dt, dd) { break-inside: avoid; }

/* stage 3a print */
@media print {
  /* The cover, the first page and the findings run on: nothing here starts a page of its own. A heading stays
     with what it heads; a card, a number and a thing to do are never split. */
  .cover { min-height: 0; padding-top: 0; margin-bottom: var(--space-6); break-after: auto; }
  .toc { break-after: auto; margin-bottom: var(--space-6); }
  /* A built report is a few pages on paper: no contents list, tighter gaps (a custom report keeps the shell's). */
  body[data-compact] .toc { display: none; }
  body[data-compact] .cover { margin-bottom: var(--space-3); padding-bottom: 0; }
  body[data-compact] :is(.first-page, .findings, .other-kpis) { margin-bottom: var(--space-4); }
  body[data-compact] .top-actions { margin-top: var(--space-4); }
  body[data-compact] .top-action { padding: 6px 12px; }
  body[data-compact] .finding-lines li { padding: 3px 0; }
  body[data-compact] .chapter { margin: 0 0 var(--space-3); padding-top: 0; padding-bottom: 0; }
  body[data-compact] .chapter-head { margin-bottom: var(--space-2); padding-bottom: var(--space-1); }
  body[data-compact] .chapter-head h2 { margin: var(--space-3) 0 0; }
  body[data-compact] .chapter .section-intro { margin-bottom: var(--space-2); }
  body[data-compact] .chapter h3 { margin: var(--space-4) 0 var(--space-2); }
  body[data-compact] .table-pair { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 var(--space-6); }
  body[data-compact] .report-table :is(td, th) { padding-top: 2px; padding-bottom: 2px; }
  body[data-compact] p.note { margin: var(--space-1) 0; }
  body[data-compact] .finding { padding: 8px 12px; margin-bottom: 6px; }
  body[data-compact] .finding h3 { margin-bottom: 4px; }
  body[data-compact] .finding dl { gap: 2px 12px; }
  /* the weekly overview is two pages: its closing part is its few lines, without a heading each */
  body[data-short] .part-title, body[data-short] #terms > .chapter-head, body[data-short] #notes > .chapter-head,
  body[data-short] .section-intro + .subtable-label { display: none; }
  body[data-short] .cover h1 { font-size: 18pt; }
  body[data-short] .cover-meta { margin-top: var(--space-2); }
  body[data-short] :is(#terms, #notes) { border-left: 0; padding-left: 0; margin: 0; font-size: var(--fs-mini); }
  .chapter { break-before: auto; }
  /* A heading with less room than itself and a few lines goes to the next page: "break-after: avoid" does nothing for
     what comes first in its box, and left headings alone at the foot of a page. The empty box asks for the room and
     takes none. */
  .part-title { break-inside: avoid; }
  /* the tables that explain the report have few rows of many lines: whole, each took a page of its own */
  body[data-compact] #how .report-table-panel { break-inside: auto; }
  body:not([data-short]) .chapter::before, .part-title::after { content: ""; display: block; break-inside: avoid; height: 130px;
    margin-bottom: -130px; }
  /* A chapter that opens with a chart or a short table, which are never split, asks for its room too (_room): its
     title and introduction were left at the foot of the page before (6.30.0). */
__ROOMS__
  .other-kpis { break-inside: avoid; }
  .chapter p.leads { break-after: avoid; }
  /* how many rows paper left out is said on the page of the rows */
  .note[data-role="print-capped"] { break-before: avoid; }
  body[data-compact] .report-table-panel:has(+ .note[data-role="print-capped"]) { margin-bottom: var(--space-1); }
  .part-title::after { height: 190px; margin-bottom: -190px; }
  .finding { break-inside: avoid; }
  /* What stands between a table's title and its rows (the builder's "only the top N", a sentence said once for a
     column) stays with the rows, as the title stays with it: a table that moved whole to the next page left its
     title and that note at the foot of the page before. */
  .note-warn, .note[data-role="said-once"] { break-after: avoid; }
  /* A table of nine columns or more is printed on a landscape page (report_shell.css: page: wide, on its panel). A
     change of page kind is a page break that nothing cancels — "break-after: avoid" on the title does not — so the
     title, and the notes between it and the rows, were left at the foot of the portrait page before, every time.
     The table's whole block is of the landscape page instead: title, notes, rows, and what is said under them.
     When that block is the first thing of its section, so are the section's title, intro and link. */
  .table-landscape { page: wide; }
  .chapter:has(> .chapter-head + .table-landscape, > .chapter-head + .section-intro + .table-landscape,
               > .chapter-head + .section-link + .table-landscape,
               > .chapter-head + .section-intro + .section-link + .table-landscape)
    > :is(.chapter-head, .section-intro, .section-link) { page: wide; }
  /* such a chapter starts a page anyway: the box asking for room would be a portrait page of its own, blank */
  .chapter.chapter:has(> .chapter-head + .table-landscape, > .chapter-head + .section-intro + .table-landscape,
               > .chapter-head + .section-link + .table-landscape,
               > .chapter-head + .section-intro + .section-link + .table-landscape)::before { display: none; }
  .lead-value { font-size: 20pt; }
  /* A4's printable width is 695px: four share columns at their screen width (135px each, the number and a 72px
     bar that do not wrap) pushed the readiness scores table 100px past the paper's edge. */
  .share-bar { width: 36px; }
  .report-table td.share .share-num { min-width: 3em; margin-right: 4px; }
  /* Paper lists a table's first rows in the report's own order: a table sorted on screen keeps its rows as the
     report listed them (report_table.js sortTable shows a sorted copy beside them), and those are what is printed. */
  table[data-print-cap] tbody tr:nth-child(n+__AFTER_CAP__) { display: none; }
  tbody[data-role="sorted"] { display: none; }
  /* A header's button is not printed: its words are (the column's name), its mark is not. */
  .th-sort { display: contents; }
  .th-sort::before { content: none; }
}
/* A table sorted on screen shows the sorted copy of its rows, not the rows as listed. */
@media screen { table[data-sorted] > tbody:not([data-role="sorted"]) { display: none; } }
"""
# that palette by name, for a medium that reads no CSS variable (render_email draws the report's share bars with it)
CONSOLE_PALETTE: dict[str, str] = dict(re.findall(r"--([a-z0-9-]+):\s*(#[0-9A-Fa-f]{6})", _CSS.split(":root", 1)[1].split("}", 1)[0]))

# The room a chapter's title may ask for, in steps (px): a rule each, as a report page carries no inline style.
ROOMS = tuple(range(140, 561, 20))
EXTRA_CSS = _CSS.replace("__AFTER_CAP__", str(PRINT_ROW_CAP + 1)).replace("__ROOMS__", "\n".join(
    f'  body:not([data-short]) .chapter[data-room="{px}"]::before {{ height: {px}px; margin-bottom: -{px}px; }}' for px in ROOMS))
LONG_TABLE_ROWS = 15


@cache
def asset(name: str) -> str:
    return resources.files("illumio_ops.services.reports").joinpath("assets", name).read_text(encoding="utf-8")


def _esc(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def tr(lang: Language, msg: str, /, **params: object) -> str:
    return translate(lang, msg, {k: str(v) for k, v in params.items()})


def fmt_number(value: float) -> str:
    return f"{value:,}" if isinstance(value, int) else f"{value:,.1f}"


def fmt_time(value: str, tz: tzinfo | None) -> str:
    """A stored UTC ISO time in the display zone; anything unparsable is shown as given."""
    try:
        return datetime.fromisoformat(value).astimezone(tz).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return value


def cell_text(col: Column, value: Cell, tz: tzinfo | None) -> str:
    if value is None:
        return ""
    if col.kind == "time" and isinstance(value, str):
        return fmt_time(value, tz)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return fmt_number(value)
    return str(value)


def _kpi_delta(k: Kpi) -> tuple[int, str] | None:
    """(-1, 0 or 1, the size of the change as it is printed), or None without both values. A change that prints as
    0 (two percentages 0.04 apart) is no change: the sentence never says "up 0.0"."""
    if k.value is None or k.previous is None:
        return None
    delta = k.value - k.previous
    amount = fmt_number(abs(delta))
    if delta == 0 or float(amount.replace(",", "")) == 0:
        return 0, amount
    return (1 if delta > 0 else -1), amount


def kpi_trend(k: Kpi, lang: Language) -> str:
    """'Up 2,823 from the previous period', 'Down 2.5 percentage points …' or 'Unchanged …'; nothing without a
    previous period (the data notes say once that the report has none to compare with — finish.py — never a change
    from nothing). The one sentence the HTML, the XLSX and the email all print."""
    change = _kpi_delta(k)
    if change is None:
        return ""
    sign, amount = change
    if sign == 0:
        return tr(lang, "rpt_kpi_flat")
    if k.unit == "percent":
        amount = tr(lang, "rpt_kpi_points", n=amount)
    return tr(lang, "rpt_kpi_more" if sign > 0 else "rpt_kpi_fewer", amount=amount)


def _kpi_value(k: Kpi, lang: Language) -> str:
    if k.value is None:
        return tr(lang, "rpt_kpi_no_value")
    return fmt_number(k.value) + ("%" if k.unit == "percent" else "")


def _kpi(k: Kpi, lang: Language) -> str:
    """One of the other numbers: a small cell with its note inside."""
    note = f'<div class="kpi-note">{_esc(k.note)}</div>' if k.note else ""
    trend = kpi_trend(k, lang)
    return (f'<div class="kpi" data-kpi="{_esc(k.key)}"><div class="kpi-label">{_esc(k.label)}</div>'
            f'<div class="kpi-value">{_esc(_kpi_value(k, lang))}</div>{note}'
            + (f'<div class="kpi-trend">{_esc(trend)}</div>' if trend else "") + "</div>")


# What a lead number counts, in a line under its name (6.19.0, A3): fixed by how the number is computed.
_MEANING_KEYS: dict[tuple[ReportType, str], str] = {
    (ReportType.WEEKLY_OVERVIEW, "critical_high_findings"): "rpt_kpi_meaning_wk_findings",
    (ReportType.WEEKLY_OVERVIEW, "vens_not_online"): "rpt_kpi_meaning_wk_vens",
    (ReportType.WEEKLY_OVERVIEW, "pb_connections"): "rpt_kpi_meaning_wk_pb",
    (ReportType.SECURITY_RISK, "maturity"): "rpt_kpi_meaning_sec_maturity",
    (ReportType.SECURITY_RISK, "enforced_hosts_pct"): "rpt_kpi_meaning_sec_enforced",
    (ReportType.SECURITY_RISK, "pb_connections"): "rpt_kpi_meaning_wk_pb",
    (ReportType.TRAFFIC, "critical_high_findings"): "rpt_kpi_meaning_tr_findings",
    (ReportType.TRAFFIC, "connections"): "rpt_kpi_meaning_tr_connections",
    (ReportType.TRAFFIC, "pb_connections"): "rpt_kpi_meaning_wk_pb",
    (ReportType.TRAFFIC, "flows"): "rpt_kpi_meaning_tr_flows",
    (ReportType.TRAFFIC, "sources"): "rpt_kpi_meaning_tr_sources",
    (ReportType.TRAFFIC, "destinations"): "rpt_kpi_meaning_tr_destinations",
    (ReportType.LATERAL_POSTURE, "assets_reachable"): "rpt_kpi_meaning_lat_assets",
    (ReportType.LATERAL_POSTURE, "pivots"): "rpt_kpi_meaning_lat_pivots",
    (ReportType.LATERAL_POSTURE, "new_detections"): "rpt_kpi_meaning_lat_detections",
    (ReportType.LATERAL_POSTURE, "cross_env"): "rpt_kpi_meaning_lat_cross_env",
    (ReportType.NEW_CONNECTIONS, "new"): "rpt_kpi_meaning_new_connections_new",
    (ReportType.NEW_CONNECTIONS, "admin"): "rpt_kpi_meaning_new_connections_admin",
    (ReportType.NEW_CONNECTIONS, "unm_admin_sources"): "rpt_kpi_meaning_new_unm_admin",
}


def _lead_kpi(k: Kpi, lang: Language, rt: ReportType) -> str:
    """One of the lead numbers: name, what it counts, value, the change from the previous period (not written without
    one: 6.6.0, a "no previous period" under every number was noise), which way is better (not written for a neutral
    number). Its note is under the row, so the cells stay level."""
    change = _kpi_delta(k)
    lines = ""
    if change is not None:
        better = {"higher": 1, "lower": -1}.get(k.better, 0) * change[0]
        trend = "better" if better > 0 else "worse" if better < 0 else "same"
        lines += (f'<div class="lead-change" data-role="kpi-change" data-trend="{trend}">'
                  f"{_esc(kpi_trend(k, lang))}</div>")
    if k.better in BETTER_KEYS:
        lines += f'<div class="lead-better" data-role="kpi-better">{_esc(tr(lang, BETTER_KEYS[k.better]))}</div>'
    meaning = _MEANING_KEYS.get((rt, k.key))
    means = (f'<div class="lead-meaning" data-role="kpi-meaning">{_esc(tr(lang, meaning))}</div>' if meaning else "")
    return (f'<div class="lead-kpi" data-role="lead-kpi" data-kpi="{_esc(k.key)}">'
            f'<div class="lead-label" data-role="kpi-label">{_esc(k.label)}</div>{means}'
            f'<div class="lead-value" data-role="kpi-value">{_esc(_kpi_value(k, lang))}</div>{lines}</div>')


def _share_cell(col: Column, value: Cell, tz: tzinfo | None, attrs: str = "") -> str:
    """A share as its number and a bar of that length (a <progress>, so no inline style)."""
    text = cell_text(col, value, tz)
    m = _SHARE.match(text)
    if not m:
        return f"<td{attrs}>{_esc(text)}</td>"
    return (f'<td class="share"{attrs}><span class="share-num">{_esc(text)}</span>'
            f'<progress class="share-bar" max="100" value="{float(m.group(1)):g}" aria-hidden="true"></progress></td>')


# A run of this many printable ASCII characters without a space (a generated process name, a hash, an event type, a
# long path) may break: a table cell wraps only where the text lets it, and a column is never narrower than its
# longest unbroken run, so one such run held the detection list 111 px wider than an A4 page (lab .106, 6.19.6
# preview: zoom_cm_f588…_.exe, 102 characters). The break falls after the run's own separators (system_<wbr>task.<wbr>
# agent_<wbr>offline_<wbr>check), and a piece longer than BREAK_EVERY without one is cut every BREAK_EVERY characters.
# <wbr> changes neither the text read nor copied, and a line breaks there only when the column is too narrow.
_LONG_RUN = re.compile(r"[!-~]{30,}")
_AFTER_SEPARATOR = re.compile(r"(?<=[._/:@+=,;|\\-])")
BREAK_EVERY = 16


def _cut(piece: str) -> list[str]:
    """piece in BREAK_EVERY characters; a last character alone stays with the one before (f588…vzo4_, not _)."""
    at = list(range(BREAK_EVERY, len(piece), BREAK_EVERY))
    if at and len(piece) - at[-1] < 2:
        at.pop()
    return [piece[i:j] for i, j in zip([0, *at], [*at, len(piece)], strict=True)]


def _breakable(text: str) -> str:
    """text escaped, with <wbr> inside every run _LONG_RUN matches."""
    out, at = [], 0
    for m in _LONG_RUN.finditer(text):
        pieces = [c for p in _AFTER_SEPARATOR.split(m.group()) if p for c in _cut(p)]
        out += [_esc(text[at:m.start()]), "<wbr>".join(_esc(p) for p in pieces)]
        at = m.end()
    return "".join(out) + _esc(text[at:])


SHORT_CELL = 5  # characters: a word this short is never broken (a squeezed column printed "嚴重" one character a line)


def _whole(text: object) -> str:
    return " short" if isinstance(text, str) and len(text) <= SHORT_CELL else ""


def _td_class(numeric: bool, value: Cell) -> str:
    names = ("num" if numeric else "") + _whole(value)
    return f' class="{names.strip()}"' if names else ""


def _cell(col: Column, value: Cell, tz: tzinfo | None, lang: Language) -> str:
    text = cell_text(col, value, tz)
    if len(text) > CELL_SOFT_MAX:
        cut = _breakable(text[:CELL_SOFT_MAX])
        return f'{cut}<span class="note">{_esc(tr(lang, "rpt_cell_cut", n=len(text)))}</span>'
    return _breakable(text)


_XLSX_BESIDE: ContextVar[bool] = ContextVar("xlsx_beside", default=True)  # for the length of one render_html call
_SHARE = re.compile(r"^(\d{1,3}(?:\.\d+)?)%$")
SAME_ON_EVERY_ROW = frozenset({"action"})  # columns said once above the table when every row says the same


NO_VALUE = frozenset({"", "—"})  # a cell that holds nothing: sorted last, whichever way the column is sorted
# A number as a builder writes it into a text cell: thousands separators, a percent sign or a short unit after it.
_NUMBER_TEXT = re.compile(r"^(-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?) ?(%|[A-Za-z]{1,5})?$")
_BYTE_UNITS = {"B": 1, "KB": 10**3, "MB": 10**6, "GB": 10**9, "TB": 10**12,
               "KiB": 2**10, "MiB": 2**20, "GiB": 2**30, "TiB": 2**40}


def _sort_values(col: Column, cells: list[Cell]) -> list[str] | None:
    """What a column sorts by on screen (report_table.js reads it from data-sort, never from the printed text).
    A column of numbers or of times: one number per row — the cell's own value, a time as seconds, a number written
    as text ("12.5%", "1,204", "20 MB") as that number, sizes in different units in bytes — and "" for a cell
    without a value. None: the column sorts by its text (a cell that is neither, or numbers in units that do not
    compare)."""
    found: list[tuple[float, str] | None] = []
    for value in cells:
        if value is None or (isinstance(value, str) and value.strip() in NO_VALUE):
            found.append(None)
        elif isinstance(value, bool):
            return None
        elif isinstance(value, (int, float)):
            found.append((value, ""))
        elif col.kind == "time":
            try:
                found.append((datetime.fromisoformat(value).timestamp(), ""))
            except ValueError:
                return None
        elif m := _NUMBER_TEXT.match(value.strip()):
            found.append((float(m.group(1).replace(",", "")), m.group(2) or ""))
        else:
            return None
    units = {x[1] for x in found if x is not None}
    if not units:
        return None  # no cell holds a value: nothing to sort by
    if len(units) > 1 and not units <= _BYTE_UNITS.keys():
        return None
    scale = _BYTE_UNITS if len(units) > 1 else {}
    return ["" if x is None else repr(x[0] * scale.get(x[1], 1)) for x in found]  # repr: every digit (a time is 10)


def _share_columns(t: TableBlock, tz: tzinfo | None) -> set[int]:
    """Columns whose every filled cell is a share between 0% and 100%: drawn with a bar beside the number."""
    out = set()
    for i, c in enumerate(t.columns):
        cells = [cell_text(c, r[i], tz) for r in t.rows]
        filled = [x for x in cells if x not in ("", "—")]
        if filled and all((m := _SHARE.match(x)) and float(m.group(1)) <= 100 for x in filled):
            out.add(i)
    return out


def _said_once(t: TableBlock, tz: tzinfo | None) -> dict[int, str]:
    """Column -> its text, for the SAME_ON_EVERY_ROW columns that repeat one sentence on every row (two rows or
    more): the HTML says it once above the table. The XLSX keeps the column."""
    if len(t.rows) < 2 or len(t.columns) < 3:
        return {}
    out = {}
    for i, c in enumerate(t.columns):
        if c.key in SAME_ON_EVERY_ROW:
            texts = {cell_text(c, r[i], tz) for r in t.rows}
            if len(texts) == 1 and next(iter(texts)).strip():
                out[i] = next(iter(texts))
    return out


def _table(t: TableBlock, sheet: str, tz: tzinfo | None, lang: Language, *, base: str | None = None,
           print_cap: bool = True) -> str:
    """base: the console's address, for the host links (None: the names are text). print_cap: paper lists the
    first PRINT_ROW_CAP rows (False for the tables that explain the report: they are printed whole)."""
    head = f'<h3 class="subtable-label">{_esc(t.title)}</h3>'
    limit = f'<p class="note note-warn">{_esc(t.limit_note)}</p>' if t.limit_note else ""
    if not t.rows:
        return (head + limit + '<div class="report-table-panel report-table-panel--empty" data-empty="true">'
                f'<span class="empty-text">{_esc(t.empty_text)}</span></div>')
    beside = _XLSX_BESIDE.get()
    own = _own_rows(t)
    meant = len(t.rows) if own is None or beside else min(own, len(t.rows))  # the rows this page is to hold
    shown = t.rows[:HTML_ROW_CAP if own is None else min(HTML_ROW_CAP, own)]
    if not shown:  # every row is in the XLSX only (the builder's sentence and where to find them), or summarized
        if not beside:
            return head + limit + f'<p class="note" data-role="rows-summarized">{_esc(t.html_note or "")}</p>'
        return (head + limit + f'<p class="note" data-role="xlsx-only">{_esc(t.html_note or "")} '
                f'{_esc(tr(lang, "rpt_rows_in_sheet", total=f"{len(t.rows):,}", sheet=sheet))}</p>')
    once = _said_once(t, tz)
    if once:  # the sentence every row repeats, said once; the column is left out of the HTML table
        head += "".join(f'<p class="note" data-role="said-once"><strong>{_esc(t.columns[i].label)}</strong> '
                        f"{_esc(text)}</p>" for i, text in once.items())
        keep = [i for i in range(len(t.columns)) if i not in once]
        t = t.model_copy(update={"columns": tuple(t.columns[i] for i in keep),
                                 "rows": tuple(tuple(r[i] for i in keep) for r in t.rows)})
        shown = t.rows[:len(shown)]
    shares = _share_columns(t, tz)
    wide = len(t.columns) >= WIDE_COLUMNS
    panel = ("report-table-panel" + (" report-table-panel--wide report-table-panel--landscape" if wide else "")
             + (" report-table-panel--long" if len(shown) > LONG_TABLE_ROWS else ""))
    numeric = {i for i, c in enumerate(t.columns) if c.kind == "number"}
    cols = "".join("<col>" for _ in t.columns)
    # A table of two rows and two columns or more sorts by its headers on screen (report_table.js): each header is a
    # button. Every row is one record — no builder writes a total row or a row that spans others — so any row may
    # take any place. A one-column table has no room kept for the mark of the sort (report_shell.css) and is left.
    sortable = len(t.columns) >= 2 and len(shown) >= 2
    by = [_sort_values(c, [r[i] for r in shown]) if sortable else None for i, c in enumerate(t.columns)]
    hint = _esc(tr(lang, "rpt_sort_hint"))

    def th(i: int, c: Column) -> str:
        label = f'<span class="th-label{_whole(c.label)}">{_esc(c.label)}</span>'
        if not sortable:
            return f'<th scope="col"{" class=\"num\"" if i in numeric else ""}>{label}</th>'
        return (f'<th scope="col"{" class=\"num\"" if i in numeric else ""} aria-sort="none"'
                f' data-sort-type="{"text" if by[i] is None else "number"}">'
                f'<button type="button" class="th-sort" title="{hint}">{label}'
                '<span class="sort-indicator" aria-hidden="true"></span></button></th>')

    def sort_attr(i: int, n: int, value: Cell) -> str:
        """data-sort: the number a cell sorts by, or "" for a cell without a value (in a column of text too)."""
        values = by[i]
        if not sortable:
            return ""
        if values is not None:
            return f' data-sort="{_esc(values[n])}"'
        return ' data-sort=""' if value is None or (isinstance(value, str) and value.strip() in NO_VALUE) else ""

    ths = "".join(th(i, c) for i, c in enumerate(t.columns))

    def linked(c: Column, n: int, inner: str) -> str:
        # by the column's key and the row's place in `rows`: columns were dropped above, rows never reordered here
        # (sorting on screen moves copies of whole rows, each with its links)
        keys = t.host_keys.get(c.key, ())
        url = host_url(base, keys[n] if n < len(keys) else None, t.host_section)
        return inner if url is None else f'<a data-role="host-link" href="{_esc(url)}">{inner}</a>'

    body = "".join(
        f'<tr data-row="{n}">' + "".join(
            (_share_cell(c, row[i], tz, sort_attr(i, n, row[i])) if i in shares else
             f'<td{_td_class(i in numeric, row[i])}{sort_attr(i, n, row[i])}>'
             f'{linked(c, n, _cell(c, row[i], tz, lang))}</td>')
            for i, c in enumerate(t.columns)) + "</tr>"
        for n, row in enumerate(shown))
    cap = ""
    if len(t.rows) > len(shown):
        said = f"{t.html_note} " if t.html_note and own is not None else ""
        # the builder's sentence says which rows these are and of how many: only where the rest is follows it
        words = (tr(lang, "rpt_rows_whole_in_sheet", sheet=sheet) if beside and said and t.html_rows_always
                 else tr(lang, "rpt_rows_capped", shown=f"{len(shown):,}", total=f"{len(t.rows):,}", sheet=sheet) if beside
                 else tr(lang, "rpt_rows_capped_no_xlsx", shown=f"{len(shown):,}", total=f"{meant:,}") if len(shown) < meant
                 else "")
        # sorting orders the rows the page holds, not the ones left out: said on screen (paper cannot be sorted)
        sorts = (f'<span class="screen-only" data-role="sort-capped"> {_esc(tr(lang, "rpt_sort_capped", shown=len(shown)))}'
                 "</span>" if sortable else "")
        cap = f'<p class="note">{_esc((said + words).strip())}{sorts}</p>'
    on_paper = ""
    if print_cap and len(shown) > PRINT_ROW_CAP:  # paper only: the first rows, how many there are and where
        words = (tr(lang, "rpt_print_capped", cap=PRINT_ROW_CAP, total=f"{len(t.rows):,}", sheet=sheet) if beside
                 else tr(lang, "rpt_print_capped_no_xlsx", cap=PRINT_ROW_CAP, shown=f"{len(shown):,}", total=f"{meant:,}"))
        on_paper = f'<p class="note print-only" data-role="print-capped">{_esc(words)}</p>'
    table = (f'<div class="{panel}"><div class="report-table-wrap"><table class="report-table'
             f'{" report-table--interactive" if len(t.columns) >= 2 else ""}" data-column-count="{len(t.columns)}"'
             f'{f" data-print-cap=\"{PRINT_ROW_CAP}\"" if on_paper else ""}>'
             f"<colgroup>{cols}</colgroup><thead><tr>{ths}</tr></thead><tbody>{body}</tbody></table></div></div>")
    block = head + limit + table + on_paper + cap
    # one block for a table printed on a landscape page: its title and notes are printed on that page with it
    return f'<div class="table-landscape">{block}</div>' if wide else block


def _bars(b: BarBlock, lang: Language) -> str:
    head = f'<h3 class="subtable-label">{_esc(b.title)}</h3>'
    if not b.points or all(v is None for _, v in b.points):
        return head + f'<p class="note">{_esc(b.empty_text)}</p>'
    points = b.points[-BAR_POINT_CAP:]
    note = (f'<p class="note">{_esc(tr(lang, "rpt_bars_capped", n=BAR_POINT_CAP))}</p>'
            if len(b.points) > BAR_POINT_CAP else "")
    return head + bar_svg(points) + note


def share_pct(n: int, whole: int) -> str:
    """A part's share for a chart's legend, in whole percent; one that is there but under 1%, or not everything but
    over 99%, is said so rather than as 0% or 100%."""
    p = 100 * n / whole if whole else 0.0
    return "<1%" if 0 < p < 1 else ">99%" if 99 < p < 100 else f"{p:.0f}%"


def _number(v: float) -> str:
    return f"{v:,}" if isinstance(v, int) else f"{v:,.0f}"


def _share(b: ShareBlock, uid: str) -> str:
    head = f'<h3 class="subtable-label">{_esc(b.title)}</h3>'
    whole = sum(p.value for p in b.parts)
    if not whole:
        return head + f'<p class="note">{_esc(b.empty_text)}</p>'
    legend = "".join(
        f'<li>{swatch_svg(p.tone, uid=f"{uid}-k{i}")}<span class="chart-share-label">{_esc(p.label)}</span>'
        f'<span class="chart-share-n">{p.value:,}</span><span class="chart-share-pct">{_esc(share_pct(p.value, whole))}</span></li>'
        for i, p in enumerate(b.parts))
    return (f'<figure class="report-share">{head}{share_svg([(p.label, p.value, p.tone) for p in b.parts], uid=uid)}'
            f'<ul class="chart-share-legend">{legend}</ul></figure>')


def _rank(b: RankBlock, uid: str) -> str:
    head = f'<h3 class="subtable-label">{_esc(b.title)}</h3>'
    if not b.rows:
        return head + f'<p class="note">{_esc(b.empty_text)}</p>'
    scale = b.scale_max if b.scale_max is not None else max(v for _, v in b.rows)
    rows = "".join(f'<div class="rank-row"><span class="rank-label">{_esc(label)}</span>'
                   f'{rank_bar_svg(v, scale, tone=b.tones[i] if b.tones else None, uid=f"{uid}-r{i}")}'
                   f'<span class="rank-value">{_number(v)}</span></div>' for i, (label, v) in enumerate(b.rows))
    note = f'<p class="note">{_esc(b.limit_note)}</p>' if b.limit_note else ""
    return f'<figure class="report-rank">{head}<div class="rank-rows">{rows}</div>{note}</figure>'


NARROW_COLUMNS = 3  # a table this narrow takes half the page at most


def _narrow(block: object) -> bool:
    return isinstance(block, TableBlock) and bool(block.rows) and len(block.columns) <= NARROW_COLUMNS


def _section_body(s: Section, names: dict[int, str], tz: tzinfo | None, lang: Language, *,
                  base: str | None = None, print_cap: bool = True) -> str:
    def one(t: TableBlock) -> str:
        return _table(t, names[id(t)], tz, lang, base=base, print_cap=print_cap)

    parts = [f'<p class="section-intro">{_esc(s.intro)}</p>'] if s.intro else []
    if s.workbench_link:
        parts.append(f'<p class="section-link"><a href="{_esc(s.workbench_link)}">{_esc(tr(lang, "rpt_open_in_workbench"))}</a></p>')
    blocks = [b for b in s.blocks if not (isinstance(b, TableBlock) and b.xlsx_only)]
    i = 0
    while i < len(blocks):
        block = blocks[i]
        nxt = blocks[i + 1] if i + 1 < len(blocks) else None
        if _narrow(block) and _narrow(nxt):  # two narrow tables share a row (one column when the page is narrow)
            assert isinstance(block, TableBlock) and isinstance(nxt, TableBlock)
            parts.append('<div class="table-pair">'
                         f"<div>{one(block)}</div><div>{one(nxt)}</div></div>")
            i += 2
            continue
        i += 1
        if isinstance(block, ShareBlock) and isinstance(nxt, ShareBlock):  # two bars share a row, as narrow tables do
            parts.append(f'<div class="table-pair"><div>{_share(block, f"chart-{s.id}-{i}")}</div>'
                         f'<div>{_share(nxt, f"chart-{s.id}-{i + 1}")}</div></div>')
            i += 1
        elif isinstance(block, TableBlock):
            parts.append(one(block))
        elif isinstance(block, BarBlock):
            parts.append(_bars(block, lang))
        elif isinstance(block, ShareBlock):
            parts.append(_share(block, f"chart-{s.id}-{i}"))
        elif isinstance(block, RankBlock):
            parts.append(_rank(block, f"chart-{s.id}-{i}"))
        elif isinstance(block, TextBlock):
            leads = ' class="leads"' if block.leads else ""
            parts.extend(f"<p{leads}>{_esc(p)}</p>" for p in block.paragraphs)
        else:  # a block kind added to the model and not here would be left out of the report without a word
            raise TypeError(f"no HTML for a {type(block).__name__}")
    return "".join(parts)


_PAPER_WIDTH = 690  # px, A4 inside its margins


def _width(text: str) -> float:
    """A printed text's width, near enough (8pt type: a Chinese character is as wide as two others)."""
    return sum(10.7 if east_asian_width(c) in "WF" else 5.6 for c in text)


def _lines(text: str, width: float) -> int:
    return max(1, math.ceil(_width(text) / max(width, 1)))


def _own_rows(t: TableBlock) -> int | None:
    """How many rows the page itself lists of a table that names a number of them (None: all): 6.20.1, an HTML-only
    security risk report printed 200 ransomware service rows of contribution 0.0."""
    return t.html_rows if _XLSX_BESIDE.get() or t.html_rows_always else None


def _table_height(t: TableBlock, width: float) -> int:
    """A table on paper: its header, its rows there, and what is said above them. A column is as wide as its longest
    text, and a table too wide for the page narrows its columns alike."""
    rows = [[str(v) for v in row] for row in t.rows[:_own_rows(t)][:PRINT_ROW_CAP]]
    longest = [max(_width(v) for v in column) + 12 for column in zip(*rows, [c.label for c in t.columns], strict=True)]
    narrowed = min(1.0, width / sum(longest))
    columns = [w * narrowed - 12 for w in longest]
    heights = (max(_lines(v, w) for v, w in zip(row, columns, strict=True)) for row in ([c.label for c in t.columns], *rows))
    return (15 * _lines(t.limit_note, width) + 20 if t.limit_note else 0) + sum(15 * n + 5 for n in heights)


def _room_step(px: int) -> str:
    """The next step up; more than the last is left to break where it does."""
    return f' data-room="{next((r for r in ROOMS if r >= px), ROOMS[-1])}"'


def _room(s: Section) -> str:
    """The room a chapter's title asks for on paper when what follows it is a chart or a table (or two side by side):
    the introduction, the block's title and what stays with it, estimated. Any other chapter keeps the usual room."""
    shown = [b for b in s.blocks if not (isinstance(b, TableBlock) and b.xlsx_only)]
    if not shown or isinstance(shown[0], TextBlock) or isinstance(shown[0], TableBlock) and not shown[0].rows:
        return ""
    intro = (15 * _lines(s.intro, _PAPER_WIDTH) if s.intro else 0) + (20 if s.workbench_link else 0)
    if not isinstance(shown[0], TableBlock):  # a bar with its legend; a ranking, a row each
        px = 180 + intro + (22 * len(shown[0].rows) if isinstance(shown[0], RankBlock) else 0)
        return _room_step(px)
    pair = len(shown) > 1 and _narrow(shown[0]) and _narrow(shown[1])
    tables = [b for b in shown[:2 if pair else 1] if isinstance(b, TableBlock)]
    width = _PAPER_WIDTH / len(tables)
    px = max(130, 85 + intro + max(_table_height(t, width) for t in tables))  # 85: the chapter's title and the table's
    return _room_step(px)


def _chips(techniques: tuple[tuple[str, str], ...]) -> str:
    """MITRE ATT&CK technique ids under a finding's title, the official name on hover; not links (a report makes no
    external request, and its reader may be offline)."""
    if not techniques:
        return ""
    return '<div class="mitre-chips">' + " ".join(
        f'<span class="mitre-chip" title="{_esc(name)}">{_esc(tid)}</span>' for tid, name in techniques) + "</div>"


def _badge(severity: Severity, lang: Language) -> str:
    return (f'<span class="badge" data-tone="{SEVERITY_TONE.get(severity, "neutral")}">'
            f'{_esc(tr(lang, "severity_" + severity.value))}</span>')


def _no_previous(doc: ReportDocument) -> str:
    """finish.py's data note that no key number has a previous value — "" when the report does not carry it."""
    said = tr(doc.lang, "rpt_quality_no_previous")
    return said if said in doc.data_quality else ""


def compared(doc: ReportDocument) -> str:
    """One sentence of which key numbers got worse and which better since the previous period — every number that
    has a previous value and a better direction, the lead ones and the others, and the ones with no previous value —
    or "" when no number has a better direction. The 6.19.0
    reader test could not tell whether the week was better or worse: the changes were spread over cells, the alerts'
    fall among the other numbers and the Potentially Blocked rise among the lead ones. Only the four types the
    glossary is for (6.19.1)."""
    if doc.report_type not in glossary.GLOSSARY_TYPES:
        return ""
    lang = doc.lang
    worse: list[str] = []
    better: list[str] = []
    same: list[str] = []  # named, not "the others did not get better": that read as the others getting worse (.135)
    uncompared: list[str] = []  # a number with a direction and a value but no previous one: never counted as same
    for k in doc.kpis:
        if k.better not in ("lower", "higher") or k.value is None:
            continue
        change = _kpi_delta(k)
        if change is None:
            uncompared.append(k.label)
            continue
        if change[0] == 0:
            same.append(k.label)
            continue
        trend = kpi_trend(k, lang)
        item = f"{k.label}{trend}" if lang is Language.ZH_TW else f"{k.label} {trend[:1].lower()}{trend[1:]}"
        (better if change[0] * (1 if k.better == "higher" else -1) > 0 else worse).append(item)
    # None of them has a previous value: the data note under the numbers says so when no number has one (finish.py);
    # when a neutral one has (the alert counts, out of the comparison since 6.19.3), this sentence says it, or .135's
    # weekly overview said nothing of the previous period at all (6.19.3 acceptance)
    if not (worse or better or same) and (not uncompared or _no_previous(doc)):
        return ""
    sep = "、" if lang is Language.ZH_TW else "; "
    parts = [(key, names) for key, names in (("rpt_compared_worse_part", worse), ("rpt_compared_better_part", better),
                                             ("rpt_compared_same_part", same), ("rpt_compared_without_part", uncompared))
             if names]
    if not (worse or better) and len(uncompared) >= len(same):
        # mostly nothing to compare and the rest unchanged: that comes first, or the page opens with "unchanged" and
        # the week reads as no change (6.19.1 reader test, .135 security risk)
        parts.reverse()
    end, gap = ("。", "") if lang is Language.ZH_TW else (".", " ")
    return tr(lang, "rpt_compared_head") + gap.join(tr(lang, key, names=sep.join(names)) + end for key, names in parts)


def _verdict(doc: ReportDocument) -> str:
    """Under the cover's sentence, before anything else: what got worse or better since the previous period (the most
    serious finding is the first thing to do, a few lines down). The 6.19.1 reader test read "maturity 47, unchanged" as "risk unchanged" in all three
    runs: the sentence saying four numbers got worse came after the glossary and the numbers."""
    said = compared(doc)
    return f'<div class="verdict" data-role="verdict"><p data-role="compared">{_esc(said)}</p></div>' if said else ""


def _lead(doc: ReportDocument) -> str:
    """The lead numbers in one row, and under it the notes of those that have one, each led by its number's name.
    Nothing when the report has no key number."""
    lang, lead = doc.lang, doc.kpis[:LEAD_KPIS]
    if not lead:
        return ""
    # "No previous period to compare with" stands beside the numbers it is about (6.19.0, E1), not in the data notes;
    # what got worse or better is above them (_verdict)
    none = _no_previous(doc)
    notes = (f'<p data-role="no-previous">{_esc(none)}</p>' if none else "") + "".join(
        f"<p>{_esc(tr(lang, 'rpt_kpi_note_line', name=k.label, note=k.note))}</p>" for k in lead if k.note)
    return (f'<div class="lead-kpis" data-role="lead-kpis" data-count="{len(lead)}">'
            + "".join(_lead_kpi(k, lang, doc.report_type) for k in lead) + "</div>"
            + (f'<div class="lead-notes" data-role="lead-notes">{notes}</div>' if notes else ""))


UNEVALUATED_NAMES = 3  # rules named on the first page when some could not be evaluated


def _unevaluated(doc: ReportDocument) -> tuple[Section, int] | None:
    """The section of rules that were not evaluated (services/reports/findings.py unevaluated_section) and how many
    rules its table lists — 0: the rules did not run at all. None: every rule was evaluated, or the report has none."""
    for s in doc.sections:
        if s.id == UNEVALUATED:
            return s, sum(len(b.rows) for b in s.blocks if isinstance(b, TableBlock))
    return None


@dataclass(frozen=True)
class ToDo:
    """What a report says under "what to do first" — the judgement the HTML's first page, the email and the XLSX
    share, so none of them can say "nothing to do" where another says a rule was not evaluated."""
    top: tuple[TopAction, ...]  # the first things to do (domain/actions.py)
    more: int  # things to do beyond those
    nothing: bool  # no finding, every rule evaluated, and no finding analysis pending: only then "nothing to do"
    held: str  # the sentence saying rules were not evaluated, or did not run, and in which section; "" when all were
    pending: tuple[str, ...]  # analysis names whose missing results may hide findings
    off: tuple[str, ...] = ()  # results the install's mode never produces (lightweight: detections)


def to_do(doc: ReportDocument) -> ToDo | None:
    """None for a custom report: it has no rules, so nothing is said about things to do — not even "nothing"."""
    if doc.report_type is ReportType.CUSTOM:
        return None
    lang = doc.lang
    top, more = top_actions(doc.findings)
    held = _unevaluated(doc)
    words = ""
    if held is not None:
        section, n = held
        # The rules did not run: for want of traffic in the period (the sentence every report had), or for a
        # registered reason the section's empty table gives (finish.NOT_RUN_REASONS) — said here as the table says it.
        said = next((b.empty_text for b in section.blocks if isinstance(b, TableBlock)), "")
        # which rules, by name: "1 rule could not be evaluated" alone read as checked and clean (6.19.1 reader test)
        # at most UNEVALUATED_NAMES of them: the rest are in the section the sentence links to
        names = [str(r[1]) for b in section.blocks if isinstance(b, TableBlock) for r in b.rows]
        listed = ("、" if lang is Language.ZH_TW else "; ").join(names[:UNEVALUATED_NAMES]) + (
            "" if len(names) <= UNEVALUATED_NAMES else " 等" if lang is Language.ZH_TW else "; and others")
        words = (tr(lang, "rpt_actions_unevaluated", n=n, section=section.title, names=listed) if n
                 else tr(lang, "rpt_actions_not_run_why", why=said, section=section.title)
                 if said in {tr(lang, key) for key in NOT_RUN_REASONS}
                 else tr(lang, "rpt_actions_not_run", section=section.title))
    return ToDo(top=top, more=more,
                nothing=not top and held is None and not doc.findings_pending and not doc.findings_off,
                held=words, pending=doc.findings_pending, off=doc.findings_off)


def detection_counts(doc: ReportDocument) -> tuple[int, int] | None:
    """(new, high or critical) detections in lateral posture, for an email with no findings."""
    if doc.report_type is not ReportType.LATERAL_POSTURE:
        return None
    kpis = {k.key: k.value for k in doc.kpis}
    new, high = kpis.get("new_detections"), kpis.get("high_critical_detections")
    return (int(new), int(high)) if isinstance(new, (int, float)) and isinstance(high, (int, float)) else None


def worth_a_look(doc: ReportDocument) -> tuple[Section, int] | None:
    """The new connections report's list of the ones to look at first, when it holds any: a first page without a
    finding points there instead of saying that nothing needs action."""
    if doc.report_type is not ReportType.NEW_CONNECTIONS:
        return None
    section = next((s for s in doc.sections if s.id == "worth"), None)
    listed = next((b.total_rows for b in section.blocks if isinstance(b, TableBlock)), 0) if section is not None else 0
    return (section, listed) if section is not None and listed else None


def status_words(doc: ReportDocument, todo: ToDo) -> str:
    """The email subject's few words when the report has no findings: the first page's judgement (actions_none),
    so that the subject cannot say "nothing to act on" where the report points at detections or a missing result."""
    lang = doc.lang
    if todo.held:
        return tr(lang, "rpt_mail_status_held")
    if todo.pending:
        return tr(lang, "rpt_mail_status_pending")
    if todo.off:
        return tr(lang, "rpt_mail_status_off", what=tr(lang, "rpt_list_sep").join(todo.off))
    counts = detection_counts(doc)
    if counts is not None:
        new, high = counts
        return (tr(lang, "rpt_mail_status_det_high", n=f"{high:,}") if high
                else tr(lang, "rpt_mail_status_det_low", n=f"{new:,}") if new
                else tr(lang, "rpt_mail_status_det_none"))
    look = worth_a_look(doc)
    return tr(lang, "rpt_mail_status_new_look", n=f"{look[1]:,}") if look else tr(lang, "rpt_mail_status_none")


def actions_none(doc: ReportDocument) -> tuple[str, Section | None]:
    """The no-findings sentence and, when it names one, the section it directs the reader to."""
    if doc.findings_pending:
        what = tr(doc.lang, "rpt_list_sep").join(doc.findings_pending)
        notes = Section(id=NOTES, title=tr(doc.lang, "rpt_data_quality_title"))
        return tr(doc.lang, "rpt_actions_pending", what=what, section=notes.title), notes
    if doc.findings_off:
        return tr(doc.lang, "rpt_actions_off", what=tr(doc.lang, "rpt_list_sep").join(doc.findings_off)), None
    counts = detection_counts(doc)
    if counts is not None:
        new, high = counts
        if new == 0:
            return tr(doc.lang, "rpt_det_actions_none"), None
        section = next((s for s in doc.sections if s.id == "detection_list"), None)
        if section is not None:
            # the high sentence counts the high ones, the other one the lower ones (all of them, then)
            key, n = ("rpt_det_actions_high", high) if high > 0 else ("rpt_det_actions_no_high", new)
            return tr(doc.lang, key, n=f"{n:,}", section=section.title), section
    look = worth_a_look(doc)
    if look is not None:
        return tr(doc.lang, "rpt_new_actions_look", n=f"{look[1]:,}", section=look[0].title), look[0]
    return tr(doc.lang, "rpt_findings_none"), None


def todo_sentences(doc: ReportDocument, todo: ToDo) -> list[tuple[str, Section | None, str]]:
    """The sentences under the things to do, in order — (text, the section it names, its role) — that the HTML's first
    page, the XLSX and the email all print: "nothing to act on", or what is missing (a result to come, or one the
    install's mode never produces). The unevaluated rules' sentence (todo.held) is not among them."""
    lang, sep = doc.lang, tr(doc.lang, "rpt_list_sep")
    out: list[tuple[str, Section | None, str]] = []
    if todo.nothing or ((todo.pending or todo.off) and not doc.findings):
        sentence, section = actions_none(doc)
        out.append((sentence, section, "actions-none" if todo.nothing
                    else "actions-pending" if todo.pending else "actions-off"))
        if todo.pending and todo.off:  # actions_none named the result to come: the one never made is said too
            out.append((tr(lang, "rpt_actions_off_more", what=sep.join(todo.off)), None, "actions-off"))
        return out
    if todo.pending:
        out.append((tr(lang, "rpt_actions_pending_more", what=sep.join(todo.pending)), None, "actions-pending"))
    if todo.off:
        out.append((tr(lang, "rpt_actions_off_more", what=sep.join(todo.off)), None, "actions-off"))
    return out


def _action(n: int, a: TopAction, lang: Language) -> str:
    gap = "" if lang is Language.ZH_TW else " "
    focus = f'{gap}<span class="action-focus" data-role="action-focus">{_esc(a.focus)}</span>' if a.focus else ""
    return (f'<li class="top-action" data-role="top-action" id="action-{n}"><span class="action-num">{n}</span>'
            f'<div class="action-body">{_badge(a.severity, lang)}'
            f'<span class="action-short" data-role="action-short">{_esc(a.short)}</span>{focus}</div></li>')


def _top_actions(todo: ToDo, doc: ReportDocument, lang: Language) -> str:
    """The things to do first (the same ones the XLSX and the email name: to_do). A rule that was not evaluated is
    never said as "nothing to do": the block ends by saying so and pointing at that section."""
    parts = []
    if todo.top:
        parts.append(f'<h2>{_esc(tr(lang, "rpt_actions_title", n=len(todo.top)))}</h2><ol>'
                     + "".join(_action(n, a, lang) for n, a in enumerate(todo.top, start=1)) + "</ol>")
        if todo.more:
            parts.append(f'<p data-role="actions-more">{_esc(tr(lang, "rpt_actions_more", n=todo.more))}</p>')
    for sentence, section, role in todo_sentences(doc, todo):
        said = _esc(sentence)
        if section is not None:
            said = said.replace(_esc(section.title),
                                f'<a href="#{_esc(section.id)}">{_esc(section.title)}</a>', 1)
        parts.append(f'<p data-role="{role}">{said}</p>')
    if todo.held:
        parts.append(f'<p data-role="actions-unevaluated"><a href="#{UNEVALUATED}">{_esc(todo.held)}</a></p>')
    return f'<section class="top-actions" data-role="top-actions">{"".join(parts)}</section>'


def _card(i: int, f: Finding, number: int | None, lang: Language) -> str:
    """One finding: what happened (its title heads the card), why it matters, what to do. A part without words is
    left out, never an empty heading. i is the finding's place in doc.findings: the things to do link to it."""
    rows = []
    if f.what:
        rows.append((tr(lang, "rpt_card_what"), _esc(f.what)))
    if f.hosts:
        more = (f'<span data-role="hosts-more">{_esc(tr(lang, "rpt_card_hosts_more", n=f.hosts_more))}</span>'
                if f.hosts_more else "")
        if f.hosts_top:
            more += f'<span data-role="hosts-top">{_esc(tr(lang, "rpt_card_hosts_top"))}</span>'
        rows.append((tr(lang, "rpt_card_hosts"), '<span class="host-chips" data-role="finding-hosts">' + "".join(
            f'<span class="host-chip">{_esc(h)}</span>' for h in f.hosts) + more + "</span>"))
    if f.why:
        rows.append((tr(lang, "rpt_card_why"), _esc(f.why)))
    see = ("" if number is None else
           f'<a href="#action-{number}" data-role="see-action">{_esc(tr(lang, "rpt_card_see_action", n=number))}</a> ')
    if see or f.action:
        rows.append((tr(lang, "rpt_card_do"), see + _esc(f.action)))
    parts = "".join(f"<dt>{_esc(k)}</dt><dd>{v}</dd>" for k, v in rows)
    return (f'<article class="finding" data-role="finding" id="finding-{i + 1}" data-severity="{f.severity.value}">'
            f"<h3>{_badge(f.severity, lang)} {_esc(f.title)}</h3>"
            + (f"<dl>{parts}</dl>" if parts else "") + f"{_chips(f.techniques)}</article>")


_SENTENCE_END = re.compile(r"[。；]|[.;](?=\s)")


def _first_sentence(text: str) -> str:
    """The first sentence of what a finding found, closed as one: the one line a report that does not explain it gives."""
    m = _SENTENCE_END.search(text)
    if m is None:
        return text
    return text[:m.start()] + ("。" if m.group() in "。；" else ".")


def _elsewhere(doc: ReportDocument, found: list[int], numbers: dict[int, int]) -> str:
    """The findings another report explains (Finding.home): the critical and high ones a line each, the others counted
    by severity, and where the rest of every one is. `found` is in order, the most severe first."""
    lang = doc.lang
    serious = [i for i in found if doc.findings[i].severity in (Severity.CRITICAL, Severity.HIGH)]
    lines = []
    for i in serious:
        f = doc.findings[i]
        see = (f' <a href="#action-{numbers[i]}" data-role="see-action">{_esc(tr(lang, "rpt_line_see_action", n=numbers[i]))}</a>'
               if i in numbers else "")
        lines.append(f'<li data-role="finding-line" id="finding-{i + 1}" data-severity="{f.severity.value}">'
                     f'{_badge(f.severity, lang)} <strong>{_esc(f.title)}</strong> {_esc(_first_sentence(f.what))}{see}</li>')
    sep = tr(lang, "rpt_list_sep")
    counted = [(sv, sum(1 for i in found if doc.findings[i].severity is sv)) for sv in reversed(SEVERITY_RANK)]
    rest = sep.join(tr(lang, "rpt_lines_count", severity=tr(lang, "severity_" + sv.value), n=n)
                    for sv, n in counted if n and sv not in (Severity.CRITICAL, Severity.HIGH))
    homes = dict.fromkeys(h for i in found if (h := doc.findings[i].home) is not None)
    reports = sep.join(tr(lang, "rpt_report_ref", report=tr(lang, REPORT_TITLE_KEYS[h])) for h in homes)
    said = [tr(lang, "rpt_lines_more" if serious else "rpt_lines_only", rest=rest)] if rest else []
    said.append(tr(lang, "rpt_lines_where_xlsx" if _XLSX_BESIDE.get() else "rpt_lines_where", reports=reports))
    return ((f'<ul class="finding-lines">{"".join(lines)}</ul>' if lines else "")
            + f'<p class="findings-note" data-role="findings-elsewhere">{_esc("".join(said) if lang is Language.ZH_TW else " ".join(said))}</p>')


def _cards(doc: ReportDocument) -> str:
    """Every finding this report explains as a card, the most severe first (findings of one severity keep the
    builder's order); the ones another report explains as lines (_elsewhere)."""
    if not doc.findings:
        return ""
    numbers = action_number(doc.findings)
    order = sorted(range(len(doc.findings)), key=lambda i: -SEVERITY_RANK.index(doc.findings[i].severity))
    own = [i for i in order if doc.findings[i].home in (None, doc.report_type)]
    others = [i for i in order if i not in own]
    return (f'<section class="findings" data-role="findings">'
            f'<h2>{_esc(tr(doc.lang, "rpt_findings_heading", n=len(order)))}</h2>'
            + (f'<p class="findings-note" data-role="findings-note">{_esc(doc.findings_note)}</p>'
               if doc.findings_note else "")
            + "".join(_card(i, doc.findings[i], numbers.get(i), doc.lang) for i in own)
            + (_elsewhere(doc, others, numbers) if others else "") + "</section>")


def _first_page(doc: ReportDocument) -> str:
    """Under the cover: caveats, the lead numbers, the things to do. A custom report has no rules and no key
    numbers: its first page is the conclusion and the contents."""
    lang = doc.lang
    caveats = ""
    if doc.caveats:
        caveats = (f'<div class="caveats" data-role="caveats"><strong>{_esc(tr(lang, "rpt_caveats_title"))}</strong>'
                   + "".join(f"<p>{_esc(c)}</p>" for c in doc.caveats) + "</div>")
    todo = to_do(doc)
    actions = "" if todo is None else _top_actions(todo, doc, lang)
    lead = _lead(doc)
    # the judgement first, then what to read the numbers with, the numbers, what to do; the words are explained once,
    # in the closing part (6.22.0: the box here said again what that list says)
    inner = _verdict(doc) + caveats + lead + actions
    return f'<section class="first-page" id="summary" data-shell="exec">{inner}</section>' if inner else ""


def _terms(ids: list[str], lang: Language) -> str:
    """The words and their meanings, in the glossary's order. Nothing for no word."""
    if not ids:
        return ""
    rows = "".join(f"<div><dt>{_esc(glossary.name(i, lang))}</dt><dd>{_esc(glossary.meaning(i, lang))}</dd></div>"
                   for i in ids)
    return f'<dl class="terms" data-role="terms">{rows}</dl>'


def _notes(doc: ReportDocument) -> str:
    """The data notes: the first notes_shown, and the others folded under a line that counts them (on paper the line
    says where they are)."""
    beside = _no_previous(doc) if doc.kpis[:LEAD_KPIS] else ""  # less what the first page says beside the numbers
    notes = [q for q in doc.data_quality if q != beside]
    shown, folded = notes[:doc.notes_shown], notes[doc.notes_shown:]

    def items(some: list[str]) -> str:
        return '<ul class="notes-list">' + "".join(f"<li>{_esc(q)}</li>" for q in some) + "</ul>"
    if len(folded) == 1:  # a line counting one note is as long as the note's own
        shown, folded = notes, []
    if not folded:
        return items(shown)
    where = tr(doc.lang, "rpt_notes_print_xlsx" if _XLSX_BESIDE.get() else "rpt_notes_print", n=len(folded))
    return (items(shown) + f'<details class="notes-more screen-only" data-role="notes-more"><summary>'
            f'{_esc(tr(doc.lang, "rpt_notes_more", n=len(folded)))}</summary>{items(folded)}</details>'
            f'<p class="note print-only" data-role="notes-print">{_esc(where)}</p>')


def _left_out(doc: ReportDocument, names: dict[int, str]) -> str:
    """The tables that are in the XLSX only, named once at the end of the chapters."""
    left = [t for _, t in doc.tables() if t.xlsx_only and t.rows]
    if not left:
        return ""
    lang = doc.lang
    said = tr(lang, "rpt_tables_in_xlsx" if _XLSX_BESIDE.get() else "rpt_tables_without_xlsx", n=len(left),
              tables=tr(lang, "rpt_list_sep").join(names[id(t)] if _XLSX_BESIDE.get() else t.title for t in left))
    return f'<p class="note" data-role="tables-left-out">{_esc(said)}</p>'


def _other_kpis(doc: ReportDocument) -> str:
    rest = doc.kpis[LEAD_KPIS:]
    if not rest:
        return ""
    return (f'<section class="other-kpis" data-role="other-kpis"><h2>{_esc(tr(doc.lang, "rpt_other_kpis_title"))}</h2>'
            f'<div class="kpi-strip">{"".join(_kpi(k, doc.lang) for k in rest)}</div></section>')


def _ordered(doc: ReportDocument) -> tuple[list[Section], list[Section]]:
    """(the ordinary sections, the closing part "how to read this report"). The rules that were not evaluated close
    the ordinary ones; the part is the builder's `how`, the data notes, then the sections that hold nothing."""
    printed = [s for s in doc.sections if not s.blocks or not all(isinstance(b, TableBlock) and b.xlsx_only
                                                                  for b in s.blocks)]
    by_id = {s.id: s for s in printed}
    fixed = (HOW, UNEVALUATED, NOTHING)
    ordinary = [s for s in printed if s.id not in fixed] + [by_id[i] for i in (UNEVALUATED,) if i in by_id]
    part = [by_id[HOW]] if HOW in by_id else []
    if doc.data_quality:
        part.append(Section(id=NOTES, title=tr(doc.lang, "rpt_data_quality_title")))
    if NOTHING in by_id:
        part.append(by_id[NOTHING])
    return ordinary, part


def _top(doc: ReportDocument) -> str:
    if not doc.findings:
        return "none"
    return TOP_RULE[max((f.severity for f in doc.findings), key=SEVERITY_RANK.index)]


def render_html(doc: ReportDocument, *, tz: tzinfo | None, xlsx: bool = True) -> str:
    """xlsx: an XLSX of the same report is made beside this page. Without one, a table's html_rows is not applied
    (its rows would be nowhere) and a cut table says only how many rows it shows."""
    token = _XLSX_BESIDE.set(xlsx)
    try:
        return _render(doc, tz)
    finally:
        _XLSX_BESIDE.reset(token)


def _render(doc: ReportDocument, tz: tzinfo | None) -> str:
    lang = doc.lang
    names = {id(t): n for (_, t), n in zip(doc.tables(), sheet_names([t.title for _, t in doc.tables()]),
                                            strict=True)}
    meta = [(tr(lang, "rpt_cover_pce"), doc.pce_label),
            (tr(lang, "rpt_cover_period"), period_text(doc.period_start, doc.period_end, tz)),
            (tr(lang, "rpt_cover_generated"), fmt_time(doc.generated_at.isoformat(), tz))]
    meta_html = "".join(f'<div class="cover-meta-pair"><dt>{_esc(k)}</dt><dd>{_esc(v)}</dd></div>' for k, v in meta)
    link = (f'<p class="cover-kicker"><a href="{_esc(doc.gui_link)}">{_esc(tr(lang, "rpt_open_in_gui"))}</a></p>'
            if doc.gui_link else "")
    sentence = (f'<p class="conclusion" data-role="conclusion">{_esc(doc.conclusion)}</p>' if doc.conclusion else "")
    cover = (f'<header class="cover" data-shell="cover" data-tone="neutral" data-top="{_top(doc)}">'
             f'<p class="cover-eyebrow">illumio-ops・{_esc(doc.title)}</p><h1>{_esc(doc.title)}</h1>{sentence}{link}'
             f'<dl class="cover-meta">{meta_html}</dl></header>')
    ordinary, part = _ordered(doc)
    part_title = tr(lang, "rpt_part_how")
    short = doc.report_type is ReportType.WEEKLY_OVERVIEW
    bodies: dict[int, str] = {}
    for i, sec in enumerate([*ordinary, *part]):
        if sec.id == NOTES:
            bodies[id(sec)] = _notes(doc)
        else:  # the tables of the closing part explain the report: paper prints them whole
            bodies[id(sec)] = _section_body(sec, names, tz, lang, base=doc.gui_base, print_cap=i < len(ordinary))
    first_page, cards, others = (_first_page(doc), "" if doc.report_type is ReportType.CUSTOM else _cards(doc),
                                 _other_kpis(doc))
    if doc.report_type in glossary.GLOSSARY_TYPES and part:  # with how to read the report: none without it
        # The words the whole page uses — every sentence, title, header and cell a reader sees — explained in the
        # closing part, after how to read the report (glossary.py).
        seen = glossary.page_text("\n".join([cover, first_page, cards, others, *bodies.values()])
                                  + "\n" + "\n".join(s.title for s in [*ordinary, *part]))
        ids = glossary.explained(glossary.found(seen, lang), lang)
        if ids:
            terms = Section(id=TERMS, title=tr(lang, "rpt_gl_title"))
            listed = _terms(ids, lang)
            # a report of two pages does not print a page of words: folded there, as the notes past the first are
            bodies[id(terms)] = (f'<p class="section-intro">{_esc(tr(lang, "rpt_gl_intro"))}</p>{listed}' if not short else
                                 f'<details class="notes-more screen-only"><summary>{_esc(tr(lang, "rpt_gl_fold", n=len(ids)))}'
                                 f'</summary>{listed}</details><p class="note print-only" data-role="terms-print">'
                                 f'{_esc(tr(lang, "rpt_gl_print", n=len(ids)))}</p>')
            at = next((n + 1 for n, s in enumerate(part) if s.id == HOW), 0)
            part = [*part[:at], terms, *part[at:]]
    toc_items, chapters = [], []
    for i, sec in enumerate([*ordinary, *part]):
        in_part = i >= len(ordinary)
        if in_part and i == len(ordinary):  # the part's heading, once, in the contents and in the page
            toc_items.append(f'<li class="toc-part">{_esc(part_title)}</li>')
            chapters.append(f'<h2 class="part-title" data-role="how-part">{_esc(part_title)}</h2>')
        toc_items.append(
            f'<li data-tone="neutral"><a href="#{_esc(sec.id)}"><span class="toc-num">{i + 1:02d}</span>'
            f'<span class="toc-label">{_esc(sec.title)}</span><span class="toc-dot"></span></a></li>')
        inner = bodies[id(sec)]
        chapters.append(
            f'<section class="chapter" id="{_esc(sec.id)}" data-shell="detail" data-tone="neutral"{_room(sec)}>'
            f'<div class="chapter-head"><span class="chapter-index">S{i + 1:02d}</span>'
            f'<h2 class="chapter-title">{_esc(sec.title)}</h2></div>{inner}</section>')
    if left_out := _left_out(doc, names):
        chapters.insert(len(ordinary), left_out)
    toc = (f'<nav class="toc" data-shell="toc"><button class="print-btn" onclick="window.print()">'
           f'{_esc(tr(lang, "rpt_print"))}</button>'
           # a report without sections (nothing computed) has no table of contents to head
           + (f'<h2>{_esc(tr(lang, "rpt_toc_title"))}</h2><ol>{"".join(toc_items)}</ol>' if toc_items else "")
           + "</nav>")
    lang_attr = "zh-TW" if lang is Language.ZH_TW else "en"
    return ("<!DOCTYPE html>\n"
            f'<html lang="{lang_attr}"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{_esc(doc.title)}</title><style>\n{asset('report_shell.css')}\n{EXTRA_CSS}</style></head>"
            f'<body data-report-title="{_esc(doc.title)}"{" data-compact=\"true\"" if doc.report_type is not ReportType.CUSTOM else ""}{" data-short=\"true\"" if short else ""}><div class="sheet"><div class="doc">'
            f'{cover}{first_page}{cards}{others}{toc}'
            f'<div class="chapters">{"".join(chapters)}</div></div></div>'
            f"<script>\n{asset('report_table.js')}</script></body></html>")
