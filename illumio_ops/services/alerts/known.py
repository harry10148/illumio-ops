"""Detections an operator marked known (spec §6.5.8 共通原則, as tampering's known causes §6.5.4): a later alert
about the same detection — or, with the subject scope, any of that detector's about the same host or account — is
still recorded but grouped, not sent."""
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

from illumio_ops.domain.alert_devices import is_host_key
from illumio_ops.domain.alerting import Trigger
from illumio_ops.domain.values import AlertRuleType, Language
from illumio_ops.i18n import translate
from illumio_ops.services.context import AppContext
from illumio_ops.services.hosts import display_names
from illumio_ops.services.reports.common import detector_name, port_text
from illumio_ops.store import alerts as alert_store
from illumio_ops.store import detection_annotations as store


class KnownMark(BaseModel):
    scope: Literal["detection", "subject"]
    reason: str = Field(min_length=1, max_length=500)


class KnownView(BaseModel):
    id: int
    detector: str
    subject_key: str
    fingerprint: str | None
    reason: str
    created_by: str
    created_at: datetime
    detector_name: str
    subject_name: str  # how the subject is shown (a host's name, never its href)
    # which detection, in words, when the mark is for one (its fingerprint's hosts by name, port); None: all of the
    # detector's about the subject
    what: str | None
    alert_id: int | None  # the alert it was marked from, when that is still kept


class KnownList(BaseModel):
    items: list[KnownView]


class KnownState(BaseModel):
    """What the marks say about one lateral alert, as they are now."""
    marks: list[KnownView]  # those that cover it (and its kind) now
    grouped_then: bool      # it was recorded without a notification under a mark
    # what each scope would cover, for this alert, in words
    scope_detection: str
    scope_subject: str


class NotLateralAlert(Exception):
    """Only an alert about a detection can mark it known."""


def _pce(ctx: AppContext) -> tuple[str, str]:
    p = ctx.settings.current().pce
    return p.url, p.org_id


# The fingerprints that end in a port and a protocol (domain/detectors.py, domain/anomaly.py); in the others the last
# part is a process or a word, never a port to be read out of it.
_WITH_PORT = frozenset({"new", "nag", "xenv", "proc", "peer", "pairport"})
_PORT, _PROTO = re.compile(r"-?[0-9]{1,5}"), re.compile(r"[0-9]{1,3}")


def _parts(fingerprint: str) -> tuple[list[str], tuple[int, int] | None]:
    """A fingerprint's hosts (and process) and its port: "new|<src>|<dst>|22|6". Only for showing: whatever a stored
    one holds, this answers text, never an error."""
    kind, *tokens = fingerprint.split("|")
    if kind in _WITH_PORT and len(tokens) >= 2 and _PORT.fullmatch(tokens[-2]) and _PROTO.fullmatch(tokens[-1]):
        return tokens[:-2], (int(tokens[-2]), int(tokens[-1]))
    return tokens, None


def _keys(fingerprints: Sequence[str | None], subjects: Sequence[str]) -> set[str]:
    return {k for f in fingerprints if f for k in _parts(f)[0] if is_host_key(k)} | {k for k in subjects if is_host_key(k)}


def _what(fingerprint: str, names: Mapping[str, str], lang: Language) -> str:
    tokens, port = _parts(fingerprint)
    hosts = " → ".join(names.get(k, k.removeprefix("ip:")) for k in tokens if is_host_key(k))
    other = translate(lang, "list_separator").join(k for k in tokens if not is_host_key(k))
    said = translate(lang, "known_what_with", {"hosts": hosts, "other": other}) if hosts and other else hosts or other
    return translate(lang, "known_what_port", {"ends": said, "port": port_text(port[0], port[1], None)}) if port else said


def _view(r: sqlite3.Row, names: Mapping[str, str], lang: Language, alert_id: int | None) -> KnownView:
    return KnownView(id=r["id"], detector=r["detector"], subject_key=r["subject_key"], fingerprint=r["fingerprint"],
                     reason=r["reason"], created_by=r["created_by"], created_at=datetime.fromisoformat(r["created_at"]),
                     detector_name=detector_name(lang, r["detector"]),
                     subject_name=names.get(r["subject_key"], r["subject_key"].removeprefix("ip:")),
                     what=_what(r["fingerprint"], names, lang) if r["fingerprint"] else None, alert_id=alert_id)


def _rows(conn: sqlite3.Connection, url: str, org: str) -> list[sqlite3.Row]:
    """One per detector, subject and fingerprint: one marked twice before 6.31.0 is one mark, with its latest reason."""
    latest: dict[tuple[str, str, str | None], sqlite3.Row] = {}
    for r in store.for_pce(conn, url, org):
        latest[(r["detector"], r["subject_key"], r["fingerprint"])] = r
    return sorted(latest.values(), key=lambda r: r["id"])


