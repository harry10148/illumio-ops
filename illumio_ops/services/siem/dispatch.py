"""Sending to SIEM destinations (spec §6.5 SIEM 轉送, P7): every tick, each enabled destination reads each of its
sources after its cursor, formats, sends and moves the cursor. At least once: a crash between a send and the cursor
write sends that batch again.

A destination that cannot be reached (connection refused, timeout, a 5xx) stops for this tick at the record that
failed — the rest of the batch is not tried, so they are not charged a failure (5.x circuit breaker) — and the next
tick starts there again. When the same record has failed max_retries times in a row, the next one is tried: if it goes
through, the first is what fails and goes to the DLQ, so one record a peer always drops cannot hold a destination
forever; if it fails too, the destination is down and nothing goes to the DLQ (5.x moved a record there every
max_retries ticks of an outage). A record nothing comes after goes anyway once it has failed STUCK_FACTOR times that
often while the destination took something else within the hour. A record the destination refuses for good (HTTP
4xx other than those below, a datagram too large) goes to the DLQ at once and the batch goes on. A destination that
does not let us in or has no such endpoint (HTTP 401, 403, 404: an expired HEC token) refuses every record alike: it is
held like one that cannot be reached and nothing goes to the DLQ (until 6.27.0 every record did, and the page called the
source up to date). One harmless line tells it from a proxy that answers so to a record's content. A full DLQ holds the source where it is (passing records over would lose all of them): nothing is
dropped, nothing after the held record is sent ahead of it (a probe would send it again once the cursor moves), the
status page shows the source as held by a full DLQ, the log says so and the SIEM backlog system alert fires; it goes
on by itself once the DLQ has room (a resend, a purge, or its retention). Each line sent and each failed attempt is
counted for the status page's last hour, 24 hours and 7 days. Nothing here holds a database connection while
sending: a slow SIEM never keeps a PCE switch waiting."""
from __future__ import annotations

import errno
import json
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import requests
from loguru import logger
from pydantic import BaseModel

from illumio_ops.domain.values import SiemFormat, SiemSource
from illumio_ops.services.context import AppContext
from illumio_ops.services.siem import sources
from illumio_ops.settings.schema import Settings, SiemDestination
from illumio_ops.siem.contract import check_line
from illumio_ops.siem.formatters.base import Formatter
from illumio_ops.siem.formatters.factory import formatter_for
from illumio_ops.siem.records import SiemRecord
from illumio_ops.siem.transports.base import Transport
from illumio_ops.siem.transports.factory import transport_for
from illumio_ops.store import siem as store

BUDGET_SHARE = 0.8          # of the tick: the next tick never starts behind this one
# A record nothing comes after that failed this many times max_retries goes to the DLQ (a lone record a peer always
# drops must not hold the destination forever) — if the destination took something within RECENT_UP.
STUCK_FACTOR = 10
RECENT_UP = timedelta(hours=1)
PROBE = 3          # later records tried to tell a record that fails from a destination that is down
HARD_FACTOR = 100  # past max_retries × this, the head goes to the DLQ whatever the probes say (~8 h at the defaults)
SYSLOG_HOST = "illumio-ops"  # the syslog host of this product's own events
IDENTITY_TTL = 3600.0
TransportFactory = Callable[[SiemDestination], Transport]

_RUN_LOCK = threading.Lock()
_identity: dict[str, tuple[float, str]] = {}


class SourceRun(BaseModel):
    sent: int = 0
    quarantined: int = 0
    error: str | None = None
    unreachable: bool = False   # the destination failed: its other sources wait for the next tick
    dlq_full: bool = False
    started: bool = False       # a new cursor was placed at the newest record
    switched: bool = False      # the PCE was switched during the run: nothing more is sent


class SiemRun(BaseModel):
    destinations: dict[str, dict[str, SourceRun]] = {}
    skipped: bool = False       # another run was still going


def _status(exc: BaseException) -> int | None:
    return exc.response.status_code if isinstance(exc, requests.HTTPError) and exc.response is not None else None


