"""Live sessions, kept server-side (in memory) so that logging out really ends one: the signed cookie alone would stay
valid until it expires if someone copied it. A restart therefore signs everyone out.

A session ends by itself when nobody has used it for the idle time, or at the longest time a sign-in lasts. Until 6.29.0
neither happened while a page was open: the frame asks for its status every minute, which renewed the cookie for ever.
"""
from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass
from typing import Literal

from flask import Flask, current_app, session

from illumio_ops.settings.schema import WebSettings

# A request the page makes by itself says so with this header; it does not count as use. Whoever holds the cookie can
# leave the header out, but could as well send any other request: it is not what keeps a session safe.
BACKGROUND_HEADER = "X-Illumio-Ops-Background"
# How long after the password was typed (at sign-in, or when asked again) an operation of web.stepup runs without asking.
CONFIRMED_FOR = 600
# An ended session is remembered this long past its end, so that the page can say why it is gone.
REMEMBER_ENDED = 86_400
_KEY = "illumio_ops_sessions"
_lock = threading.Lock()  # request threads add, drop and scan sessions

EndReason = Literal["idle", "lifetime"]


def clock() -> float:
    """Seconds that only go forward: a clock set back must not keep a session alive."""
    return time.monotonic()


@dataclass
class Live:
    issued: float
    used: float
    confirmed: float
    ended: EndReason | None = None


def _all(app: Flask | None = None) -> dict[str, Live]:
    live: dict[str, Live] = (app or current_app).extensions.setdefault(_KEY, {})
    return live


def _mine() -> Live | None:
    sid = session.get("sid")
    return _all().get(sid) if isinstance(sid, str) else None


def start(web: WebSettings) -> None:
    """A fresh session for the browser that has just signed in; the one it held ends."""
    now = clock()
    live = _all()
    with _lock:
        live.pop(session.get("sid", ""), None)
        session.clear()  # no fixation: a fresh session for every sign-in
        for sid in [s for s, x in live.items() if now - x.issued > web.session_lifetime_seconds + REMEMBER_ENDED]:
            del live[sid]
        sid = secrets.token_urlsafe(24)
        live[sid] = Live(issued=now, used=now, confirmed=now)
    session["sid"] = sid
    session.permanent = True


def end() -> None:
    with _lock:
        _all().pop(session.get("sid", ""), None)
    session.clear()


def end_others() -> None:
    mine = session.get("sid", "")
    live = _all()
    with _lock:
        for sid in [s for s in live if s != mine]:
            del live[sid]


def check(web: WebSettings) -> EndReason | None:
    """Ends this browser's session when its time is up. The reason when this very call ended it (said once)."""
    now = clock()
    with _lock:
        x = _mine()
        if x is None or x.ended is not None:
            return None
        if now - x.issued >= web.session_lifetime_seconds:
            x.ended = "lifetime"
        elif now - x.used >= web.idle_timeout_minutes * 60:
            x.ended = "idle"
        return x.ended


def is_live() -> bool:
    x = _mine()
    return x is not None and x.ended is None


def ended() -> EndReason | None:
    x = _mine()
    return x.ended if x is not None else None


def use() -> None:
    x = _mine()
    if x is not None:
        x.used = clock()


def confirm() -> None:
    x = _mine()
    if x is not None:
        x.confirmed = clock()


def is_confirmed() -> bool:
    x = _mine()
    return x is not None and clock() - x.confirmed < CONFIRMED_FOR


def left(web: WebSettings) -> tuple[int, EndReason]:
    """Seconds until this session ends if nobody uses it, and what ends it."""
    x = _mine()
    if x is None:
        return 0, "idle"
    now = clock()
    idle = x.used + web.idle_timeout_minutes * 60 - now
    lifetime = x.issued + web.session_lifetime_seconds - now
    return (max(0, int(lifetime)), "lifetime") if lifetime <= idle else (max(0, int(idle)), "idle")
