"""Lets a caller learn what a settings change was, whoever made it on the way (the operator log's before and after):
SettingsStore.update notes each change it wrote, for the thread that started watching."""
from __future__ import annotations

from contextvars import ContextVar

from illumio_ops.settings.schema import Settings

Changed = tuple[Settings, Settings]  # before, after
_CHANGED: ContextVar[list[Changed] | None] = ContextVar("settings_changed", default=None)


def start() -> None:
    """From here on in this thread, until the next start."""
    _CHANGED.set([])


def note(before: Settings, after: Settings) -> None:
    found = _CHANGED.get()
    if found is not None:
        found.append((before, after))


def seen() -> list[Changed]:
    return list(_CHANGED.get() or [])
