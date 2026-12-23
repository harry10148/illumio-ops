"""What every built report gets before it is rendered (6.6.0), whatever its type:
- a section that was computed and holds nothing (every block an empty table or an empty chart) no longer takes a
  panel of its own: it becomes one line — its title and what its empty table said — in a closing section "Nothing
  to show this period", so a reader still sees it was looked at;
- a table column that is blank on every row is not printed;
- one data note when none of the key numbers has a previous period to compare with (it replaces the "No previous
  period" line that sat under every number);
- a data note said twice is said once; the ones that say a number is incomplete come first, and the page shows those
  (two notes at least) and folds the others;
- the key numbers a report's first page leads with (domain/conclusion.py LEAD_KPIS) come first, in that order; the
  others follow in the builder's order. No number is added, dropped or changed;
- one data note when a table names hosts the console has a page for and no external address is set (gui_base, which
  the generator fills before calling this): the names are text, not links, and the note says why.
A part that is missing for another reason (an unset setting, an analysis not run, an unsupported PCE) is not this
module's: its builder leaves it out and says why in the data notes (hints.py).
Called by generate (and by the tests that build a report directly)."""
from __future__ import annotations

import re
from functools import cache

from illumio_ops.domain.conclusion import LEAD_KPIS
from illumio_ops.domain.report import (
    BarBlock,
    Block,
    Kpi,
    RankBlock,
    ReportDocument,
    Section,
    ShareBlock,
    TableBlock,
    TextBlock,
)
from illumio_ops.domain.values import Language, ReportType
from illumio_ops.i18n import dictionary
from illumio_ops.services.reports.common import host_url, tr

NOTHING = "nothing"  # the closing section's id
# The rules section (services/reports/findings.py unevaluated_section). When the rules did not run its table is
# empty, and it is not folded with the sections that hold nothing: the first page reads it to say that the rules
# were not evaluated, instead of "nothing needs action", and links to it.
UNEVALUATED = "findings"
# Why the rules of a report did not run, when it is not that the period holds no traffic: the sentences (message
# keys) a builder may give its empty rules table (findings.unevaluated_section not_run_key). The first page says the
# same sentence in place of "no traffic to evaluate the rules on" (render_html.to_do); any other empty table there
# is read as "no traffic", as before.
NOT_RUN_REASONS = ("rpt_wk_rules_no_flows",)


NOTES_SHOWN = 2
# The data notes that say a number is of less (or more) than the period: shown first and never folded.
INCOMPLETE_NOTES = (
    "rpt_quality_gap", "rpt_quality_gaps_more", "rpt_quality_ondemand_none", "rpt_quality_ondemand_earliest",
    "rpt_quality_ondemand_capped", "rpt_quality_ondemand_lead_capped", "rpt_quality_ondemand_truncated", "rpt_quality_ondemand_long_records",
    "rpt_quality_archive_missing", "rpt_quality_archive_truncated", "rpt_quality_archive_unreadable",
    "rpt_quality_analysis_failed", "rpt_quality_old_days", "rpt_quality_records_unaccounted",
    "rpt_quality_short_history", "rpt_aud_quality_gaps", "rpt_pu_quality_truncated", "rpt_ven_quality_no_inventory",
    "rpt_wk_no_flows", "rpt_wk_pce_error", "rpt_wk_alerts_partial", "rpt_rhc_quality_unparsed")


@cache
def _incomplete_patterns(lang: Language) -> tuple[re.Pattern[str], ...]:
    words = dictionary(lang)
    return tuple(re.compile(".*".join(re.escape(x) for x in re.split(r"\{[^}]*\}", words[k])), re.DOTALL)
                 for k in INCOMPLETE_NOTES)


def _incomplete(note: str, lang: Language) -> bool:
    return any(p.fullmatch(note) for p in _incomplete_patterns(lang))