def _marked_from(conn: sqlite3.Connection, rows: Sequence[sqlite3.Row], url: str, org: str) -> dict[int, int]:
    """The first alert grouped under each mark, and about what the mark is about: a mark's id is used again after the
    newest one is taken back (no AUTOINCREMENT), and the alerts grouped under the old one keep that id."""
    found: dict[int, int] = {}
    for mark in rows:
        same = ("subject_key = ?", (mark["fingerprint"],)) if mark["fingerprint"] else (
            "json_extract(params_json, '$.detector') = ? AND json_extract(params_json, '$.account') = ?",
            (mark["detector"], mark["subject_key"]))
        row = conn.execute(f"SELECT MIN(id) FROM alerts WHERE grouped_annotation = ? AND rule_type = ? AND pce_url = ? "
                           f"AND org_id = ? AND {same[0]}", (mark["id"], AlertRuleType.LATERAL.value, url, org,
                                                             *same[1])).fetchone()
        if row and row[0] is not None:
            found[int(mark["id"])] = int(row[0])
    return found


class Mark(BaseModel):
    """A mark as the evaluation applies it: only what it is stored as, nothing worked out for a page."""
    id: int
    detector: str
    subject_key: str
    fingerprint: str | None
    reason: str


def marks(ctx: AppContext) -> list[Mark]:
    url, org = _pce(ctx)
    with ctx.db() as conn:
        return [Mark(id=r["id"], detector=r["detector"], subject_key=r["subject_key"], fingerprint=r["fingerprint"],
                     reason=r["reason"]) for r in _rows(conn, url, org)]


def list_known(ctx: AppContext) -> KnownList:
    url, org = _pce(ctx)
    with ctx.db() as conn:
        rows = _rows(conn, url, org)
        sources = _marked_from(conn, rows, url, org)
    lang = ctx.settings.current().display.language
    names = display_names(ctx, _keys([r["fingerprint"] for r in rows], [r["subject_key"] for r in rows]))
    return KnownList(items=[_view(r, names, lang, sources.get(r["id"])) for r in rows])


def known_state(ctx: AppContext, row: sqlite3.Row) -> KnownState | None:
    """For a lateral alert (else None): the marks that cover it now, and what marking it either way would cover."""
    if row["rule_type"] != AlertRuleType.LATERAL.value:
        return None
    params = json.loads(row["params_json"])
    detector, subject = params.get("detector"), params.get("account")
    if not detector or not subject:
        return None
    url, org = _pce(ctx)
    with ctx.db() as conn:
        rows = [r for r in _rows(conn, url, org) if r["detector"] == detector and r["subject_key"] == subject
                and r["fingerprint"] in (None, row["subject_key"])]
        sources = _marked_from(conn, rows, url, org)
    lang = ctx.settings.current().display.language
    names = display_names(ctx, _keys([row["subject_key"]], [str(subject)]))
    who = names.get(str(subject), str(subject).removeprefix("ip:"))
    kind = detector_name(lang, str(detector))
    return KnownState(marks=[_view(r, names, lang, sources.get(r["id"])) for r in rows],
                      grouped_then=row["grouped_annotation"] is not None,
                      scope_detection=translate(lang, "alert_known_scope_detection_what", {
                          "detector": kind, "what": _what(row["subject_key"], names, lang), "subject": who}),
                      # the detection's subject is where it starts, but data staging's is where the data goes
                      scope_subject=translate(lang, "alert_known_scope_subject_dst_what" if detector == "data_staging"
                                              else "alert_known_scope_subject_what", {"detector": kind, "subject": who}))


def mark_known(ctx: AppContext, alert_id: int, body: KnownMark, *, by: str) -> KnownList | None:
    """None: no such alert of the current PCE. NotLateralAlert: the alert is not about a detection. The marked alert
    itself becomes grouped under the new mark."""
    url, org = _pce(ctx)
    with ctx.db() as conn:
        row = alert_store.get_alert(conn, alert_id, pce_url=url, org_id=org)
        if row is None:
            return None
        params = json.loads(row["params_json"])
        if row["rule_type"] != AlertRuleType.LATERAL.value or not params.get("detector") or not params.get("account"):
            raise NotLateralAlert
        mark = store.add(conn, pce_url=url, org_id=org, detector=str(params["detector"]),
                         subject_key=str(params["account"]),
                         fingerprint=row["subject_key"] if body.scope == "detection" else None, reason=body.reason,
                         created_by=by, at=datetime.now(UTC))
        # The alert the operator judged is handled by that judgement (UI spec §5.1: unhandled = not marked known);
        # only this one: other alerts already raised were not looked at.
        alert_store.set_grouped(conn, alert_id, mark, pce_url=url, org_id=org)
    return list_known(ctx)


def remove_known(ctx: AppContext, mark_id: int) -> KnownList | None:
    url, org = _pce(ctx)
    with ctx.db() as conn:
        if not store.remove(conn, mark_id, pce_url=url, org_id=org):
            return None
    return list_known(ctx)


def apply_known(triggers: Sequence[Trigger], known: Sequence[Mark | KnownView]) -> list[Trigger]:
    """A lateral trigger a mark covers is grouped under it and carries its reason (recorded, not sent)."""
    out = []
    for t in triggers:
        detector, subject = t.params.get("detector"), t.params.get("account")
        found = next((m for m in known if m.detector == detector and m.subject_key == subject
                      and m.fingerprint in (None, t.subject_key)), None)
        if found is None:
            out.append(t)
            continue
        out.append(Trigger(**{**t.__dict__, "params": {**dict(t.params), "known_reason": found.reason},
                              "grouped_annotation": found.id}))
    return out