def shut_out(exc: BaseException) -> bool:
    """The destination seems to refuse us, whatever the record: not signed in, not allowed, no such endpoint. A proxy
    before it can answer the same to one record's content: _lets_us_in tells."""
    return _status(exc) in (401, 403, 404)


def _lets_us_in(transport: Transport, fmt: Formatter, at: datetime) -> bool:
    """Whether the destination takes a line that holds nothing of ours to object to. Not the next records: whoever can
    cause one event a proxy objects to can cause any number of them."""
    rec = SiemRecord(kind="test", record_id=int(at.timestamp()), time=at, signature="test", name="illumio-ops",
                     summary="illumio-ops: connection check")
    try:
        transport.send_record(fmt.format_record(rec), at.timestamp())
        transport.finish_batch()
    except Exception as exc:  # noqa: BLE001 — refused too, or it cannot be reached
        logger.debug("SIEM connection check failed: {}", exc)
        return False
    return True


def permanent(exc: BaseException) -> bool:
    """A refusal of this record sending again will not change: HTTP 4xx (not 408 timeout, 429 rate limit or a refusal
    of every record alike), a datagram too large."""
    code = _status(exc)
    if code is not None:
        return 400 <= code < 500 and code not in (408, 429) and not shut_out(exc)
    return isinstance(exc, OSError) and exc.errno == errno.EMSGSIZE


def _pce_version(ctx: AppContext, s: Settings) -> str:
    """The PCE's version for cef_pce's header (the PCE's own line carries it); asked at most hourly, 'unknown' when
    the PCE does not answer — it never stops forwarding."""
    url = s.pce.url
    hit = _identity.get(url)
    if hit and time.monotonic() - hit[0] < IDENTITY_TTL:
        return hit[1]
    version = "unknown"
    try:
        with ctx.pce_client(s.pce) as client:
            body = client.request("GET", "/product_version", org_scoped=False, timeout=10).json()
            if isinstance(body, dict) and body.get("version"):
                version = str(body["version"])
    except Exception as exc:  # noqa: BLE001 — the header is cosmetic: forwarding goes on without it
        logger.warning("SIEM: the PCE version for cef_pce could not be read ({}); the header says unknown", exc)
    _identity[url] = (time.monotonic(), version)
    return version


def _formatter(ctx: AppContext, s: Settings, dest: SiemDestination) -> Formatter:
    pce_native = dest.format in (SiemFormat.CEF_PCE, SiemFormat.SYSLOG_CEF_PCE, SiemFormat.CEF, SiemFormat.SYSLOG_CEF)
    version = _pce_version(ctx, s) if pce_native and SiemSource.AUDIT in dest.sources else "unknown"
    return formatter_for(dest.format, pce_fqdn=urlsplit(s.pce.url).hostname or "", pce_version=version,
                         host=SYSLOG_HOST)


def sent_as(dest: SiemDestination) -> str:
    """What a stored line was made for: a DLQ resend to a destination changed since (masking on, another host, another
    format) is not made — the line would carry what the destination now asks to leave out (P7 security review)."""
    return json.dumps([dest.transport.value, dest.host, dest.port, dest.format.value, dest.mask_pii])


def _event_time(rec: SiemRecord) -> float:
    return rec.time.timestamp()


def run_siem(ctx: AppContext, *, now: datetime | None = None, budget_seconds: float | None = None,
             transport_factory: TransportFactory = transport_for,
             clock: Callable[[], float] = time.monotonic) -> SiemRun:
    if not _RUN_LOCK.acquire(blocking=False):
        return SiemRun(skipped=True)
    try:
        s = ctx.settings.current()
        if not s.siem.enabled:
            return SiemRun()
        deadline = clock() + (budget_seconds if budget_seconds is not None else s.siem.tick_seconds * BUDGET_SHARE)
        gen = ctx.flows().generation  # noted with the settings snapshot: a PCE switch after it stops the run
        out = SiemRun()
        # Those that take what they are sent go first: one that does not answer uses up its time and more.
        with ctx.db() as conn:
            down = {c.destination_id for c in store.cursors(conn).values() if c.failing_since is not None}
        enabled = sorted((d for d in s.siem.destinations if d.enabled), key=lambda d: d.id in down)
        for i, dest in enumerate(enabled):
            # An even share of what is left: a destination with a large backlog cannot starve the ones after it.
            share = clock() + max(0.0, deadline - clock()) / (len(enabled) - i)
            out.destinations[dest.name] = _run_destination(ctx, s, dest, share, transport_factory, clock, now, gen)
        return out
    finally:
        _RUN_LOCK.release()