def _empty(block: Block) -> bool:
    if isinstance(block, TableBlock):
        return not block.rows
    if isinstance(block, BarBlock):
        return all(v is None or v == 0 for _, v in block.points)
    if isinstance(block, ShareBlock):
        return not any(p.value for p in block.parts)
    if isinstance(block, RankBlock):
        return not block.rows
    return False  # words are content


def holds_nothing(section: Section) -> bool:
    """Every block is a table without rows or a chart without a value (a section with words is not judged, and
    the rules section always stands: see UNEVALUATED)."""
    return section.id != UNEVALUATED and bool(section.blocks) and all(_empty(b) for b in section.blocks) and not all(
        isinstance(b, TableBlock) and b.xlsx_only for b in section.blocks)


def _line(section: Section) -> str:
    said = next((b.empty_text for b in section.blocks if isinstance(b, (TableBlock, BarBlock, ShareBlock, RankBlock)) and b.empty_text), "")
    return f"{section.title}: {said}" if said else section.title


def _without_empty_columns(block: Block) -> Block:
    """A table's columns that hold a value in at least one row (a column blank on every row is not printed); a
    table with no rows, or whose every column is blank, is left as it is."""
    if not isinstance(block, TableBlock) or not block.rows:
        return block
    keep = [i for i in range(len(block.columns)) if any(r[i] not in (None, "") for r in block.rows)]
    if not keep or len(keep) == len(block.columns):
        return block
    columns = tuple(block.columns[i] for i in keep)
    kept = {c.key for c in columns}
    return block.model_copy(update={"columns": columns, "rows": tuple(tuple(r[i] for i in keep) for r in block.rows),
                                    "host_keys": {k: v for k, v in block.host_keys.items() if k in kept}})


def _lead_first(report_type: ReportType, kpis: tuple[Kpi, ...]) -> tuple[Kpi, ...]:
    """The type's lead numbers the report has, in the listed order, then the others as the builder gave them: a
    lead number the report lacks is filled from the ones after, so the first page is always kpis[:3]."""
    lead = LEAD_KPIS.get(report_type, ())
    return (*(k for key in lead for k in kpis if k.key == key), *(k for k in kpis if k.key not in lead))


def _would_link(doc: ReportDocument) -> bool:
    """A table names a host that would be a link if the console's address were set."""
    return any(host_url("https://x", key, None) is not None
               for _, t in doc.tables() if t.rows for keys in t.host_keys.values() for key in keys)


def finish(doc: ReportDocument) -> ReportDocument:
    doc = doc.model_copy(update={"sections": tuple(
        s.model_copy(update={"blocks": tuple(_without_empty_columns(b) for b in s.blocks)}) for s in doc.sections)})
    notes = list(dict.fromkeys(doc.data_quality))
    valued = [k for k in doc.kpis if k.value is not None]
    if valued and all(k.previous is None for k in valued):
        notes.append(tr(doc.lang, "rpt_quality_no_previous"))
    if not doc.gui_base and _would_link(doc):
        notes.append(tr(doc.lang, "rpt_quality_no_host_links"))
    kept = [s for s in doc.sections if not holds_nothing(s)]
    folded = [s for s in doc.sections if holds_nothing(s)]
    if doc.report_type is ReportType.CUSTOM:  # the operator's own sections, counted in the sentence, each with its link
        kept, folded = list(doc.sections), []
    if folded and kept:  # a report with nothing at all keeps its sections: each says why it is empty
        kept.append(Section(id=NOTHING, title=tr(doc.lang, "rpt_sec_nothing"), intro=tr(doc.lang, "rpt_nothing_intro"),
                            blocks=(TextBlock(paragraphs=tuple(_line(s) for s in folded)),)))
    else:
        kept = list(doc.sections)
    first = [n for n in notes if _incomplete(n, doc.lang)]
    notes = [*first, *(n for n in notes if n not in first)]
    return doc.model_copy(update={"data_quality": tuple(notes), "notes_shown": max(NOTES_SHOWN, len(first)), "sections": tuple(kept),
                                  "kpis": _lead_first(doc.report_type, doc.kpis)})
