"""What every forwarded line holds to, whatever its format: no character that breaks a receiver, no field or line without
an end, and a JSON field that is always whole JSON. What had to be left out is said on the line (truncated_fields): a SOC
must see that a list is not all of it."""
from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

# ArcSight's CEF field sizes, which other receivers follow: cs* 4,000 (the PCE cuts its own at 3,995), msg and host names
# 1,023, the header's name 512.
CS_LIMIT = 3995
TEXT_LIMIT = 1023
NAME_LIMIT = 512
CUT = "…"
# C0 and C1 controls but line breaks and tabs, which each format writes its own way; the Unicode line ends some
# receivers split a line at; and lone surrogates, which UTF-8 cannot carry (one stopped its record from being sent).
_UNSAFE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]")


def clean(value: object) -> str:
    """The value as text a receiver can take: an unsafe character becomes U+FFFD, a tab a space."""
    return _UNSAFE.sub("\ufffd", str(value)).replace("\t", " ")


def clean_tree(value: Any) -> Any:
    """The same for every key and text inside a JSON value."""
    if isinstance(value, str):
        return clean(value)
    if isinstance(value, Mapping):
        return {clean(k): clean_tree(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [clean_tree(v) for v in value]
    return value


def cut(text: str, limit: int) -> tuple[str, bool]:
    return (text, False) if len(text) <= limit else (text[:limit - 1] + CUT, True)


def compact(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)


def fit_json(obj: Any, limit: int = CS_LIMIT) -> tuple[str, bool]:
    """Compact JSON of at most `limit` characters, always whole: long texts are cut first, then the longest list or
    object inside loses its last items until the rest fits. (text, whether anything was left out)"""
    tree = clean_tree(obj)
    text = compact(tree)
    if len(text) <= limit:
        return text, False
    tree = _short_texts(tree, max(16, limit // 20))
    while len(text := compact(tree)) > limit:
        parts = _largest(tree)
        if not parts:  # nothing left to take from: a limit no JSON fits
            return "{}" if isinstance(tree, dict) else "[]", True
        for part in parts:
            # In proportion, so a list of 100,000 is not written 100,000 times; always at least one.
            drop = max(1, min(len(part) // 2, len(part) * (len(text) - limit) // len(text)))
            if isinstance(part, list):
                del part[-drop:]
            else:
                for key in list(part)[-drop:]:
                    del part[key]
    return text, True


def _short_texts(value: Any, limit: int) -> Any:
    if isinstance(value, str):
        return cut(value, limit)[0]
    if isinstance(value, dict):
        return {cut(k, limit)[0]: _short_texts(v, limit) for k, v in value.items()}
    return [_short_texts(v, limit) for v in value] if isinstance(value, list) else value


def _largest(tree: Any) -> list[list[Any] | dict[str, Any]]:
    """The lists and objects with the most items, all those about as long as the longest (300 objects of 300 fields are
    shortened together: one at a time took eleven seconds)."""
    found: list[list[Any] | dict[str, Any]] = []
    queue = [tree]
    while queue:
        node = queue.pop()
        if isinstance(node, list | dict) and node:
            found.append(node)
            queue.extend(node.values() if isinstance(node, dict) else node)
    most = max(map(len, found), default=0)
    return [node for node in found if len(node) * 10 >= most * 9]
