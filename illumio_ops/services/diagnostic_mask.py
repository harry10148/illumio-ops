"""One vocabulary per export. Never write the lookup table to disk."""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from collections.abc import Iterator
from ipaddress import ip_address
from itertools import groupby
from typing import Any
from urllib.parse import quote, quote_plus, urlsplit

from illumio_ops.domain.event_catalog import catalog
from illumio_ops.settings.schema import Settings
from illumio_ops.settings.secrets import LIST_SECRET_FIELDS, MASK, SECRET_FIELDS

_URL = re.compile(r"""\b([a-zA-Z][\w+.-]{0,30}://)([^\s/?#"'<>]*)([^\s?#"'<>]*)(?:\?[^\s#"'<>]*)?(?:#[^\s"'<>]*)?""")
_MAIL = r"(?<![\w.+%-])[\w.+%-]+@[\w.-]+\w"
_V4 = r"(?:\d{1,3}\.){3}\d{1,3}"
_V6 = rf"(?:[a-fA-F0-9]{{0,4}}:){{2,8}}(?:{_V4}|[a-fA-F0-9]{{0,4}})"
# A name of two parts or more, as DNS has them. The product's own dotted words look the same: its modules and files, the
# PCE's event types.
_SHAPED = r"[a-zA-Z0-9_](?:[\w-]*[a-zA-Z0-9_])?(?:\.[a-zA-Z0-9_](?:[\w-]*[a-zA-Z0-9_])?)*\.(?:[a-zA-Z][a-zA-Z_]{1,40}|xn--[a-zA-Z0-9-]+)"
# Endings of its files: none of them a domain's, and those that are (.py, .sh, .zip) only within a path.
_PROGRAMS = frozenset({"py", "sh", "zip"})
_FILES = frozenset({"json", "sqlite", "log", "gz", "tar", "txt", "html", "pdf", "csv", "xlsx", "pem", "crt", "key", "service"})
_EVENTS = frozenset(e.event_type for e in catalog())


_SECTIONS = {name: set(getattr(f.annotation, "model_fields", ())) for name, f in Settings.model_fields.items()}


def _own_word(name: str) -> bool:
    """Only what is exactly one of those: a mail server may be called email.corp.example, and email is a module too."""
    first, second = name.split(".")[:2]
    if name in _EVENTS or first == "illumio_ops" or second in _SECTIONS.get(first, ()):
        return True
    module, _, attribute = name.rpartition(".")
    return name in sys.modules or (module in sys.modules and hasattr(sys.modules[module], attribute))


_SECRET_KEYS = {p.split(".")[-1] for p in SECRET_FIELDS} | {k for _, k in LIST_SECRET_FIELDS}


NAME_KEYS = ("name", "username", "title", "value")  # what somebody typed: a rule's, a schedule's, a destination's, a label's


def fields_of(data: Any, parent: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, str):
                yield ("webhook_url" if key == "url" and parent == "webhook" else key), value
            elif key == "values" and isinstance(value, list):
                for item in value:
                    if isinstance(item, str):
                        yield "value", item
            else:
                yield from fields_of(value, key)
    elif isinstance(data, list):
        for item in data:
            yield from fields_of(item)


def recover(raw: str) -> dict[str, Any]:
    """Even a truncated file can contain complete credentials echoed in the logs."""
    try:
        return {"settings": json.loads(raw)}
    except ValueError:
        result = []
        for key, value in re.findall(r'"(\w+)"\s*:\s*("(?:[^"\\]|\\.)*")', raw):
            try:
                result.append({"webhook_url" if key == "url" else key: json.loads(value)})
            except ValueError:
                continue
        return {"parts": result}


def _alternatives(values: set[str]) -> str:
    return "|".join(map(re.escape, sorted(values, key=len, reverse=True))) or "(?!)"


def _known_names(hosts: set[str], names: set[str]) -> str:
    # Sorting across both sets matters when a rule name starts with a host name.
    words = sorted((w for w in hosts | names if len(w) >= 3), key=lambda w: (-len(w), w in hosts, w))
    # Keep adjacent hosts inside the same case-insensitive group so the regex compiler
    # can factor out common prefixes in large inventories.
    parts = []
    for host, group in groupby(words, key=hosts.__contains__):
        pattern = "|".join(map(re.escape, group))
        parts.append(f"(?i:{pattern})" if host else pattern)
    return "|".join(parts) or "(?!)"


