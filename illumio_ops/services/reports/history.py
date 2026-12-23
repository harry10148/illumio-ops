"""The previous period's key numbers (spec §6.5.5: every key metric with the previous period's; spec 2026-11-27 §4).
Every finished report's key numbers are recorded apart from the report (store.report_kpi_history), so the comparison
outlives the report: deleting it, or the retention removing it, does not take the next report's "previous" away.

The previous period of a report: the same kind, PCE, filter and custom report, ending where this one starts and as
long (generate.comparable: the same number of days, or both a whole calendar month).

Two readers:
- previous_values: the reports whose numbers describe a state at the time they ran (VEN status, readiness,
  ransomware protection) cannot compute an earlier state, so their builders ask here;
- with_stored_previous: every other report computes its previous period from the traffic and events kept. Where it
  could not (the period before is no longer kept) and the numbers were recorded then by a report that read its
  whole period, they are used, and the data notes say where they come from. Numbers of a report with time missing,
  or of one made before that was recorded, are not."""
from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any

from illumio_ops.domain.conclusion import REPORT_TITLE_KEYS
from illumio_ops.domain.report import ReportDocument
from illumio_ops.domain.values import ReportType
from illumio_ops.services.context import AppContext
from illumio_ops.services.reports import method, registry
from illumio_ops.services.reports.common import tr
from illumio_ops.services.reports.generate import comparable, pce_target
from illumio_ops.services.reports.registry import BuildInput, ReportParams
from illumio_ops.services.reports.render_html import fmt_time
from illumio_ops.store import reports as store

KEEP_DAYS = 1100  # three years of periods: a yearly comparison and room to spare

# Key numbers counted another way from a version on (how traffic records are counted as a whole is method.COUNTING).
# A value recorded before is not the same number: each record made since stamps these keys with the version, and a
# stored value without that stamp is not compared. 6.20.2: a multicast address stopped counting as a public one.
REDEFINED: dict[str, str] = {"unm_public": "6.20.2", "unm_private": "6.20.2"}


