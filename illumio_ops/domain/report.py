"""A report as data (spec §6.5.5): cover, key metrics with the previous period, findings, data quality and
sections of tables, charts and text. Builders fill it with already-translated text; the HTML, XLSX and
email renderers read only this, so the three outputs of one report cannot disagree.

Length rules (project rule: no silent truncation): a table holds every row it has (the XLSX writes them
all, up to XLSX_ROW_CAP); the HTML shows the first HTML_ROW_CAP and says how many there are and where the
rest is; a cell longer than CELL_SOFT_MAX characters is cut in the HTML only, with its full length stated.
A report has at most 2 caveats ("know this before reading the numbers"). Which two is picked in one place
(services/reports/generate.py caveats_in_order: a collection gap, then flows without a decision, then days the archive
lacks); the one left out is still said — in the data notes, or in its chapter. A document handed a third is refused
when it is built, never cut. One thing to do (domain/actions.py) is one sentence and where to start; the first page lists the first 3 things to do and says how many more there are.
The email is the first page: 3 numbers (the others are in the report), the first 3 things to do and how many more,
and the report's first 4 share bars (saying how many more there are); it lists no finding and no data note, and only its subject is ever cut (render_email.SUBJECT_MAX, with an ellipsis).
The XLSX summary writes every caveat, number and finding whole.
On paper a table lists its first PRINT_ROW_CAP rows (the first in the report's own order, whatever column the page
was sorted by on screen) and a sentence under it says how many there are and where: the XLSX sheet, or the report on
screen. A finding another report explains (Finding.home) is one line — its title and the first sentence of what was
found — when it is critical or high, and counted when it is not; a table marked xlsx_only is named, not printed; the
data notes past notes_shown fold under a line that counts them. The XLSX holds all of these whole.
Sorting on screen orders the rows the HTML holds; a table that holds fewer than it has says so beside it. The tables of "how to read this report"
are printed whole. A chart sits beside the table that holds its numbers and draws no more than it can show: a bar
chart its last BAR_POINT_CAP points, a ranking its first RANK_ROW_CAP rows (saying so), a share every part. The XLSX
draws no chart; the numbers are in its tables. Every finding is a card (no cap: the rules are 19 at most, a builder adds a handful).
"""
from __future__ import annotations

from datetime import datetime, timedelta, tzinfo
from typing import Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

from illumio_ops.domain.values import Language, ReportType, Severity

HTML_ROW_CAP = 200
XLSX_ROW_CAP = 1_000_000
CELL_SOFT_MAX = 2_000
BAR_POINT_CAP = 90
RANK_ROW_CAP = 15  # bars of a ranking; the table beside it lists every row
CAVEATS_MAX = 2
PRINT_ROW_CAP = 10
# Section ids a builder may not use: 'notes' is the data notes chapter the HTML renderer writes at the end.
RESERVED_SECTION_IDS = frozenset({"appendix", "notes"})

# The part of the host page a table's host links open at: the web app's HostSection (components/HostLink.tsx).
HostSection = Literal["status", "alerts", "different", "usual", "connections", "would-block", "ransomware", "tamper",
                      "quarantine"]

Cell = str | int | float | None


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Kpi(_Model):
    key: str
    label: str
    value: int | float | None  # None: could not be computed; `note` says why (never shown as 0)
    previous: int | float | None  # None: no previous period to compare with
    unit: Literal["count", "percent"] = "count"
    better: Literal["lower", "higher", "neutral"] = "neutral"
    note: str | None = None
    # False: it rests on less than it should (a baseline, or a window looked back over, that was not all read). It is
    # compared with no stored number, nor kept as one to compare with (services/reports/history.py).
    comparable: bool = True


FINDING_HOSTS_MAX = 10  # hosts a finding names; the rest are counted (Finding.hosts_more)