def _safe_url(match: re.Match[str]) -> str:
    scheme, authority, path = match.groups()
    return scheme + authority.rsplit("@", 1)[-1] + path


class Mask:
    def __init__(self, settings: Any, hosts: set[str], names: set[str], keep_names: bool):
        self.keep = keep_names
        self.secrets: set[str] = set()
        self.tokens: dict[tuple[str, str], str] = {}
        self.counts: Counter[str] = Counter()
        for key, value in fields_of(settings):
            if not value:
                continue
            if key in _SECRET_KEYS and key != "url":
                self._secret(value)
            if key in NAME_KEYS:
                names.add(value)
            if key == "host":
                hosts.add(value)
            if "://" in value:
                try:
                    host = urlsplit(value).hostname
                    if host:
                        hosts.add(host)
                except ValueError:
                    pass
        self.hosts = {h.lower() for h in hosts if h}
        self.names = names - {""}
        # Strip credentials before parsing URLs, including a webhook whose path is itself a token.
        self.credentials = re.compile(_alternatives(self.secrets))
        # Whole words; the user name "illumio" is no part of the product's own (/opt/illumio-ops).
        known = rf"(?<!\w)(?!illumio-ops(?![\w-]))(?P<name>{_known_names(self.hosts, self.names)})(?!\w)"
        self.known = re.compile(known)
        phrases = {n for n in self.names if len(n) >= 3 and not re.fullmatch(r"[\w.-]+", n)}  # "acme.example Taipei payroll"
        # What can be longest comes first, so that a name is replaced whole: "acme-dc01.corp.example" also where only
        # "acme" is known. An address in a log is a host whether or not anything here knows it (a PCE from before a
        # switch, a destination since removed): after a scheme, as requests writes it (host='...'), or by its shape.
        self.pattern = re.compile(
            rf"(?<!\w)(?P<phrase>{_alternatives(phrases)})(?!\w)|(?P<mail>{_MAIL})|(?<!\w)(?P<ip>{_V6}|{_V4})(?!\w)"
            rf"|(?:(?<=://)|(?<=host=')|(?<=host=\"))(?P<host>[\w-]+(?:\.[\w-]+)*)"
            rf"|(?<![\w.-])(?P<shaped>{_SHAPED})(?![\w-]|\.[\w-])|{known}"
        )

    def _secret(self, value: str) -> None:
        self.secrets.update(
            (
                value,
                quote(value, safe=""),
                quote(value),
                quote_plus(value),
                json.dumps(value)[1:-1],
                json.dumps(value, ensure_ascii=False)[1:-1],
            )
        )

    def token(self, kind: str, value: str) -> str:
        key = (kind, value)
        if key not in self.tokens:
            self.counts[kind] += 1
            self.tokens[key] = f"{kind}-{self.counts[kind]}"
        return self.tokens[key]

    def replace(self, match: re.Match[str]) -> str:
        value = match[0]
        if match.lastgroup == "ip":
            try:
                addr = ip_address(value)
            except ValueError:
                return value
            if str(addr) in ("127.0.0.1", "::1"):
                return value
            return self.token("ip", str(addr)) + (".private" if addr.is_private else ".public")
        if match.lastgroup == "shaped" and value.lower() not in self.hosts:
            if _own_word(value):
                return value
            ending = value.rpartition(".")[2].lower()
            if ending in _FILES or (ending in _PROGRAMS and match.string[:match.start()].endswith("/")):
                return self.known.sub(self.replace, value)  # a file: "settings.json", but also "web01.log"
        if match.lastgroup in ("host", "shaped") or (match.lastgroup == "name" and value.lower() in self.hosts):
            return value if value.lower() == "localhost" else self.token("host", value.lower())
        return self.token("name" if match.lastgroup in (None, "phrase") else str(match.lastgroup), value)

    def text(self, value: str) -> str:
        value = _URL.sub(_safe_url, self.credentials.sub(MASK, value))
        return value if self.keep else self.pattern.sub(self.replace, value)

    def data(self, value: Any) -> Any:
        if isinstance(value, dict):
            return {k: self.data(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.data(v) for v in value]
        if isinstance(value, str):
            if not self.keep and len(value) < 3:
                if value.lower() in self.hosts:
                    return self.token("host", value.lower())
                if value in self.names:
                    return self.token("name", value)
            return self.text(value)
        return value