def stamp_definitions(kpis: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Key numbers to record, each one REDEFINED names marked with the version it is counted by."""
    return [{**k, "defined": REDEFINED[k["key"]]} if k.get("key") in REDEFINED else k for k in kpis]


def _counted_as_now(k: Mapping[str, Any]) -> bool:
    since = REDEFINED.get(str(k["key"]))
    return since is None or k.get("defined") == since


def _alias_allows(alias: store.KpiRecord, key: str, old_key: str) -> bool:
    """A retired type's value taken under a REDEFINED name only when stamped as counted the current way."""
    if key not in REDEFINED:
        return True
    return any(str(e.get("key")) == old_key and e.get("defined") == REDEFINED[key] for e in alias.kpis)


def match_key(params: Mapping[str, Any]) -> str:
    """What two reports must share, beside kind and PCE, for their numbers to be compared: the filter and the
    custom report (a report's stored parameters, or ReportParams dumped as JSON)."""
    return json.dumps({"filter": params.get("filter"), "custom_id": params.get("custom_id")}, sort_keys=True)


def _previous(ctx: AppContext, *, report_type: str, target: str, params: Mapping[str, Any], start: datetime,
              end: datetime, tz: tzinfo | None, whole_only: bool = False) -> store.KpiRecord | None:
    """Never the numbers of a report known to have read a part of its period. whole_only: nor those of a report
    of which that is not known (one made before it was recorded)."""
    with ctx.db() as conn:
        found = store.kpis_ending_at(conn, report_type=report_type, pce_target=target, match_json=match_key(params),
                                     period_end=start)
    return next((r for r in found if comparable(r.period_start, r.period_end, start, end, tz)
                 and r.complete is not False and (r.complete or not whole_only)), None)


def reads_traffic(ctx: AppContext, params: ReportParams) -> bool:
    """The report's numbers come from traffic records (also the weekly overview and rule usage), so they depend on
    how those are counted (method.py)."""
    from illumio_ops.domain.values import ReportType
    from illumio_ops.services.reports.registry import specs
    if params.report_type is ReportType.NETWORK_INVENTORY:
        return True  # kept historical KPI rows were counted from traffic
    spec = specs().get(params.report_type)
    if spec is None:
        return False
    # rule usage counts the same records; ransomware's exposure and the detections are made from them
    return (params.report_type is ReportType.POLICY_USAGE
            or spec.own_traffic
            or (spec.needs_traffic and (spec.needs_traffic_for is None or spec.needs_traffic_for(ctx, params))))


def _counted_alike(ctx: AppContext, params: ReportParams, found: store.KpiRecord) -> bool:
    return found.counting == method.COUNTING or not reads_traffic(ctx, params)


def _kpi_values(found: store.KpiRecord) -> dict[str, float | int | None]:
    return {str(k["key"]): k.get("value") for k in found.kpis
            if "key" in k and _counted_as_now(k) and k.get("comparable", True)}


def _previous_aliases(ctx: AppContext, *, params: ReportParams, target: str, start: datetime, end: datetime,
                      tz: tzinfo | None, whole_only: bool = False
                      ) -> list[tuple[ReportType, store.KpiRecord, Mapping[str, str],
                                      dict[str, float | int | None]]]:
    aliases = registry.PREVIOUS_FROM.get(params.report_type, ())
    used = []
    for source_type, key_map in aliases:
        found = _previous(ctx, report_type=source_type.value, target=target, params=params.model_dump(mode="json"),
                          start=start, end=end, tz=tz, whole_only=whole_only)
        if found is None or not _counted_alike(ctx, params, found):
            continue
        values = _kpi_values(found)
        if any(old_key in values for old_key in key_map.values()):
            used.append((source_type, found, key_map, values))
    return used


def previous_values(inp: BuildInput) -> dict[str, float | int | None] | None:
    install = inp.install or inp.ctx  # the records are the install's, also when the report reads a throwaway store
    found = _previous(install, report_type=inp.params.report_type.value,
                      target=pce_target(install.settings.current().pce), params=inp.params.model_dump(mode="json"),
                      start=inp.start, end=inp.end, tz=inp.tz)
    values = _kpi_values(found) if found is not None and _counted_alike(install, inp.params, found) else {}
    for _, alias, key_map, alias_values in _previous_aliases(
            install, params=inp.params, target=pce_target(install.settings.current().pce), start=inp.start,
            end=inp.end, tz=inp.tz):
        for key, old_key in key_map.items():
            if key not in values and old_key in alias_values and _alias_allows(alias, key, old_key):
                values[key] = alias_values[old_key]
    return values or None


def with_stored_previous(ctx: AppContext, doc: ReportDocument, row: store.ReportRow, params: ReportParams, *,
                         tz: tzinfo | None) -> ReportDocument:
    """The key numbers that have a value and no previous one get the previous period's recorded value, when there is
    one; one data note then says they are the numbers of the report made at that time."""
    needs_previous = any(k.value is not None and k.previous is None and k.comparable for k in doc.kpis)
    if not needs_previous:
        return doc
    other = _previous(ctx, report_type=row.report_type, target=row.pce_target, params=row.params,
                      start=row.period_start, end=row.period_end, tz=tz)
    allow_own = other is None or _counted_alike(ctx, params, other)
    if other is not None and not allow_own:
        # the previous report counted traffic records otherwise (method.py): say so, unless the data notes already
        # say when the counting changed
        ch = method.change(ctx)
        if ch is not None and method.changed_note(ch, doc.lang, tz) in doc.data_quality:
            pass
        else:
            note = tr(doc.lang, "rpt_quality_previous_other_counting", version=method.COUNTING,
                      at=fmt_time(other.recorded_at.isoformat(), tz))
            doc = doc.model_copy(update={"data_quality": (*doc.data_quality, note)})
            other = None
    # Only a report that read its whole period: a count over a period with time missing is no number to measure
    # this period against (the builder itself gives no previous number then — spec §4.3).
    found = (_previous(ctx, report_type=row.report_type, target=row.pce_target, params=row.params,
                       start=row.period_start, end=row.period_end, tz=tz, whole_only=True)
             if allow_own else None)
    kpis = list(doc.kpis)
    notes = list(doc.data_quality)
    own_keys: set[str] = set()
    if found is not None:
        before = _kpi_values(found)
        own_keys = set(before)
        filled = 0
        for i, k in enumerate(kpis):
            value = before.get(k.key)
            if k.comparable and k.value is not None and k.previous is None and isinstance(value, (int, float)) and not isinstance(value, bool):
                kpis[i] = k.model_copy(update={"previous": value})
                filled += 1
        if filled:
            notes.append(tr(doc.lang, "rpt_quality_previous_stored", at=fmt_time(found.recorded_at.isoformat(), tz)))
    alias_records = _previous_aliases(ctx, params=params, target=row.pce_target, start=row.period_start,
                                     end=row.period_end, tz=tz, whole_only=True)
    for source_type, alias, key_map, values in alias_records:
        source_filled = False
        for i, k in enumerate(kpis):
            old_key = key_map.get(k.key)
            value = values.get(old_key) if old_key is not None else None
            if old_key is not None and not _alias_allows(alias, k.key, old_key):
                continue
            if (k.comparable and k.key not in own_keys and k.value is not None and k.previous is None and old_key in values and
                    isinstance(value, (int, float)) and not isinstance(value, bool)):
                kpis[i] = k.model_copy(update={"previous": value})
                source_filled = True
        if source_filled:
            title = tr(doc.lang, REPORT_TITLE_KEYS[source_type])
            notes.append(tr(doc.lang, "rpt_quality_previous_stored_from", report=title,
                            at=fmt_time(alias.recorded_at.isoformat(), tz)))
    if tuple(kpis) == doc.kpis and tuple(notes) == doc.data_quality:
        return doc
    return doc.model_copy(update={"kpis": tuple(kpis), "data_quality": tuple(notes)})


def record_kept(ctx: AppContext, *, now: datetime | None = None) -> None:
    """At start-up: the key numbers of every finished report still kept, where none are recorded for its period yet
    (reports made before 6.16.0); the newest report of a period first. Periods older than KEEP_DAYS are dropped."""
    at = (now or datetime.now(UTC)).astimezone(UTC)
    with ctx.db() as conn:
        for row in reversed(store.done_reports(conn)):
            store.record_kpis(conn, report_type=row.report_type, pce_target=row.pce_target,
                              match_json=match_key(row.params), period_start=row.period_start,
                              period_end=row.period_end, kpis=row.kpis, at=row.finished_at or at, complete=None,
                              replace=False)
        store.forget_kpis_before(conn, at - timedelta(days=KEEP_DAYS))
