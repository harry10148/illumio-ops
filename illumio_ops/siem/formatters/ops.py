"""This product's own events as CEF and as JSON (P7 defines them; spec §6.5 leaves the fields to P7).

CEF: the device is illumio-ops, never the PCE — a SOC must not attribute a detection to the PCE (the cef_pce header
names the PCE only for the audit events it relays). Always the ArcSight dialect (escaped values, rt in epoch
milliseconds: Graylog drops an rt with a zone suffix, 5.x 2026-09-12). Labels and facts go as whole JSON in cs fields.
Every field has a limit (siem.fit): what was cut is named in flexString1 (truncated_fields), the facts in cs6 too."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from illumio_ops import __version__
from illumio_ops.domain.values import Severity
from illumio_ops.siem.fit import (
    CS_LIMIT,
    NAME_LIMIT,
    TEXT_LIMIT,
    clean,
    compact,
    cut,
    fit_json,
)
from illumio_ops.siem.records import Endpoint, SiemRecord

JSON_FACTS_LIMIT = 16_000  # JSON has no field size of its own; the line keeps an end
CEF_SEVERITY = {None: 1, Severity.LOW: 3, Severity.MEDIUM: 5, Severity.HIGH: 8, Severity.CRITICAL: 10}
PROTO_NAMES = {6: "tcp", 17: "udp", 1: "icmp"}


def _ms(value: datetime | None) -> str:
    return str(int(value.timestamp() * 1000)) if value else ""


def _iso(value: datetime | None) -> str | None:
    return value.isoformat().replace("+00:00", "Z") if value else None


def _head(value: str) -> str:
    return value.replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("=", "\\=").replace("\r", "\\r").replace("\n", "\\n")


def proto_name(proto: int | None) -> str:
    return "" if proto is None else PROTO_NAMES.get(proto, str(proto))


def ops_cef(rec: SiemRecord) -> str:
    sev = CEF_SEVERITY.get(rec.severity, 1)
    ext: list[str] = []
    short: list[str] = []  # what was cut

    def kv(key: str, value: object, limit: int = TEXT_LIMIT) -> None:
        text, was = cut(clean("" if value is None else value), limit)
        if text:
            ext.append(f"{key}={_escape(text)}")
        if was:
            short.append(key)

    def labelled(key: str, label: str, text: str, was: bool = False) -> None:
        if text:
            ext.extend((f"{key}={_escape(text)}", f"{key}Label={label}"))
        if was:
            short.append(label)

    name, was_cut = cut(clean(rec.name or rec.signature), NAME_LIMIT)
    if was_cut:
        short.append("name")
    head = f"CEF:0|Illumio|illumio-ops|{_head(__version__)}|{_head(clean(rec.signature))}|{_head(name)}|{sev}|"
    kv("rt", _ms(rec.time))
    kv("externalId", rec.external_id)
    kv("cat", f"illumio_ops_{rec.kind}")
    kv("msg", rec.summary)
    src, dst = rec.src or Endpoint(), rec.dst or Endpoint()
    kv("src", src.ip)
    kv("shost", src.host)
    kv("dst", dst.ip)
    kv("dhost", dst.host)
    kv("dpt", rec.port)
    kv("proto", proto_name(rec.proto))
    kv("act", rec.decision)
    kv("suser", rec.user)
    kv("sproc", rec.process)
    kv("start", _ms(rec.first_seen))
    kv("end", _ms(rec.last_seen))
    kv("dvchost", rec.pce_fqdn)
    labelled("cs1", "src_labels", *(fit_json(dict(src.labels)) if src.labels else ("",)))
    labelled("cs2", "dst_labels", *(fit_json(dict(dst.labels)) if dst.labels else ("",)))
    labelled("cs3", "src_href", *cut(clean(src.href or ""), CS_LIMIT))
    labelled("cs4", "dst_href", *cut(clean(dst.href or ""), CS_LIMIT))
    facts, was_cut = fit_json(dict(rec.facts)) if rec.facts else ("", False)
    labelled("cs5", "facts", facts, was_cut)
    if was_cut:
        ext += ["cs6=true", "cs6Label=facts_truncated"]
    if rec.link:
        labelled("flexString2", "product_link", *cut(clean(rec.link), TEXT_LIMIT))
    if short:
        ext += [f"flexString1={','.join(short)}", "flexString1Label=truncated_fields"]
    return head + " ".join(ext)


def ops_json(rec: SiemRecord) -> str:
    short: list[str] = []

    def text(key: str, value: str | None, limit: int = TEXT_LIMIT) -> str | None:
        if value is None:
            return None
        said, was = cut(clean(value), limit)
        if was:
            short.append(key)
        return said

    def tree(key: str, value: dict[str, Any], limit: int) -> dict[str, Any] | None:
        if not value:
            return None
        said, was = fit_json(value, limit)
        if was:
            short.append(key)
        whole: dict[str, Any] = json.loads(said)
        return whole

    def end(prefix: str, e: Endpoint | None) -> dict[str, Any]:
        if e is None:
            return {}
        return {f"{prefix}_ip": text(f"{prefix}_ip", e.ip), f"{prefix}_host": text(f"{prefix}_host", e.host),
                f"{prefix}_href": text(f"{prefix}_href", e.href),
                f"{prefix}_labels": tree(f"{prefix}_labels", dict(e.labels), CS_LIMIT)}

    out: dict[str, Any] = {
        "source": "illumio-ops", "kind": rec.kind, "id": rec.record_id, "external_id": rec.external_id,
        "time": _iso(rec.time), "signature": rec.signature, "name": text("name", rec.name, NAME_LIMIT),
        "severity": rec.severity.value if rec.severity else None, "summary": text("summary", rec.summary, CS_LIMIT),
        **end("src", rec.src), **end("dst", rec.dst),
        "port": rec.port, "proto": proto_name(rec.proto) or None, "decision": rec.decision,
        "user": text("user", rec.user), "process_name": text("process_name", rec.process), "link": text("link", rec.link),
        "first_seen": _iso(rec.first_seen), "last_seen": _iso(rec.last_seen),
        "facts": tree("facts", dict(rec.facts), JSON_FACTS_LIMIT), "pce_fqdn": text("pce_fqdn", rec.pce_fqdn),
    }
    out["truncated_fields"] = short or None
    return compact({k: v for k, v in out.items() if v is not None and v != ""})
