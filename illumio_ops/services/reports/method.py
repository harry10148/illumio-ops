"""Numbers counted by different rules are not compared (6.18.0, flow db 0020: who reported a record decides which
records are echoes and which are a gateway's copies of a connection a VEN reported).

Traffic a report counts itself is judged again by the new rules (store/flowdb/flows.py: judge_echo_backlog), so two
periods it counts from the store are counted alike once the backlog is done. What was recorded before that keeps the
old count: detections, the daily lateral snapshots, reports' key numbers (report_kpi_history). A report compares
nothing with those, and says why."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo

from illumio_ops.domain.values import DetectorKind, Language
from illumio_ops.i18n import translate
from illumio_ops.services.context import AppContext
from illumio_ops.services.reports.common import DETECTOR_NAME_KEYS
from illumio_ops.store.flowdb import analysis
from illumio_ops.store.flowdb import echo as echo_store
from illumio_ops.store.flowdb.analysis import DetectorSetAside
from illumio_ops.store.flowdb.db import db_day
from illumio_ops.store.flowdb.echo import Accounting, CountingChange

# The counting reports' key numbers are made by now; a report's key numbers are recorded with it
# (report_kpi_history.counting), and a report compares only with numbers counted alike. Change it when the counting
# changes again. 6.18.0: who reported a record decides its echoes and copies. 6.19.3: the findings that read a port as
# a service keep to the estate, and the old rules' detections are left out (store/flowdb/analysis.CURRENT): a count
# made before would read as an improvement it is not. 6.19.6: a pivot chain needs a new leg, and the old rule's chains
# are left out (detector_change).
# 6.22.0: a connection's decision is the stricter of its two ends' (flow db 0025).
COUNTING = "6.22.0"


def change(ctx: AppContext) -> CountingChange | None:
    with ctx.flows().connect() as conn:
        return echo_store.counting_change(conn)


def counted_before(ch: CountingChange | None, at: datetime) -> bool:
    """Whether a number recorded at `at` was counted by the rules before the change (all of them while the store's
    earlier days are still being judged)."""
    return ch is not None and (ch.settled_at is None or at < ch.settled_at)


def counting_of(ctx: AppContext, start: datetime) -> str | None:
    """The counting a traffic report of a period starting at `start` was made by: COUNTING, or None when the period
    began before the store had judged its traffic by it (its detections and snapshots were still the old count)."""
    return None if counted_before(change(ctx), start) else COUNTING


def before_rejudged(ch: CountingChange | None, start: datetime) -> bool:
    """A period starting before the first day the store could judge again: what it holds of the days before (rollups,
    the new-connection log) is the old count."""
    return ch is not None and ch.from_day is not None and db_day(start) < ch.from_day


def old_days_lines(ch: CountingChange, lang: Language) -> tuple[str, str]:
    """The data note and the caveat of a period that reaches before ch.from_day."""
    params = {"version": ch.version, "date": ch.from_day or ""}
    return translate(lang, "rpt_quality_old_days", params), translate(lang, "rpt_caveat_old_days", params)


def changed_note(ch: CountingChange, lang: Language, tz: tzinfo | None) -> str:
    """From when the traffic kept is all counted the new way: when its re-sorting finished (the upgrade itself while
    it runs). Not "the upgrade": on .106 the two were 1 h 46 min apart, and the sentence named the later one so."""
    when = (ch.settled_at or ch.changed_at).astimezone(tz).strftime("%Y-%m-%d %H:%M")
    return translate(lang, "rpt_quality_method_changed", {"version": ch.version, "date": when})


def _when(at: datetime, tz: tzinfo | None) -> str:
    return at.astimezone(tz).strftime("%Y-%m-%d %H:%M")


@dataclass(frozen=True)
class SetAside:
    """The detections first seen in a period that the reads leave out (store/flowdb/analysis.CURRENT): all of them,
    and those only their own detector's change leaves out."""
    total: int
    by_detector: tuple[DetectorSetAside, ...] = ()

    @property
    def by_counting(self) -> int:
        return self.total - sum(d.n for d in self.by_detector)