class Finding(_Model):
    severity: Severity
    title: str
    why: str
    action: str
    techniques: tuple[tuple[str, str], ...] = ()  # MITRE ATT&CK (id, official English name), never translated
    what: str = ""  # what happened (the fact); empty: the card's first part is the title alone
    # The hosts it is about, by name, the most involved first: shown apart from the words so they stand out. A
    # builder lists at most FINDING_HOSTS_MAX and says how many more there were (hosts_more).
    hosts: tuple[str, ...] = ()
    hosts_more: int = Field(default=0, ge=0)
    hosts_top: bool = False  # the hosts are the top of a ranking (the most connections first), not all of them
    # What to do, as a code: findings with the same code are one thing to do (domain/actions.py). action_short is
    # the one imperative sentence of that thing; action_focus one sentence naming where most of it is (may be empty).
    action_code: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]*$")
    action_short: str = ""
    action_focus: str = ""
    # The report that explains it in full (why it matters, what to do step by step): every other report gives it one
    # line and names that report (6.22.0: the same five paragraphs were printed in four reports). None: this one.
    home: ReportType | None = None

    @model_validator(mode="after")
    def _action(self) -> Finding:
        if self.action_code is not None and not self.action_short.strip():
            raise ValueError("a finding with an action code says what to do (action_short)")
        return self


def techniques_text(techniques: tuple[tuple[str, str], ...]) -> str:
    """'T1486 Data Encrypted for Impact, T1021.002 SMB/Windows Admin Shares' (a table cell, an XLSX cell)."""
    return ", ".join(f"{tid} {name}" for tid, name in techniques)


class Column(_Model):
    key: str
    label: str
    kind: Literal["text", "number", "time", "host"] = "text"


class TableBlock(_Model):
    kind: Literal["table"] = "table"
    title: str
    columns: tuple[Column, ...] = Field(min_length=1)
    rows: tuple[tuple[Cell, ...], ...]
    total_rows: int  # rows that exist; more than len(rows) when the builder's read was itself limited
    empty_text: str  # what an empty table says (why there is nothing), never a blank panel
    limit_note: str | None = None  # the builder's own read limit, when it hit it
    # Rows the HTML prints (the first N, 0: none); the XLSX always holds them all. None: the renderer's own cap.
    # html_note says, in the builder's words, what the rows left out of the HTML are.
    html_rows: int | None = Field(default=None, ge=0)
    html_note: str | None = None
    # The rows left out are no more than html_note says of them (a count of identical rows): left out of the HTML also
    # when no XLSX is made, where they would otherwise all be printed.
    html_rows_always: bool = False
    # Column key -> the host key of each row's cell in that column, in the order of `rows` (None: that cell names
    # no host the console has a page for). Only the first HTML_ROW_CAP rows need one: the HTML prints no more and
    # the XLSX carries no links. Matched to columns by key, never by position (columns are dropped before printing).
    host_keys: dict[str, tuple[str | None, ...]] = {}
    host_section: HostSection | None = None  # the part of the host page the links open at
    # A table that is in the XLSX only: the page prints neither its title nor a row, and says once, at its end, which
    # tables are left out (render_html). For the detail behind a number or a chart the page already shows.
    xlsx_only: bool = False

    @model_validator(mode="after")
    def _shape(self) -> TableBlock:
        width = len(self.columns)
        if any(len(r) != width for r in self.rows):
            raise ValueError("every row has one cell per column")
        if self.total_rows < len(self.rows):
            raise ValueError("total_rows counts at least the rows held")
        keys = {c.key for c in self.columns}
        if any(k not in keys for k in self.host_keys):
            raise ValueError("host_keys are given per column key")
        if any(len(v) > len(self.rows) for v in self.host_keys.values()):
            raise ValueError("host_keys hold at most one key per row")
        return self


class BarBlock(_Model):
    kind: Literal["bars"] = "bars"
    title: str
    points: tuple[tuple[str, int | float | None], ...]  # None: no data for that point (a gap, not 0)
    empty_text: str


# The colour of a part of a chart, said as what it means (render_html maps it to the shell's tones; no colour here).
# crit and high are one red, high hatched (a lighter HIGH reads as less severe than MEDIUM); none is the part
# that has no answer (no decision, no mode, no score), grey and hatched, never left out of the whole.
ChartTone = Literal["crit", "high", "warn", "warn-soft", "ok", "ok-soft", "info", "neutral", "none"]


class Share(_Model):
    label: str
    value: int = Field(ge=0)
    tone: ChartTone


