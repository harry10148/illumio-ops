"""Sending alerts: every minute, the deliveries that are due, one message per channel. A failure is retried after 1,
5 and then every 15 minutes until the alert is GIVE_UP_AFTER old (until 6.27.0 the third failure was final: a mail
server down for eight minutes lost every alert of those minutes); a channel that failed three times in a row rests for
5 minutes, and resting costs no attempt (5.x LINE, 2026-07-24 review B2). Once a channel takes a message again, what
waits for it goes with the next run. A message the receiver will not take is sent again alert by alert, so one alert
it objects to does not hold back the others. No channel's trouble stops the ones after it. Every outcome stays on the
alert — 5.x's alert retry queue had no reader at all."""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from loguru import logger
from pydantic import BaseModel

from illumio_ops.domain.values import (
    SEVERITY_ORDER,
    ChannelKind,
    DeliveryStatus,
    Language,
    Severity,
)
from illumio_ops.services.alerts.channels import (
    SendResult,
    enabled_channels,
    scrub,
    send,
)
from illumio_ops.services.alerts.messages import (
    AlertView,
    Held,
    alert_view,
    console_url,
    display_zone,
    held_of,
    recovery_of,
    render,
)
from illumio_ops.services.alerts.pauses import settle_pauses
from illumio_ops.services.context import AppContext
from illumio_ops.settings.schema import AlertChannels
from illumio_ops.store import alerts as store
from illumio_ops.store import pauses

DUE_LIMIT = 200
BACKOFF = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=15))  # the last one repeats
GIVE_UP_AFTER = timedelta(hours=24)  # an alert a day old is history: it stays on the alerts page, marked failed
SPLIT_AFTER = 3   # a refused message is taken apart once an alert in it has failed this often
SPLIT_MAX = 20    # alerts sent one by one in a run
CHANNEL_STRIKES = 3
CHANNEL_REST = timedelta(minutes=5)

Item = tuple[int, int, int]  # delivery, alert, attempts so far


def _said(delivery: sqlite3.Row, alert: sqlite3.Row, held: Held | None) -> AlertView:
    """What a delivery says: its alert, that what the alert reported is over, or what a maintenance window held back."""
    view = alert_view(alert)
    if delivery["about"] == "recovery":
        return replace(view, over=recovery_of(alert))
    if held is not None:
        return replace(view, held=held, severity=max(held.severities, key=SEVERITY_ORDER.index, default=view.severity))
    return replace(view, released=delivery["pause_id"] is not None)


def _news_since(delivery: sqlite3.Row, alert: sqlite3.Row, windows: Mapping[int, sqlite3.Row | None]) -> datetime:
    window = windows.get(delivery["pause_id"])
    if window is not None:
        return datetime.fromisoformat(window["ends_at"])
    return datetime.fromisoformat(alert["recovered_at" if delivery["about"] == "recovery" else "fired_at"])


class DispatchRun(BaseModel):
    sent: int
    failed: int
    waiting: int


def run_dispatch(ctx: AppContext, *, now: datetime | None = None) -> DispatchRun:
    at = (now or datetime.now(UTC)).astimezone(UTC)
    s = ctx.settings.current()
    enabled = set(enabled_channels(s.alerts.channels))
    settle_pauses(ctx, now=at)
    with ctx.db() as conn:
        due = store.due_deliveries(conn, at, limit=DUE_LIMIT)
        states = store.channel_state(conn)
        rows = {r["id"]: r for r in store.alerts_by_id(conn, sorted({d["alert_id"] for d in due}))}
        about = {d["id"]: d for d in due}
        windows = {p: pauses.get(conn, p) for p in {d["pause_id"] for d in due if d["pause_id"] is not None}}
        held = {d["id"]: held_of(w, store.held(conn, d["pause_id"], d["channel"])) for d in due
                if d["about"] == "pause" and (w := windows.get(d["pause_id"])) is not None}
        nothing = {i for i, h in held.items() if not h.total}
        store.forget_deliveries(conn, sorted(nothing))
    by_channel: dict[str, list[Item]] = defaultdict(list)
    for d in due:
        if d["id"] not in nothing:
            by_channel[d["channel"]].append((d["id"], d["alert_id"], d["attempts"]))
    for items in by_channel.values():  # first, what a window held: a message with no room left leaves out the last ones
        items.sort(key=lambda item: about[item[0]]["about"] != "pause")
    out = DispatchRun(sent=0, failed=0, waiting=0)
    lang, link = s.display.language, console_url(s.pce)
    tz, label = display_zone(s.display)
    for channel, items in sorted(by_channel.items()):
        ids = [i for i, _, _ in items]
        if channel not in enabled:
            with ctx.db() as conn:
                store.mark_deliveries(conn, ids, status=DeliveryStatus.FAILED, attempts_add=0, next_attempt_at=None,
                                      sent_at=None, error="channel_disabled")
            out.failed += len(ids)
            continue
        state = states.get(channel)
        if state is not None and state["cooldown_until"] and datetime.fromisoformat(state["cooldown_until"]) > at:
            out.waiting += len(ids)
            continue
        strikes, kind = state["consecutive_failures"] if state is not None else 0, ChannelKind(channel)

        def attempt(some: Sequence[Item], kind: ChannelKind = kind) -> SendResult:
            try:
                views = [_said(about[i], rows[a], held.get(i)) for i, a, _ in some]
                return send(kind, s.alerts.channels,
                            render(views, kind, lang=lang, tz=tz, tz_label=label, console_url=link,
                                   gui_base=s.reports.gui_external_url))
            except Exception as exc:  # noqa: BLE001 — one alert or channel must not stop the ones after it; logged below
                return SendResult(ok=False, error=scrub(f"{type(exc).__name__}: {exc}", s.alerts.channels)[:300],
                                  refused=True)

        # when each became something to say: a recovery is as old as the recovery, however long the trouble was
        # and what a maintenance window held as old as the window's end, however long that was
        fired = {i: _news_since(about[i], rows[a], windows) if a in rows else at for i, a, _ in items}
        result = attempt(items)
        if result.refused and len(items) > 1 and max(n for _, _, n in items) + 1 >= SPLIT_AFTER:
            sent, failed = _one_by_one(ctx, channel, items, attempt, fired, at, strikes)
        else:
            _record(ctx, channel, items, result, fired, at, strikes)
            sent, failed = (len(ids), 0) if result.ok else (0, len(ids))
        if failed:
            logger.warning("alert channel {} failed: {}", channel, result.error)
        elif result.error:
            logger.warning("alert channel {}: sent, but refused for {}", channel, result.error)
        out.sent += sent
        out.failed += failed
    return out