def set_aside(conn: sqlite3.Connection, start: datetime, end: datetime) -> SetAside:
    return SetAside(analysis.detections_set_aside(conn, start, end),
                    tuple(analysis.detections_set_aside_by_detector(conn, start, end)))


# What changed in a detector's judgment, for each detector a migration marks changed (detector_change): a migration
# that marks another detector adds its sentence here (tests/services/reports/test_counting_method.py checks both).
DETECTOR_CHANGE_KEYS: dict[str, str] = {DetectorKind.PIVOT_CHAIN: "rpt_det_changed_pivot_chain"}


def set_aside_notes(ch: CountingChange | None, sa: SetAside, lang: Language, tz: tzinfo | None) -> list[str]:
    """The data notes on the detections of a period the reads left out: made by the rules before ch (or before
    their detector's own change), not found again since. From the upgrade (changed_at), not from when the traffic
    kept was judged again: the detectors run by the new rules from the upgrade on."""
    notes = []
    if sa.by_counting and ch is not None:
        notes.append(translate(lang, "rpt_det_set_aside", {"n": f"{sa.by_counting:,}", "version": ch.version,
                                                           "date": _when(ch.changed_at, tz)}))
    for d in sa.by_detector:
        notes.append(translate(lang, "rpt_det_set_aside_detector", {
            "n": f"{d.n:,}", "kind": translate(lang, DETECTOR_NAME_KEYS[DetectorKind(d.detector)]),
            "version": d.version, "date": _when(d.changed_at, tz),
            "why": translate(lang, DETECTOR_CHANGE_KEYS[DetectorKind(d.detector)])}))
    return notes


def set_aside_kpi_note(ch: CountingChange | None, sa: SetAside, counted: int, lang: Language,
                       tz: tzinfo | None) -> str | None:
    """Beside a detection count: that the count leaves n out (none counted: that all were, so the 0 is not read as
    "nothing found"), made before the last of the changes that left them out."""
    dates = ([ch.changed_at] if ch is not None and sa.by_counting else []) + [d.changed_at for d in sa.by_detector]
    if not sa.total or not dates:
        return None
    key = "rpt_kpi_set_aside_some" if counted else "rpt_kpi_set_aside_all"
    return translate(lang, key, {"n": f"{sa.total:,}", "date": _when(max(dates), tz)})


def accounting_lines(acc: Accounting, lang: Language, *, kept_from: datetime | None = None,
                     tz: tzinfo | None = None) -> tuple[str, ...]:
    """Where the period's records went, each part counted on its own, so that its counts can be followed back to the
    records kept. kept_from: the period starts before the records still kept, which start there."""
    if not acc.records:
        return ()

    def n(v: int) -> str:
        return f"{v:,}"
    lines = [translate(lang, "rpt_quality_records_short", {"records": n(acc.records), "counted": n(acc.counted)}),
             translate(lang, "rpt_quality_records", {"records": n(acc.records), "counted": n(acc.counted),
                                                      "other_end": n(acc.other_end), "copies": n(acc.copies),
                                                      "echoes": n(acc.echoes)})]
    if acc.counted_ingested:
        lines.append(translate(lang, "rpt_quality_records_ingested",
                               {"counted": n(acc.counted), "n": n(acc.counted_ingested)}))
    if acc.unsaid:
        lines.append(translate(lang, "rpt_quality_records_unsaid", {"n": n(acc.unsaid)}))
    if acc.unaccounted:
        lines.append(translate(lang, "rpt_quality_records_unaccounted", {"n": n(acc.unaccounted)}))
    if kept_from is not None:
        lines.append(translate(lang, "rpt_quality_records_kept_from",
                               {"since": kept_from.astimezone(tz).strftime("%Y-%m-%d %H:%M")}))
    return tuple(lines)


def previous_start(start: datetime, end: datetime) -> datetime:
    return start - (end - start) - timedelta(days=1)  # a calendar month's previous one can be a day longer