class ShareBlock(_Model):
    """How one whole is made up: one bar of its parts, each part named with its count and share beside it. Every part
    is drawn and listed, however small (a part too thin to see is still in the legend with its number)."""
    kind: Literal["share"] = "share"
    title: str
    parts: tuple[Share, ...] = Field(min_length=1)
    empty_text: str  # what a whole of 0 says


class RankBlock(_Model):
    """The largest values, one bar each, largest first. `rows` are the ones drawn (RANK_ROW_CAP at most); total_rows
    counts the ones there are, and limit_note says which are drawn when that is fewer."""
    kind: Literal["rank"] = "rank"
    title: str
    rows: tuple[tuple[str, int | float], ...] = Field(max_length=RANK_ROW_CAP)
    total_rows: int
    # A fixed full bar (a score out of 100); None: the largest value fills it.
    scale_max: float | None = None
    # One colour per row, said as what it means (a score's grade); empty: every bar in the one neutral colour.
    tones: tuple[ChartTone, ...] = ()
    limit_note: str | None = None
    empty_text: str

    @model_validator(mode="after")
    def _shape(self) -> RankBlock:
        if self.total_rows < len(self.rows):
            raise ValueError("total_rows counts at least the rows drawn")
        if self.tones and len(self.tones) != len(self.rows):
            raise ValueError("tones gives one colour per row, or none")
        return self


class TextBlock(_Model):
    kind: Literal["text"] = "text"
    paragraphs: tuple[str, ...]
    leads: bool = False  # about what follows it: printed on the same page


Block = TableBlock | BarBlock | ShareBlock | RankBlock | TextBlock


class Section(_Model):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]*$")
    title: str
    intro: str = ""
    blocks: tuple[Block, ...] = ()
    workbench_link: str | None = None  # the section's analysis segment opened in the workbench (custom reports)


class ReportDocument(_Model):
    report_type: ReportType
    lang: Language
    title: str
    period_start: AwareDatetime
    period_end: AwareDatetime
    generated_at: AwareDatetime
    pce_label: str
    kpis: tuple[Kpi, ...]
    findings: tuple[Finding, ...]
    data_quality: tuple[str, ...]
    sections: tuple[Section, ...]
    # Analyses needed to produce this report's findings but without a result when it was built. These are already
    # translated short names, like the report's other display text.
    findings_pending: tuple[str, ...] = ()
    # Results this install's collection mode never produces (lightweight mode runs no detector): said as such on the
    # first page, never as a result still to come. Translated short names, like findings_pending.
    findings_off: tuple[str, ...] = ()
    # One sentence under the findings heading saying how they were chosen, where the report counts more than it lists
    # as findings (6.19.1: the lateral report's 5 findings beside its 388 new detections read as a contradiction).
    findings_note: str = ""
    # How many of data_quality the page shows; the others fold under one line (finish.py: the ones saying a number is
    # incomplete come first and are all shown).
    notes_shown: int = Field(default=2, ge=0)
    gui_link: str | None = None
    conclusion: str = ""  # the one opening sentence (domain/conclusion.py), filled by the generator
    # "Know this before reading the numbers", right under the opening sentence: two sentences at most.
    caveats: tuple[str, ...] = Field(default=(), max_length=CAVEATS_MAX)
    # The console's external address (settings.reports.gui_external_url, no trailing '/'), filled by the generator
    # where it fills gui_link. None: no address is set, so the report links nowhere.
    gui_base: str | None = None

    @model_validator(mode="after")
    def _ids(self) -> ReportDocument:
        ids = [s.id for s in self.sections]
        if len(ids) != len(set(ids)) or RESERVED_SECTION_IDS & set(ids):
            raise ValueError("section ids are unique; 'appendix' and 'notes' are reserved")
        return self

    def tables(self) -> list[tuple[Section, TableBlock]]:
        return [(s, b) for s in self.sections for b in s.blocks if isinstance(b, TableBlock)]


def period_text(start: datetime, end: datetime, tz: tzinfo | None) -> str:
    """'2026-10-20 – 2026-10-26' in the display zone, for a period whose end is exclusive."""
    first = start.astimezone(tz)
    last = (end - timedelta(microseconds=1)).astimezone(tz)
    return f"{first:%Y-%m-%d} – {last:%Y-%m-%d}"