def _run_destination(ctx: AppContext, s: Settings, dest: SiemDestination, deadline: float,
                     factory: TransportFactory, clock: Callable[[], float], now: datetime | None,
                     gen: int) -> dict[str, SourceRun]:
    results: dict[str, SourceRun] = {}
    try:
        transport = factory(dest)
        fmt = _formatter(ctx, s, dest)
    except Exception as exc:  # noqa: BLE001 — a destination that cannot be set up (a CA file gone) waits, said
        at = (now or datetime.now(UTC)).astimezone(UTC)
        with ctx.db() as conn:
            for source in sources.cursor_sources(dest):
                store.note_error(conn, dest.id, source, f"setup: {exc}", at)
        return {source: SourceRun(error=f"setup: {exc}", unreachable=True) for source in sources.cursor_sources(dest)}
    try:
        names = sources.cursor_sources(dest)
        for i, source in enumerate(names):
            share = clock() + max(0.0, deadline - clock()) / (len(names) - i)
            r = _run_source(ctx, s, dest, source, transport, fmt, share, clock, now, gen)
            results[source] = r
            if r.unreachable or r.switched:
                break
    finally:
        try:
            transport.close()
        except Exception as exc:  # noqa: BLE001 — closing a broken connection: nothing left to deliver
            logger.debug("SIEM destination {} close: {}", dest.name, exc)
    return results


def _dlq_full(ctx: AppContext, s: Settings, dest: SiemDestination) -> bool:
    with ctx.db() as conn:
        return store.dlq_count(conn, dest.id) >= s.siem.dlq_max_per_dest


def _held(ctx: AppContext, dest: SiemDestination, source: str, rec: SiemRecord, at: datetime) -> None:
    """The record should go to the DLQ and there is no room: the source waits at it, and says so."""
    with ctx.db() as conn:
        store.note_error(conn, dest.id, source, "dlq_full", at)
    logger.error("SIEM destination {} ({}): the DLQ is full, so {} is held and nothing after it is sent; resend or "
                 "purge DLQ lines to go on", dest.name, source, rec.external_id)


def _quarantine(ctx: AppContext, s: Settings, dest: SiemDestination, source: str, rec: SiemRecord, payload: str,
                error: str, attempts: int, at: datetime, *, failed_now: bool = False) -> bool:
    """Into the DLQ; False (nothing written, the record held) when the destination's DLQ is full. failed_now: this
    run's attempt at it failed and is counted here (a head's failures are counted by record_failure)."""
    with ctx.db() as conn:
        if failed_now:
            store.record_sends(conn, dest.id, at, failed=1)
        there = store.in_dlq(conn, dest.id, source, rec.record_id, rec.time)
        full = store.dlq_count(conn, dest.id) >= s.siem.dlq_max_per_dest
    if there:  # set aside already, in a batch that then did not arrive
        return True
    if full:
        _held(ctx, dest, source, rec, at)
        return False
    with ctx.db() as conn:
        store.quarantine(conn, destination_id=dest.id, source=source, record_id=rec.record_id,
                         external_id=rec.external_id, event_time=rec.time, payload=payload, sent_as=sent_as(dest),
                         error=error, attempts=attempts, at=at)
        # Said on the source too: with nothing sent after it, "up to date" would be the page's word for all refused.
        store.note_error(conn, dest.id, source, error, at)
    logger.warning("SIEM destination {}: {} moved to the DLQ ({})", dest.name, rec.external_id, error)
    return True


def _skips(records: list[SiemRecord], head: SiemRecord, probed: SiemRecord) -> bool:
    """Whether records lie between the head and the probe that went through: then the cursor moves past the head
    only, and those are sent (or fail on their own) from the next tick — the probe goes again with them."""
    return any(head.record_id < r.record_id < probed.record_id for r in records)


