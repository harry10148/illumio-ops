"""The facts the system checks read: the PCE probe, each collector's failures, data-loss gaps, job health and
disk space — the state P1 and P2 already keep, never re-derived here."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

from illumio_ops.domain.alerting import (
    ChannelFact,
    GapFact,
    JobFact,
    ProbeFact,
    ReportFact,
    SiemFact,
    SourceFact,
    SystemFacts,
)
from illumio_ops.domain.values import ReportStatus
from illumio_ops.services import pce_health
from illumio_ops.services.alerts.channels import enabled_channels
from illumio_ops.services.collect.status import collection_status, merged_gaps
from illumio_ops.services.context import AppContext
from illumio_ops.services.siem.status import siem_status
from illumio_ops.store import alerts as alert_store
from illumio_ops.store import reports as report_store
from illumio_ops.store.flowdb import ingest_state
from illumio_ops.store.job_health import JobHealth, list_health

# A probe older than this is not news: the probe job runs every 5 minutes.
PROBE_FRESH = timedelta(minutes=15)
_GIB = 1024 ** 3
# A SIEM failure older than this is not going on: a source with nothing left to send does not try.
SIEM_TRYING = timedelta(minutes=30)
# A window a collection failed on is read again by the next one that goes well, and by a backfill's next try: it is data
# lost only when it is still missing this long after, with the collection past it.
FILL_TIME = timedelta(hours=1)


@dataclass(frozen=True)
class GapMark:
    """How far the gaps have been looked at: the newest one seen, and those before it that may still be filled. Kept as
    the system checks' watermark, "12" or "12|9,11"."""
    newest: int
    waiting: tuple[int, ...] = ()

    def text(self) -> str:
        return f"{self.newest}|{','.join(map(str, self.waiting))}" if self.waiting else str(self.newest)

    @classmethod
    def read(cls, text: str) -> GapMark:
        newest, _, rest = text.partition("|")
        return cls(int(newest), tuple(int(x) for x in rest.split(",") if x))


def _lost(conn: sqlite3.Connection, mark: GapMark, now: datetime) -> tuple[list[ingest_state.Gap], GapMark]:
    """The gaps that turned out to be data lost since the mark, and the mark after them."""
    states = ingest_state.all_states(conn)
    lost, waiting = [], {}  # of the windows of a failing collection each holds the one before it: the last is enough
    newest = mark.newest
    for g in ingest_state.gaps_after(conn, mark.newest, mark.waiting):
        newest = max(newest, g.id)
        if g.kind != "failed":
            lost.append(g)
        elif g.resolved_at is None:
            state = states.get(g.source)
            past = state is not None and state.watermark is not None and state.watermark >= g.window_end
            if past and now - g.recorded_at >= FILL_TIME:
                lost.append(g)
            else:
                waiting[(g.source, g.window_start)] = g.id
    return lost, GapMark(newest, tuple(sorted(waiting.values())))


def system_facts(ctx: AppContext, *, gaps: GapMark, now: datetime,
                 pce_told: bool = False) -> tuple[SystemFacts, GapMark]:
    """(the facts, how far the gaps have now been looked at)."""
    status = collection_status(ctx, now=now)
    probe = None
    found = pce_health.latest(ctx)
    if found is not None and found[0] >= now - PROBE_FRESH:
        failed = [r for r in found[1] if not r.ok]
        why = failed[-1] if failed else None  # the first failing probe ends the run: it is the last one
        probe = ProbeFact(found[0], tuple(r.name.value for r in failed), consecutive=pce_health.failing_streak(ctx),
                          category=why.category if why else "", detail_key=why.detail_key if why else "",
                          http_status=why.status if why else None, notes=why.notes if why else (),
                          since=pce_health.same_since(ctx))
    with ctx.flows().connect() as conn:
        lost, looked_at = _lost(conn, gaps, now)
        missing = ingest_state.open_gaps(conn)  # a read cut at the PCE's limit leaves as much out as one that failed
    with ctx.db() as conn:
        jobs = list_health(conn)
        states = alert_store.channel_state(conn)
    on = enabled_channels(ctx.settings.current().alerts.channels)
    warn = ctx.settings.current().collection.disk_free_warn_gb * _GIB
    return SystemFacts(
        probe=probe,
        sources=tuple(SourceFact(s.source, s.consecutive_failures, s.last_error, s.last_ok_at)
                      for s in status.sources if s.collected),
        new_gaps=tuple(GapFact(0, g.source, g.kind, g.window_start, g.window_end) for g in merged_gaps(lost)),
        jobs=tuple(JobFact(j.job_id, j.consecutive_failures, j.last_error, _running(j, now)) for j in jobs),
        disk_free_bytes=status.disk_free_bytes, disk_warn_bytes=warn, siem=_siem_facts(ctx, now),
        channels=tuple(ChannelFact(c, st["consecutive_failures"], st["last_error"],
                                   datetime.fromisoformat(st["last_ok_at"]) if st["last_ok_at"] else None)
                       for c in on if (st := states.get(c)) is not None and st["consecutive_failures"]),
        certificates=ctx.certificates, channels_on=tuple(on), pce_told=pce_told,
        missing=tuple(GapFact(g.id, g.source, g.kind, g.window_start, g.window_end) for g in missing),
    ), looked_at


