"""The fields a forwarded line may carry: what SOC rules are written against (docs/guide/v6-siem-east-west.md lists
them), and the check every line passes before it is sent. The check reads the finished line with a parser of its own, as
a receiver would, never what the formatter meant to write: a line that does not hold goes to the DLQ with the reason,
and a renamed or invented field stops the tests.

A field is added here and in the guide. One that is there is not renamed, and does not change its meaning."""
from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from illumio_ops.domain.values import SiemFormat

# A UDP datagram holds 65,507 bytes; the fields' own limits keep a line well under it.
MAX_LINE_BYTES = 65_000

OPS_CEF_REQUIRED = frozenset({"rt", "externalId", "cat"})
OPS_CEF = OPS_CEF_REQUIRED | {
    "msg", "src", "shost", "dst", "dhost", "dpt", "proto", "act", "suser", "sproc", "start", "end", "dvchost",
    "cs1", "cs1Label", "cs2", "cs2Label", "cs3", "cs3Label", "cs4", "cs4Label", "cs5", "cs5Label", "cs6", "cs6Label",
    "flexString1", "flexString1Label", "flexString2", "flexString2Label"}
AUDIT_CEF_REQUIRED = frozenset({"cat", "cn2"})
AUDIT_CEF = AUDIT_CEF_REQUIRED | {
    "rt", "dvchost", "duid", "duser", "dst", "outcome", "request", "requestMethod", "reason", "cn2Label", "act",
    "cs1", "cs1Label", "cs2", "cs2Label", "cs3", "cs3Label", "cs4", "cs4Label", "flexString1", "flexString1Label"}
OPS_JSON_REQUIRED: Mapping[str, type] = {"source": str, "kind": str, "id": int, "external_id": str, "time": str,
                                         "signature": str}
OPS_JSON: Mapping[str, type] = {
    **OPS_JSON_REQUIRED, "name": str, "severity": str, "summary": str, "src_ip": str, "src_host": str, "src_href": str,
    "src_labels": dict, "dst_ip": str, "dst_host": str, "dst_href": str, "dst_labels": dict, "port": int, "proto": str,
    "decision": str, "user": str, "process_name": str, "link": str, "first_seen": str, "last_seen": str, "facts": dict, "pce_fqdn": str, "truncated_fields": list}
AUDIT_JSON_REQUIRED: Mapping[str, type] = {"event_type": str}
AUDIT_JSON: Mapping[str, type] = {
    **AUDIT_JSON_REQUIRED, "timestamp": str, "pce_fqdn": str, "severity": str, "status": str, "pce_event_id": str,
    "suser": str, "src_ip": str, "request_method": str, "request": str, "http_status_code": int,
    "resource_changes": str, "resource_changes_total": int, "truncated_fields": list}
# Labels of the cs fields that hold JSON. resource_changes continues in cs3 when it is long: only the two together do.
_JSON_LABELS = frozenset({"src_labels", "dst_labels", "facts", "notifications"})

_FIELD = r"((?:[^|\\]|\\.)*)"
_HEADER = re.compile(rf"CEF:0\|{_FIELD}\|{_FIELD}\|{_FIELD}\|{_FIELD}\|{_FIELD}\|(\d+)\|", re.DOTALL)
_KEY = re.compile(r"(?:^| )([A-Za-z][A-Za-z0-9]*)=")
_SYSLOG = re.compile(r"<\d{1,3}>1 \d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z \S+ \S+ \S+ \S+ - ")


class BadLine(ValueError):
    """The line does not hold to the contract; the message says how, and holds nothing of the line's values."""


def parse_cef(line: str) -> tuple[tuple[str, ...], dict[str, str]]:
    """(vendor, product, version, signature, name, severity), extension fields unescaped."""
    m = _HEADER.match(line)
    if m is None:
        raise BadLine("not a CEF header")
    ext = line[m.end():]
    marks = [(k.start(1), k.end(), k.group(1)) for k in _KEY.finditer(ext)]
    out: dict[str, str] = {}
    for i, (_, start, key) in enumerate(marks):
        end = marks[i + 1][0] - 1 if i + 1 < len(marks) else len(ext)
        if key in out:
            raise BadLine(f"{key} is there twice")
        raw = ext[start:end]
        if re.search(r"(?<!\\)(?:\\\\)*=", raw):
            raise BadLine(f"an unescaped = in {key}")
        out[key] = re.sub(r"\\(.)", lambda x: {"n": "\n", "r": "\r"}.get(x.group(1), x.group(1)), raw)
    return tuple(re.sub(r"\\(.)", r"\1", g) for g in m.groups()), out


def check_line(line: str, fmt: SiemFormat, *, audit: bool) -> None:
    """Raises BadLine. audit: a relayed PCE event, else one of this product's own."""
    try:
        size = len(line.encode("utf-8"))
    except UnicodeEncodeError:
        raise BadLine("not UTF-8") from None
    if size > MAX_LINE_BYTES:
        raise BadLine(f"{size} bytes, more than {MAX_LINE_BYTES}")
    if "\n" in line or "\r" in line:
        raise BadLine("a line break")
    body = line
    if fmt in (SiemFormat.SYSLOG_CEF, SiemFormat.SYSLOG_JSON, SiemFormat.SYSLOG_CEF_PCE):
        m = _SYSLOG.match(line)
        if m is None:
            raise BadLine("not an RFC 5424 header")
        body = line[m.end():]
    if fmt in (SiemFormat.JSON, SiemFormat.SYSLOG_JSON):
        _check_json(body, AUDIT_JSON if audit else OPS_JSON, AUDIT_JSON_REQUIRED if audit else OPS_JSON_REQUIRED)
    else:
        _check_cef(body, AUDIT_CEF if audit else OPS_CEF, AUDIT_CEF_REQUIRED if audit else OPS_CEF_REQUIRED)


def _check_json(body: str, fields: Mapping[str, type], required: Mapping[str, type]) -> None:
    try:
        out: Any = json.loads(body)
    except ValueError:
        raise BadLine("not JSON") from None
    if not isinstance(out, dict):
        raise BadLine("not a JSON object")
    _names(set(out), set(fields), set(required))
    for key, value in out.items():
        if not isinstance(value, fields[key]) or isinstance(value, bool):
            raise BadLine(f"{key} is not {fields[key].__name__}")


def _check_cef(body: str, fields: frozenset[str], required: frozenset[str]) -> None:
    _, out = parse_cef(body)
    _names(set(out), set(fields), set(required))
    for key, value in out.items():
        if out.get(f"{key}Label") in _JSON_LABELS and value:
            try:
                json.loads(value)
            except ValueError:
                raise BadLine(f"{key} ({out[f'{key}Label']}) is not whole JSON") from None


def _names(there: set[str], fields: set[str], required: set[str]) -> None:
    if there - fields:
        raise BadLine(f"unknown field {', '.join(sorted(there - fields))}")
    if required - there:
        raise BadLine(f"no {', '.join(sorted(required - there))}")