def _recently_up(ctx: AppContext, dest: SiemDestination, at: datetime) -> bool:
    with ctx.db() as conn:
        sent = [c.last_sent_at for (d, _), c in store.cursors(conn).items() if d == dest.id and c.last_sent_at]
    return any(t >= at - RECENT_UP for t in sent)


def _next_goes_through(transport: Transport, fmt: Formatter, records: list[SiemRecord],
                       head: SiemRecord, kind: SiemFormat) -> SiemRecord | None:
    """Tell a record that keeps failing from a destination that is down: send the next ones, up to PROBE. The first
    that goes through is returned (the head is what fails); none: the destination is down, nothing goes to the DLQ
    (a SIEM down for a day would otherwise fill it with records that only waited)."""
    for nxt in [r for r in records if r.record_id > head.record_id][:PROBE]:
        try:
            line = fmt.format_record(nxt)
            check_line(line, kind, audit=nxt.kind == "audit")
            transport.send_record(line, _event_time(nxt))
            transport.finish_batch()
        except Exception as exc:  # noqa: BLE001 — this one fails too: try the next
            logger.debug("SIEM probe {} failed too: {}", nxt.external_id, exc)
            continue
        return nxt
    return None


def _run_source(ctx: AppContext, s: Settings, dest: SiemDestination, source: str, transport: Transport,
                fmt: Formatter, deadline: float, clock: Callable[[], float], now: datetime | None,
                gen: int) -> SourceRun:
    pce = s.pce
    run = SourceRun()
    with ctx.db() as conn:
        cur = store.get_cursor(conn, dest.id, source)
    if cur is None or (cur.pce_url, cur.org_id) != (pce.url, pce.org_id):
        # New, or counting another PCE's ids: what is stored now is history (spec §7) — start after it.
        keeps = cur is not None and not sources.SOURCES[source].pce_bound
        newest = cur.last_id if keeps and cur is not None else sources.newest_id(ctx, source)
        with ctx.db() as conn:
            store.start_cursor(conn, dest.id, source, pce_url=pce.url, org_id=pce.org_id, last_id=newest)
        return SourceRun(started=True)
    last = cur.last_id
    floor = cur.floor_time
    read = sources.SOURCES[source].read
    let_in: bool | None = None
    while clock() < deadline:
        records = read(ctx, s, last, dest.batch_size, dest)  # its connection is closed again before anything is sent
        if not records:
            if floor is not None and last > 0:
                # Caught up with what the first cycles after the upgrade stored: the floor goes, so an event that
                # arrives late with an old timestamp (a VEN reconnecting) is not taken for one 5.x sent.
                with ctx.db() as conn:
                    store.set_floor(conn, dest.id, source, None)
            break
        if ctx.flows().generation != gen:  # a PCE switch: these may be either PCE's, said as the run's PCE
            run.switched = True
            return run
        at = (now or datetime.now(UTC)).astimezone(UTC)
        consumed, sent, failure = last, 0, None
        payloads: dict[int, str] = {}
        whole: Exception | None = None  # what the batch as a whole met: none of it counts as sent (at least once)
        for rec in records:
            if clock() >= deadline:  # out of time mid-batch: what went out is advanced, the rest waits
                break
            if floor is not None and rec.time <= floor:  # 5.x sent it before the upgrade: passed over
                consumed = rec.record_id
                continue
            try:
                payload = fmt.format_record(rec)
                check_line(payload, dest.format, audit=rec.kind == "audit")
            except Exception as exc:  # noqa: BLE001 — a record that cannot be formatted must not stop the rest
                if not _quarantine(ctx, s, dest, source, rec, repr(rec)[:4000], f"format: {exc}", 1, at,
                                   failed_now=True):
                    run.dlq_full = True
                    break
                run.quarantined += 1
                consumed = rec.record_id
                continue
            payloads[rec.record_id] = payload
            try:
                transport.send_record(payload, _event_time(rec))
            except Exception as exc:  # noqa: BLE001 — classified below; the cursor stays on it
                if transport.batches and not transport.each:  # the events gathered before this one, not this one
                    whole = exc
                    break
                if shut_out(exc) and let_in is None:
                    let_in = _lets_us_in(transport, fmt, at)  # asked once a run
                if permanent(exc) or (shut_out(exc) and let_in):
                    if not _quarantine(ctx, s, dest, source, rec, payload, f"refused: {exc}", 1, at,
                                       failed_now=True):
                        run.dlq_full = True
                        break
                    run.quarantined += 1
                    consumed = rec.record_id
                    continue
                failure = (rec, str(exc) or type(exc).__name__)
                break
            sent += 1
            consumed = rec.record_id
        if sent and whole is None:
            try:
                transport.finish_batch()
            except OSError as exc:
                whole = exc
        if whole is not None:
            first = next(r for r in records if r.record_id in payloads)
            # Refused as a whole, or for the last time before its first record would be taken for the one at fault:
            # once more, one by one, to learn which it is.
            last_try = cur.head_id == first.record_id and cur.head_attempts + 1 >= dest.max_retries
            if transport.batches and not transport.each and (last_try or permanent(whole) or shut_out(whole)):
                transport.each = True
                continue
            failure = (first, f"delivery_unconfirmed: {whole}")
            consumed = max([last, *(r.record_id for r in records if r.record_id < first.record_id)])
            sent = 0
        with ctx.db() as conn:
            if not store.advance(conn, dest.id, source, pce_url=pce.url, org_id=pce.org_id, last_id=consumed,
                                 sent=sent, at=at):
                return run  # the PCE was switched while the batch was out: its cursors start over
        run.sent += sent
        last = consumed
        transport.each = False
        if run.dlq_full:
            run.error = "dlq_full"
            return run
        if failure is not None:
            head, error = failure
            if let_in is False:  # no record is at fault, and none is charged: it waits for the token or address
                with ctx.db() as conn:
                    store.record_sends(conn, dest.id, at, failed=1)
                    store.note_error(conn, dest.id, source, error, at)
                run.error, run.unreachable = error, True
                logger.warning("SIEM destination {} ({}): it does not let us in: {}", dest.name, source, error)
                return run
            with ctx.db() as conn:
                attempts = store.record_failure(conn, dest.id, source, head_id=head.record_id, error=error, at=at)
            run.error, run.unreachable = error, True
            logger.warning("SIEM destination {} ({}): send failed at {} (attempt {}): {}", dest.name, source,
                           head.external_id, attempts, error)
            # The cap only for a record nothing comes after, at a destination that took something within the hour:
            # with a later record the probe decides, and with no recent success it may as well be an outage.
            stuck = attempts >= dest.max_retries * HARD_FACTOR or (
                attempts >= dest.max_retries * STUCK_FACTOR
                and not read(ctx, s, head.record_id, 1, dest) and _recently_up(ctx, dest, at))
            if not stuck and attempts < dest.max_retries:
                return run
            if _dlq_full(ctx, s, dest):
                # No room for the head: a probe that goes through would be sent again once the cursor can move.
                _held(ctx, dest, source, head, at)
                run.dlq_full, run.error = True, "dlq_full"
                return run
            ahead = [r for r in records if r.record_id > head.record_id]
            if not stuck and len(ahead) < PROBE:  # a small batch: read ahead to probe
                ahead = read(ctx, s, head.record_id, PROBE, dest)
            probed = None if stuck else _next_goes_through(transport, fmt, ahead, head, dest.format)
            if stuck or probed is not None:
                # A record after it went through (or it failed far too often): this one is what fails. The probed
                # record was sent; any between them are tried again from the next tick.
                nxt = probed
                payload = payloads.get(head.record_id) or fmt.format_record(head)
                if _quarantine(ctx, s, dest, source, head, payload, error, attempts, at):
                    run.quarantined += 1
                    run.sent += 0 if nxt is None else 1
                    with ctx.db() as conn:
                        store.advance(conn, dest.id, source, pce_url=pce.url, org_id=pce.org_id,
                                      last_id=head.record_id if nxt is None or _skips(ahead, head, nxt)
                                      else nxt.record_id, sent=0 if nxt is None else 1, at=at)
                else:
                    run.dlq_full = True
            return run
        if len(records) < dest.batch_size or consumed < records[-1].record_id:
            break
    return run
