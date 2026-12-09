"""Numbers counted by different rules are not compared (6.18.0, flow db 0020: who reported a record decides which
records are echoes and which are a gateway's copies of a connection a VEN reported).

Traffic a report counts itself is judged again by the new rules (store/flowdb/flows.py: judge_echo_backlog), so two
periods it counts from the store are counted alike once the backlog is done. What was recorded before that keeps the
old count: detections, the daily lateral snapshots, reports' key numbers (report_kpi_history). A report compares
nothing with those, and says why."""
from __future__ import annotations

from datetime import datetime, timedelta, tzinfo

from illumio_ops.domain.values import Language
from illumio_ops.i18n import translate
from illumio_ops.services.context import AppContext
from illumio_ops.store.flowdb import echo as echo_store
from illumio_ops.store.flowdb.db import db_day
from illumio_ops.store.flowdb.echo import Accounting, CountingChange

# The counting of traffic records reports are made by now; a report's key numbers are recorded with it
# (report_kpi_history.counting). Change it when the counting changes again.
COUNTING = "6.18.0"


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


def accounting_lines(acc: Accounting, lang: Language, *, kept_from: datetime | None = None,
                     tz: tzinfo | None = None) -> tuple[str, ...]:
    """Where the period's records went, each part counted on its own, so that its counts can be followed back to the
    records kept. kept_from: the period starts before the records still kept, which start there."""
    if not acc.records:
        return ()

    def n(v: int) -> str:
        return f"{v:,}"
    lines = [translate(lang, "rpt_quality_records", {"records": n(acc.records), "counted": n(acc.counted),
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