def _running(j: JobHealth, now: datetime) -> int:
    """Minutes since the run going on began (one a stop cut off counts until the job starts again, seconds after)."""
    if j.last_finished_at is not None and j.last_finished_at >= j.last_started_at:
        return 0
    return max(0, int((now - j.last_started_at).total_seconds() // 60))


def _siem_facts(ctx: AppContext, now: datetime) -> tuple[SiemFact, ...]:
    if not ctx.settings.current().siem.enabled:
        return ()
    out = []
    for d in siem_status(ctx).destinations:
        if not d.enabled:
            continue
        failing = [x for x in d.sources if x.state == "failing"]
        down = [now - x.failing_since for x in d.sources
                if x.failing_since and x.last_error_at and x.last_error_at >= now - SIEM_TRYING]
        out.append(SiemFact(destination_id=d.id, destination=d.name,
                            pending=sum(x.pending or 0 for x in d.sources),
                            warn=ctx.settings.current().siem.backlog_warn_rows, dlq_full=d.dlq >= d.dlq_max,
                            failing=bool(failing), error=failing[0].last_error if failing else None,
                            down_minutes=int(max(down, default=timedelta(0)).total_seconds() // 60)))
    return tuple(out)


_MAIL_PROBLEMS = {"failed": "mail_failed", "skipped_no_smtp": "mail_no_smtp", "interrupted": "mail_interrupted"}


def report_facts(ctx: AppContext) -> tuple[tuple[ReportFact, ...], list[tuple[int, datetime]]]:
    """(the schedules' reports that went wrong among those not looked at yet, all of those looked at — each by id
    and creation time: the caller marks them once its alerts are recorded). A report is looked at once, when it is
    over: made or failed, and its email sent or not."""
    names = {s.id: s.name for s in ctx.settings.current().reports.schedules}
    with ctx.db() as conn:
        rows = report_store.unchecked_schedule_reports(conn)
    out = []
    for r in rows:
        sid = r.schedule_id or ""
        if r.status is ReportStatus.FAILED:
            problem, key, detail = "not_made", r.error_key or "", r.error_detail or ""
        elif r.email_status in _MAIL_PROBLEMS:
            problem, key, detail = _MAIL_PROBLEMS[r.email_status], "", r.email_detail or ""
        elif r.email_status == "sent" and r.email_detail:  # sent, but not to a recipient the server refused
            problem, key, detail = "mail_partial", "", r.email_detail
        else:
            continue
        out.append(ReportFact(report_id=r.id, schedule_id=sid, schedule=names.get(sid, sid),
                              report_type=r.report_type, problem=problem, error_key=key, detail=detail))
    return tuple(out), [(r.id, r.created_at) for r in rows]


def mark_reports_checked(ctx: AppContext, looked_at: list[tuple[int, datetime]]) -> None:
    with ctx.db() as conn:
        report_store.mark_checked(conn, looked_at)


def max_gap_id(ctx: AppContext) -> int:
    with ctx.flows().connect() as conn:
        return ingest_state.max_gap_id(conn)
