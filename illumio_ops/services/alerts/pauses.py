"""Maintenance windows: while one runs, new alerts are recorded and not sent; when it ends each channel gets one
message about what was held back, and what still goes on (the PCE does not answer, a collection fails) is sent as it
would have been. The word that something reported before the window is over still goes out. A window always has an end:
one left on by mistake would be a console that says nothing. The SIEM and the reports' emails are not touched."""
from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from loguru import logger
from pydantic import BaseModel

from illumio_ops.domain.values import DeliveryStatus, Severity
from illumio_ops.services.alerts.channels import takes
from illumio_ops.services.context import AppContext
from illumio_ops.settings.schema import AlertChannels
from illumio_ops.store import alerts as alert_store
from illumio_ops.store import pauses as store

LONGEST = timedelta(days=7)
FURTHEST = timedelta(days=90)  # how far ahead one can be planned
PAST_SHOWN = 5
NOTE_MAX = 200


class PauseRefused(Exception):
    """Why a window was not saved (an i18n key), and the field it is about."""

    def __init__(self, reason: str, message_key: str, field: str | None = None) -> None:
        super().__init__(reason)
        self.reason, self.message_key, self.field = reason, message_key, field


class PauseView(BaseModel):
    id: int
    starts_at: datetime
    ends_at: datetime
    note: str
    keep_critical: bool   # critical alerts are sent all the same
    created_by: str
    ended_by: str | None  # who ended it before its time
    held: int             # alerts held back so far, on at least one channel
    version: int


class PausesView(BaseModel):
    running: PauseView | None
    upcoming: list[PauseView]
    past: list[PauseView]  # the latest PAST_SHOWN


def holds(pause: sqlite3.Row, severity: Severity | None) -> bool:
    return not (pause["keep_critical"] and severity is Severity.CRITICAL)


def held_back(conn: sqlite3.Connection, cfg: AlertChannels, channels: Sequence[str], severity: Severity,
              at: datetime) -> tuple[dict[str, DeliveryStatus], int | None]:
    """The channels an alert this severe does not go to now, with why, and the window that holds it (None: none does).
    A channel that takes only more severe alerts would not have had it: the window's end does not count it there."""
    kept = {c: DeliveryStatus.BELOW_SEVERITY for c in channels if not takes(cfg, c, severity)}
    pause = store.running(conn, at)
    if pause is None or not holds(pause, severity):
        return kept, None
    return {c: kept.get(c, DeliveryStatus.PAUSED) for c in channels}, int(pause["id"])


def sends_through(conn: sqlite3.Connection, severity: Severity, at: datetime) -> bool:
    """Whether a window runs that an alert this severe goes out of all the same."""
    pause = store.running(conn, at)
    return pause is not None and not holds(pause, severity)


def settle_pauses(ctx: AppContext, *, now: datetime) -> None:
    """Deal with the windows that are over, each once: send what still goes on, and say what was held back."""
    with ctx.db() as conn:
        over = store.to_settle(conn, now)
        for p in over:
            if not store.settle(conn, p["id"], now):
                continue
            released = alert_store.release_held(conn, p["id"], now)
            said = alert_store.say_held(conn, p["id"], now)
            logger.info("maintenance window {} is over: {} deliveries released, {} channels told what was held", p["id"],
                        released, said)


def _views(conn: sqlite3.Connection, rows: Sequence[sqlite3.Row]) -> list[PauseView]:
    held = alert_store.held_counts(conn, [r["id"] for r in rows])
    return [PauseView(id=r["id"], starts_at=datetime.fromisoformat(r["starts_at"]), ends_at=datetime.fromisoformat(r["ends_at"]),
                      note=r["note"], keep_critical=bool(r["keep_critical"]), created_by=r["created_by"],
                      ended_by=r["ended_by"], held=held.get(r["id"], 0), version=r["version"]) for r in rows]


def pauses(ctx: AppContext, *, now: datetime | None = None) -> PausesView:
    at = _now(now)
    with ctx.db() as conn:
        running = store.running(conn, at)
        return PausesView(running=_views(conn, [running])[0] if running is not None else None,
                          upcoming=_views(conn, store.upcoming(conn, at)),
                          past=_views(conn, store.past(conn, at, limit=PAST_SHOWN)))


def _now(now: datetime | None) -> datetime:
    return (now or datetime.now(UTC)).astimezone(UTC)


def _checked(starts_at: datetime, ends_at: datetime, at: datetime) -> tuple[datetime, datetime]:
    starts, ends = starts_at.astimezone(UTC), ends_at.astimezone(UTC)
    if ends <= at:
        raise PauseRefused("over", "pause_err_over", "ends_at")
    if ends <= starts:
        raise PauseRefused("order", "pause_err_order", "ends_at")
    if ends - starts > LONGEST:
        raise PauseRefused("too_long", "pause_err_too_long", "ends_at")
    if starts - at > FURTHEST:
        raise PauseRefused("too_far", "pause_err_too_far", "starts_at")
    return starts, ends


def create(ctx: AppContext, *, starts_at: datetime | None, ends_at: datetime, note: str, keep_critical: bool, by: str,
           now: datetime | None = None) -> None:
    """starts_at None, or a time already past: from now."""
    at = _now(now)
    starts, ends = _checked(max(starts_at or at, at), ends_at, at)
    with ctx.db() as conn:
        if store.create(conn, starts_at=starts, ends_at=ends, note=" ".join(note.split()), keep_critical=keep_critical, by=by, at=at) is None:
            raise PauseRefused("overlaps", "pause_err_overlaps")


def change(ctx: AppContext, pause_id: int, *, starts_at: datetime | None, ends_at: datetime, note: str, keep_critical: bool,
           version: int, now: datetime | None = None) -> None:
    """One that is running keeps its beginning, whatever starts_at says."""
    at = _now(now)
    with ctx.db() as conn:
        row = store.get(conn, pause_id)
        if row is None:
            raise LookupError(pause_id)
        if datetime.fromisoformat(row["ends_at"]) <= at:
            raise PauseRefused("ended", "pause_err_ended")
        if row["version"] != version:
            raise PauseRefused("changed", "pause_err_changed")
        began = datetime.fromisoformat(row["starts_at"])
        starts, ends = _checked(began if began <= at else max(starts_at or at, at), ends_at, at)
        if not store.change(conn, pause_id, starts_at=starts, ends_at=ends, note=" ".join(note.split()), keep_critical=keep_critical,
                            version=version, at=at):
            left = store.get(conn, pause_id)
            if left is not None and left["settled_at"] is not None:
                raise PauseRefused("ended", "pause_err_ended")
            changed = left is None or left["version"] != version
            raise PauseRefused("changed", "pause_err_changed") if changed else PauseRefused("overlaps", "pause_err_overlaps")


def end(ctx: AppContext, pause_id: int, *, by: str, now: datetime | None = None) -> None:
    """End one that runs, or take away one that has not begun."""
    at = _now(now)
    with ctx.db() as conn:
        if store.cancel(conn, pause_id, at=at) or store.end_now(conn, pause_id, by=by, at=at):
            return
        if store.get(conn, pause_id) is None:
            raise LookupError(pause_id)
        raise PauseRefused("ended", "pause_err_ended")
