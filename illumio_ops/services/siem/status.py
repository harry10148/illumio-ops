"""What the SIEM page shows for each destination and source (P7): how far behind it is, what it sent last, what
failed, what the DLQ holds, what retention removed first, what it sent and failed in the last hour, 24 hours and 7
days — and, where a source cannot produce anything in the current collection mode, that it needs alert mode, never
"0, normal" (spec §6.4 lightweight table)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel

from illumio_ops.domain.values import CollectionMode, SiemFormat, SiemTransport
from illumio_ops.services.analysis.context import baseline_full
from illumio_ops.services.context import AppContext
from illumio_ops.services.siem import sources
from illumio_ops.settings.schema import SiemDestination
from illumio_ops.store import siem as store

SourceName = Literal["audit", "alerts", "detections", "detection_updates", "new_connections", "operations"]
SourceState = Literal["ok", "sending", "behind", "failing", "dlq_full", "waiting", "needs_alert_mode", "baseline_building",
                      "off"]
NEEDS_TRAFFIC = ("detections", "detection_updates", "new_connections")
TLS_TRANSPORTS = (SiemTransport.TLS, SiemTransport.HEC)


def tls_unverified(dest: SiemDestination) -> bool:
    """A TLS or HEC destination whose certificate is not checked: encrypted, but to whoever answers (5.x refused this
    under its production profile; v6 asks for a confirmation when it is turned off and keeps saying so)."""
    return dest.transport in TLS_TRANSPORTS and dest.verify_tls is False


class SiemSourceStatus(BaseModel):
    source: SourceName
    state: SourceState
    pending: int | None          # not sent yet (None: not started)
    sent: int
    dropped: int                 # deleted by retention before this destination sent them
    last_sent_at: datetime | None
    last_error: str | None
    last_error_at: datetime | None
    failing_since: datetime | None  # nothing went through since then (None: the last send did)
    head_attempts: int           # how often the record it is stuck at has failed (0: not stuck)


class SiemSends(BaseModel):
    sent: int                    # lines the destination took
    failed: int                  # send attempts that failed: once per run it was down, each line it refused


class SiemDestinationStatus(BaseModel):
    id: str
    name: str
    enabled: bool
    transport: SiemTransport
    format: SiemFormat
    host: str
    port: int
    tls_unverified: bool         # TLS or HEC without certificate verification (an explicit choice, shown as a warning)
    dlq: int
    dlq_max: int
    # Counted in 10-minute buckets: each window reaches back up to 10 minutes further than its name.
    last_hour: SiemSends
    last_24h: SiemSends
    last_7d: SiemSends
    success_rate_1h: float | None  # percent of the last hour's attempts that went through; None: nothing tried
    sources: list[SiemSourceStatus]


class SiemStatusView(BaseModel):
    enabled: bool
    lightweight: bool            # detections and traffic alerts are not produced; event alerts are
    baseline_full: bool
    baseline_days: int           # the baseline period a new connection is measured against
    backlog_warn_rows: int
    destinations: list[SiemDestinationStatus]


def _state(source: str, cur: store.Cursor | None, pending: int | None, *, on: bool, light: bool, full: bool,
           dlq_full: bool, warn: int) -> SourceState:
    if not on:
        return "off"
    if light and source in NEEDS_TRAFFIC:
        return "needs_alert_mode"
    if source == "new_connections" and not full:
        return "baseline_building"
    if cur is None:
        return "waiting"
    if dlq_full and cur.last_error == "dlq_full":
        return "dlq_full"
    if cur.head_attempts or cur.failing_since or (cur.last_error_at and (cur.last_sent_at is None or cur.last_error_at > cur.last_sent_at)):
        return "failing"
    if pending is not None and pending > warn:
        return "behind"
    # what waits for the next run: not "sent up to the latest" beside "27 not sent yet" (6.30.0)
    return "sending" if pending else "ok"


def _sends(window: dict[str, store.Sends], dest_id: str) -> SiemSends:
    got = window.get(dest_id)
    return SiemSends(sent=got.sent if got else 0, failed=got.failed if got else 0)


def _rate(w: SiemSends) -> float | None:
    tried = w.sent + w.failed
    return round(w.sent * 100 / tried, 1) if tried else None


def siem_status(ctx: AppContext, *, now: datetime | None = None, count_pending: bool = True) -> SiemStatusView:
    s = ctx.settings.current()
    light = s.collection.mode is CollectionMode.LIGHTWEIGHT
    full = not light and baseline_full(ctx)
    pce = s.pce
    at = (now or datetime.now(UTC)).astimezone(UTC)
    with ctx.db() as conn:
        cursors = store.cursors(conn)
        dlq = store.dlq_counts(conn)
        hour = store.sends_since(conn, at - timedelta(hours=1))
        day = store.sends_since(conn, at - timedelta(hours=24))
        week = store.sends_since(conn, at - timedelta(days=7))
    out = []
    for d in s.siem.destinations:
        on = s.siem.enabled and d.enabled
        rows = []
        for source in sources.cursor_sources(d):
            cur = cursors.get((d.id, source))
            if cur is not None and sources.SOURCES[source].pce_bound and (cur.pce_url, cur.org_id) != (pce.url, pce.org_id):
                cur = None  # another PCE's: starts over on the next tick
            pending = sources.pending(ctx, source, cur.last_id, d) if count_pending and cur is not None and on else None
            rows.append(SiemSourceStatus(
                source=source,  # type: ignore[arg-type]  # one of SourceName by sources.CURSOR_SOURCES
                state=_state(source, cur, pending, on=on, light=light, full=full,
                             dlq_full=dlq.get(d.id, 0) >= s.siem.dlq_max_per_dest, warn=s.siem.backlog_warn_rows),
                pending=pending, sent=cur.sent if cur else 0, dropped=cur.dropped if cur else 0,
                last_sent_at=cur.last_sent_at if cur else None, last_error=cur.last_error if cur else None,
                last_error_at=cur.last_error_at if cur else None,
                failing_since=cur.failing_since if cur else None, head_attempts=cur.head_attempts if cur else 0))
        out.append(SiemDestinationStatus(id=d.id, name=d.name, enabled=d.enabled, transport=d.transport,
                                         format=d.format, host=d.host, port=d.port, tls_unverified=tls_unverified(d),
                                         dlq=dlq.get(d.id, 0), dlq_max=s.siem.dlq_max_per_dest,
                                         last_hour=(h := _sends(hour, d.id)), last_24h=_sends(day, d.id),
                                         last_7d=_sends(week, d.id), success_rate_1h=_rate(h), sources=rows))
    return SiemStatusView(enabled=s.siem.enabled, lightweight=light, baseline_full=full,
                          baseline_days=s.collection.retention.baseline_days,
                          backlog_warn_rows=s.siem.backlog_warn_rows, destinations=out)