def _one_by_one(ctx: AppContext, channel: str, items: Sequence[Item], attempt: Callable[[Sequence[Item]], SendResult],
                fired: dict[int, datetime], at: datetime, strikes: int) -> tuple[int, int]:
    """The receiver would not take the message: each alert (the oldest SPLIT_MAX) on its own. When it takes some, the
    ones it refuses are what it objects to and are final; when it takes none, it is the channel (a wrong target), and
    all of them wait. (sent, failed)"""
    tried = [(item, attempt([item])) for item in items[:SPLIT_MAX]]
    taken = [(item, r) for item, r in tried if r.ok]
    if not taken:
        _record(ctx, channel, items, tried[0][1], fired, at, strikes)
        return 0, len(items)
    with ctx.db() as conn:
        _taken(conn, channel, taken, at)
        for item, r in tried:
            if r.refused:
                store.mark_deliveries(conn, [item[0]], status=DeliveryStatus.FAILED, attempts_add=1,
                                      next_attempt_at=None, sent_at=None, error=r.error)
            elif not r.ok:  # a timeout, a rate limit: this one waits as any other failure does
                _wait(conn, [item], r, fired, at)
    return len(taken), len(tried) - len(taken)  # those not tried are still due: the next run


def _taken(conn: sqlite3.Connection, channel: str, done: Sequence[tuple[Item, SendResult]], at: datetime) -> None:
    """The channel took these. A result's error is who did not get it: kept on the delivery and on the channel."""
    for error in {r.error for _, r in done}:
        store.mark_deliveries(conn, [i for (i, _, _), r in done if r.error == error], status=DeliveryStatus.SENT,
                              attempts_add=1, next_attempt_at=None, sent_at=at, error=error)
    store.save_channel_state(conn, channel, consecutive_failures=0, cooldown_until=None,
                             last_error=next((r.error for _, r in done if r.error), None), last_ok_at=at)
    store.make_due(conn, channel, at)


def _wait(conn: sqlite3.Connection, items: Sequence[Item], result: SendResult, fired: dict[int, datetime],
          at: datetime) -> None:
    by_next: dict[tuple[bool, int], list[int]] = defaultdict(list)
    for delivery, _, attempts in items:
        wait = min(attempts, len(BACKOFF) - 1)
        by_next[(at + BACKOFF[wait] - fired[delivery] > GIVE_UP_AFTER, wait)].append(delivery)
    for (final, wait), ids in by_next.items():
        store.mark_deliveries(conn, ids, status=DeliveryStatus.FAILED if final else DeliveryStatus.PENDING,
                              attempts_add=1, next_attempt_at=None if final else at + BACKOFF[wait],
                              sent_at=None, error=result.error)


def _record(ctx: AppContext, channel: str, items: Sequence[Item], result: SendResult, fired: dict[int, datetime],
            at: datetime, strikes: int) -> None:
    with ctx.db() as conn:
        if result.ok:
            _taken(conn, channel, [(i, result) for i in items], at)
            return
        _wait(conn, items, result, fired, at)
        strikes += 1
        store.save_channel_state(conn, channel, consecutive_failures=strikes,
                                 cooldown_until=at + CHANNEL_REST if strikes >= CHANNEL_STRIKES else None,
                                 last_error=result.error, last_ok_at=None)


def send_test(ctx: AppContext, channel: ChannelKind, *, cfg: AlertChannels | None = None) -> SendResult:
    """A fixed test message to one channel, with these (possibly unsaved) settings. No alert or delivery is recorded;
    one that goes through with the saved settings ends the channel's rest."""
    s = ctx.settings.current()
    channels = cfg or s.alerts.channels
    lang: Language = s.display.language
    view = AlertView(id=0, rule_name="", pack_key="alert_test_rule", severity=Severity.LOW, subject_key="test",
                     fired_at=datetime.now(UTC), late=False, message_key="alert_test_message", params={}, facts={},
                     confidence={})
    tz, label = display_zone(s.display)
    result = send(channel, channels, render([view], channel, lang=lang, tz=tz, tz_label=label, console_url=None))
    if result.ok and getattr(channels, channel.value) == getattr(s.alerts.channels, channel.value):
        with ctx.db() as conn:
            store.channel_put_right(conn, channel.value, datetime.now(UTC), refused=result.error)
    return result
