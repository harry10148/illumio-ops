"""What is wrong with a refused value, in the reader's words: a validation error as an i18n key and its numbers. The
value itself is never among them (bodies carry secrets). A reason with no words here falls back to the general ones."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

# the ValueError texts of the settings' validators (tests/web/test_invalid.py: each one is here)
_BY_TEXT: Mapping[str, str] = {
    "not a valid regular expression": "err_v_regex",
    "a rule needs a name": "err_v_required",
    "severity is required": "err_v_required",
    "an event type cannot be empty": "err_v_required",
    "a field path cannot be empty": "err_v_required",
    "must be an IP address or network": "err_v_network",
    "must be an absolute path": "err_v_absolute_path",
    "a CA bundle must be an absolute path": "err_v_absolute_path",
    "must be an http:// or https:// URL": "err_v_http_url",
    "must be an https:// URL": "err_v_https_url",
    "must be an http(s) address without a query or fragment, or empty": "err_v_http_url",
    "must be the numeric organization ID": "err_v_org_id",
    "a UTC offset must be less than 24 hours": "err_v_timezone",
    "must be 'local', 'UTC', 'UTC+N' or an IANA time zone name": "err_v_timezone",
    "rollup_days must be at least flow_days": "err_retention_order",
    "in full mode flow_days must be at least baseline_days": "err_retention_order",
    "archive retention_days must be 0 (keep) or at least flow_days and event_days": "err_archive_retention_short",
    "every entry must be a process name": "err_v_process",
    "every entry must be one address, not a network": "err_v_address",
    "every entry must be an IP address": "err_v_address",
    "each label key may be listed once": "err_v_repeated",
    "a port cannot be both added and removed": "err_v_port_both",
    "each port and protocol may be listed once": "err_v_repeated",
    "each value may be listed once": "err_v_repeated",
    "each format once": "err_v_repeated",
    "destination ids and names must be unique": "err_v_name_taken",
    "must not contain control characters": "err_v_control",
    "every recipient must be one email address": "err_v_email",
    "must be a host name or an address, without a scheme or path": "err_v_host",
    "a port or a protocol is required": "err_v_required",
    "to_port needs a port no larger than it": "err_v_port_range",
    "a process name cannot be empty": "err_v_required",
    "end must be after start": "err_v_end_after_start",
}
_INCOMPLETE = "an enabled channel needs "
_NUMBER_TYPES = {"int_parsing", "int_type", "int_from_float", "float_parsing", "float_type", "finite_number"}


def reason(errors: Sequence[Mapping[str, Any]]) -> tuple[str, dict[str, str]] | None:
    """The first error of a pydantic ValidationError (its errors()), as (message key, params); None: no words for it."""
    if not errors:
        return None
    e = errors[0]
    kind, ctx = str(e.get("type")), e.get("ctx") or {}
    if kind == "value_error":
        text = str(ctx.get("error", ""))
        if text.startswith(_INCOMPLETE):
            return "err_v_channel_incomplete", {"missing": text.removeprefix(_INCOMPLETE)}
        key = _BY_TEXT.get(text)
        return (key, {}) if key else None
    if kind == "missing" or (kind in ("string_too_short", "too_short") and int(ctx.get("min_length", 1)) <= 1):
        return "err_v_required", {}
    if kind in ("string_too_long", "too_long"):
        return "err_v_too_long", {"max": str(ctx.get("max_length"))}
    if kind in _NUMBER_TYPES:
        return "err_v_number", {}
    if kind == "greater_than_equal":
        return "err_v_min", {"min": f"{ctx.get('ge'):g}"}
    if kind == "less_than_equal":
        return "err_v_max", {"max": f"{ctx.get('le'):g}"}
    return None
