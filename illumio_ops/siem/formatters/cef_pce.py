"""CEF that mirrors the PCE's own syslog export (`cef_pce`).

Evidence: tests/siem/fixtures/pce_native_cef_pairs.json — real pairs joined on
event_href between the ops cache and pce.lab.local's syslog (PCE 26.2.20,
2026-09-11), plus a 3,000-line scan of the PCE stream in Graylog.  Every
rule below that the scan could not observe is marked ASSUMPTION.

Why a second CEF formatter instead of changing `cef`: the Signature ID
changes shape (event_type.status), severities change, and empty values
(`outcome=`) are emitted on purpose — any SOC rule written against the old
line would break, so the old line stays available.

Values: the PCE escapes nothing (`suser=NT AUTHORITY\\SYSTEM` verbatim) and its cs2/cs4 carry JSON. v6 escapes
'\\' and '=' as the CEF spec says (P7 security review: an unescaped ' act=blocked' in a label forges a key), so a spec
parser reads back the PCE's own values; CR/LF are flattened, and `|` only matters in the header.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from illumio_ops.siem.fit import CS_LIMIT, NAME_LIMIT, TEXT_LIMIT, clean, cut, fit_json
from illumio_ops.siem.formatters.base import Formatter
from illumio_ops.siem.formatters.ops import ops_cef
from illumio_ops.siem.records import SiemRecord

# audit: info→1 / warning→3 / err→4 observed; the rest are ASSUMPTION
# (monotone fill between observed points, never observed on a real PCE).
_AUDIT_SEVERITY = {
    "debug": 0, "info": 1, "informational": 1, "notice": 2,
    "warning": 3, "warn": 3, "err": 4, "error": 4,
    "critical": 5, "crit": 5, "alert": 6, "emerg": 7, "emergency": 7,
}
_PROTO = {6: "tcp", 17: "udp", 1: "icmp"}
# resource_changes is not sent unbounded.  Observed on PCE 26.2.20 (fixture
# pairs): cs2 carries the first 3,995 characters; the remainder is appended
# after cs1 as `cs3=<rest> cs3Label=resource_changes_2` (7,420-char case);
# when even two chunks cannot hold it (10,338-char case) every entry goes
# out without its `changes` key.  A third chunk was never observed —
# ASSUMPTION that the PCE stops at two; what does not fit then loses its last entries, whole JSON, and says so.
_CS2_CHUNK = CS_LIMIT


def _clean(value: object) -> str:
    return clean(value).replace("\r", " ").replace("\n", " ")


def _clean_value(value: object) -> str:
    """An extension value in the graylog dialect: '\\' and '=' escaped as the CEF spec says, line breaks flattened.
    The PCE escapes nothing (its lines are not parsed as CEF on arrival); a value with ' act=blocked' in a label or
    description would then forge a key in the SIEM (P7 security review). A spec parser reads the same value back."""
    return _clean(value).replace("\\", "\\\\").replace("=", "\\=")


def _escape_arcsight(value: object) -> str:
    """CEF extension-value escaping per the ArcSight spec: backslash, equals,
    and line breaks.  ArcSight unescapes on parse, so cs2/cs4 JSON comes out
    clean on the other side."""
    value = clean(value).replace("\\", "\\\\").replace("=", "\\=")
    return value.replace("\r", "\\r").replace("\n", "\\n")


def _rt_epoch_ms(ts: str) -> str:
    dt = _parse_ts(ts)
    return str(int(dt.timestamp() * 1000)) if dt else ""


def _header_field(value: str) -> str:
    return cut(_clean(value), NAME_LIMIT)[0].replace("\\", "\\\\").replace("|", "\\|")


def _title(sig: str) -> str:
    words = [w for w in sig.replace(".", " ").replace("_", " ").split() if w]
    return " ".join(w[:1].upper() + w[1:].lower() for w in words)


def _header(sig: str, name: str, sev: int, version: str) -> str:
    return f"CEF:0|Illumio|PCE|{_header_field(version)}|{_header_field(sig)}|{_header_field(name)}|{sev}|"


def _parse_ts(ts: str) -> datetime | None:
    if not ts:
        return None
    if ts.endswith("Z"):
        ts = ts[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(ts)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _rt_audit(ts: str) -> str:
    """PCE writes `Sep 11 2026 09:05:05.941 +0000`.  We drop the ` +0000`:
    Graylog's CEF codec (7.1, verified 2026-09-12 by sending both forms to
    the illumio-ops input) silently discards the whole line when rt carries
    a zone suffix, while the millisecond form parses to the right instant.
    The PCE never hits this because its lines arrive through a syslog input
    that does not parse CEF at all.  Value is UTC either way."""
    dt = _parse_ts(ts)
    if dt is None:
        return ""
    return dt.strftime("%b %d %Y %H:%M:%S.") + f"{dt.microsecond // 1000:03d}"


def _compact_json(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _resource_changes_chunks(rc: list[Any]) -> tuple[str, str, bool, bool]:
    """(cs2 value, cs3 continuation, whether each entry's changes were left out, whether more was) following the PCE's
    own chunking: it drops the changes too, and says nothing of it."""
    text, slimmed, short = _compact_json(rc), False, False
    if len(text) > 2 * _CS2_CHUNK:
        slim = [{k: v for k, v in e.items() if k != "changes"} if isinstance(e, dict) else e for e in rc]
        slimmed = slim != rc
        text, short = fit_json(slim, 2 * _CS2_CHUNK)
    return text[:_CS2_CHUNK], text[_CS2_CHUNK:], slimmed, short


def _href_tail(href: object) -> str:
    return str(href or "").rstrip("/").rsplit("/", 1)[-1]


def _actor(created_by: object) -> tuple[str, str]:
    """(duid, duser). duid == "" means omit the key."""
    cb = created_by if isinstance(created_by, dict) else {}
    if "system" in cb or not cb:
        return "", "system"
    if isinstance(cb.get("user"), dict):
        u = cb["user"]
        return _href_tail(u.get("href")), str(u.get("username") or u.get("name") or "")
    if isinstance(cb.get("agent"), dict):
        agent = cb["agent"]
        ven = cb.get("ven") if isinstance(cb.get("ven"), dict) else {}
        return _href_tail((ven or {}).get("href") or agent.get("href")), str(agent.get("hostname") or "")
    for key in ("container_cluster", "service_account"):
        if isinstance(cb.get(key), dict):
            return _href_tail(cb[key].get("href")), str(cb[key].get("name") or "")
    return "", "system"


def _first(*values: Any) -> Any:
    for v in values:
        if v is not None:
            return v
    return None


def _labels_obj(labels: object) -> dict[str, str]:
    if isinstance(labels, dict):
        return {str(k): str(v) for k, v in labels.items() if k and v}
    out: dict[str, str] = {}
    for lbl in labels if isinstance(labels, list) else []:
        if isinstance(lbl, dict) and lbl.get("key") and lbl.get("value"):
            out[str(lbl["key"])] = str(lbl["value"])
    return out


class PceNativeCEFFormatter(Formatter):
    """PCE-shaped CEF in two dialects.

    graylog  — byte-for-byte the PCE's own line except rt's zone suffix
               (Graylog's CEF codec drops lines that carry it); values are
               not escaped; empty-valued keys are kept (`outcome=`).
    arcsight — same keys, order and Signature IDs, but rt as epoch
               milliseconds (unambiguous, no device-timezone guessing),
               values escaped per the CEF spec, empty-valued keys omitted,
               plus act (the action part of event_type) last on the line,
               so the action has a key of its own.
               ArcSight limits cs1-cs6 to 4,000 characters, which is exactly
               why the PCE chunks resource_changes at 3,995 (see
               _resource_changes_chunks); the chunking is shared.
    """

    DIALECTS = ("graylog", "arcsight")

    def __init__(self, *, pce_fqdn: str = "", pce_version: str = "unknown",
                 dialect: str = "graylog") -> None:
        if dialect not in self.DIALECTS:
            raise ValueError(f"unknown CEF dialect {dialect!r}")
        self._pce_fqdn = pce_fqdn
        self._pce_version = pce_version or "unknown"
        self._dialect = dialect
        self._arcsight = dialect == "arcsight"
        self._v = _escape_arcsight if self._arcsight else _clean_value

    def _kv(self, ext: list[str], key: str, value: object, limit: int = 2 * _CS2_CHUNK) -> None:
        """Append key=value; the arcsight dialect skips empty values. Only a value the PCE keeps short by itself is
        cut here (a name, an address): what can be long says when it was."""
        text = "" if value is None else cut(clean(value), limit)[0]
        if text == "" and self._arcsight:
            return
        ext.append(f"{key}={self._v(text)}")

    # ── audit events ────────────────────────────────────────────────────
    def format_event(self, event: dict[str, Any]) -> str:
        event_type = str(event.get("event_type") or "unknown")
        status = event.get("status")
        sig = f"{event_type}.{status}" if status else event_type
        sev = _AUDIT_SEVERITY.get(str(event.get("severity") or "info").lower(), 1)
        head = _header(sig, _title(sig), sev, self._pce_version)

        dvchost = str(event.get("pce_fqdn") or self._pce_fqdn)
        action = event.get("action") if isinstance(event.get("action"), dict) else None
        src_ip = (action or {}).get("src_ip")
        dst = src_ip if src_ip and src_ip != "FILTERED" else dvchost
        duid, duser = _actor(event.get("created_by"))

        ext: list[str] = []
        short: list[str] = []  # what was cut
        rt = _rt_epoch_ms(str(event.get("timestamp") or "")) if self._arcsight else _rt_audit(str(event.get("timestamp") or ""))
        if rt:
            ext.append(f"rt={rt}")
        self._kv(ext, "dvchost", dvchost, TEXT_LIMIT)
        if duid:
            self._kv(ext, "duid", duid, TEXT_LIMIT)
        self._kv(ext, "duser", duser, TEXT_LIMIT)
        self._kv(ext, "dst", dst, TEXT_LIMIT)
        self._kv(ext, "outcome", status or "", TEXT_LIMIT)
        ext.append("cat=audit_events")
        if action is not None:
            if action.get("api_endpoint") is not None:
                request, was = cut(clean(action["api_endpoint"]), TEXT_LIMIT)
                self._kv(ext, "request", request)
                short += ["request"] if was else []
            if action.get("api_method") is not None:
                self._kv(ext, "requestMethod", action["api_method"], TEXT_LIMIT)
            if action.get("http_status_code") is not None:
                self._kv(ext, "reason", action["http_status_code"], TEXT_LIMIT)
        rc = event.get("resource_changes") or []
        cs2, cs3, slimmed, was = _resource_changes_chunks(rc) if rc else ("", "", False, False)
        # The line that is to be the PCE's own keeps to it: what the PCE leaves out unsaid is left out unsaid.
        short += ["resource_changes"] if was or (slimmed and self._arcsight) else []
        self._kv(ext, "cs2", cs2)
        if cs2 or not self._arcsight:
            ext.append("cs2Label=resource_changes")
        notes = event.get("notifications") or []
        cs4, was = fit_json(notes) if notes else ("", False)
        short += ["notifications"] if was else []
        self._kv(ext, "cs4", cs4)
        if cs4 or not self._arcsight:
            ext.append("cs4Label=notifications")
        ext.append("cn2=2")
        ext.append("cn2Label=schema-version")
        ext.append("cs1Label=event_href")
        self._kv(ext, "cs1", event.get("href") or event.get("pce_event_id") or "", TEXT_LIMIT)
        if cs3:
            self._kv(ext, "cs3", cs3)
            ext.append("cs3Label=resource_changes_2")
        if short:
            ext += [f"flexString1={','.join(short)}", "flexString1Label=truncated_fields"]
        if self._arcsight:
            # The action is otherwise only inside the Signature ID (event_type.status, whose status part is absent
            # when the PCE leaves it null), so a SIEM had to cut it out of the header. act (deviceAction) carries the
            # part of event_type after the resource. Last on the line so no earlier key moves; not cs5, which this
            # product's own events use for facts. Not in the graylog dialect, which stays the PCE's own line.
            self._kv(ext, "act", event_type.split(".", 1)[-1], TEXT_LIMIT)
        return head + " ".join(ext)

    def format_ops(self, rec: SiemRecord) -> str:
        """Every CEF format sends this product's own events in its own CEF (device illumio-ops), cef_pce included."""
        return ops_cef(rec)
