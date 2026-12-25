"""What an alert says on each channel. One set of facts, five shapes; every shape has a length limit and, when
it is reached, says what it left out (anti-goal 5). Text comes from the dictionaries in the display language,
times in the display time zone."""
from __future__ import annotations

import html
import json
import re
import sqlite3
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from typing import Any

from illumio_ops.domain.alerting import REPORT_PROBLEM_KEYS, Recovery
from illumio_ops.domain.guidance import guide_keys
from illumio_ops.domain.tamper import TAMPER_ACTION_KEYS, TAMPER_PATTERN_KEYS
from illumio_ops.domain.values import (
    ChannelKind,
    DeploymentType,
    Language,
    Severity,
    TamperAction,
    TamperPattern,
)
from illumio_ops.i18n import translate
from illumio_ops.services.mail_tokens import SEVERITY_BORDER, TOKENS
from illumio_ops.settings.schema import DisplaySettings, PceSettings

SAAS_CONSOLE = "https://console.illum.io"
LIMITS: Mapping[ChannelKind, int] = {ChannelKind.LINE: 4500, ChannelKind.TELEGRAM: 3800}  # characters (API: 5000 / 4096)
MAX_ITEMS: Mapping[ChannelKind, int] = {ChannelKind.TEAMS: 10, ChannelKind.SMTP: 50, ChannelKind.WEBHOOK: 100}
SEVERITY_KEYS: Mapping[Severity, str] = {
    Severity.LOW: "severity_low", Severity.MEDIUM: "severity_medium", Severity.HIGH: "severity_high",
    Severity.CRITICAL: "severity_critical",
}

PROBE_NAME_KEYS: Mapping[str, str] = {
    "noop": "probe_name_noop", "health": "probe_name_health", "node_available": "probe_name_node_available",
}
# The probe categories whose words carry no HTTP status of their own (pce.health DETAIL_KEYS).
_PROBE_HTTP_UNSAID = ("server_error", "http_error")


@dataclass(frozen=True)
class Rendered:
    subject: str
    text: str
    html: str | None
    card: dict[str, Any] | None
    payload: dict[str, Any] | None


@dataclass(frozen=True)
class AlertView:
    """An alert as the dispatcher and the GUI show it."""
    id: int
    rule_name: str
    pack_key: str | None
    severity: Severity
    subject_key: str
    fired_at: datetime
    late: bool
    message_key: str
    params: Mapping[str, Any]
    facts: Mapping[str, Any]
    confidence: Mapping[str, Any]
    over: Recovery | None = None  # this is not the alert but the word that what it reported is over
    held: Held | None = None      # this is not the alert but what a maintenance window held back
    released: bool = False        # held in a maintenance window, and still going on when that ended


@dataclass(frozen=True)
class Held:
    """What a maintenance window held back on one channel, said once it is over."""
    window: Recovery  # from when to when
    note: str
    severities: Mapping[Severity, int]
    rules: Sequence[tuple[tuple[str, str | None, str], int]]  # (rule name, pack key, message key), the most frequent first
    recovered: int    # of them, system alerts whose state was over again

    @property
    def total(self) -> int:
        return sum(self.severities.values())


def held_of(pause: sqlite3.Row, alerts: Sequence[sqlite3.Row]) -> Held:
    # by the rule, not by what it said: one rule reads several detectors, each with its own sentence
    rules = Counter(a["rule_id"] for a in alerts)
    names = {a["rule_id"]: (a["rule_name"], a["pack_key"], a["message_key"]) for a in alerts}
    return Held(window=Recovery(datetime.fromisoformat(pause["starts_at"]), datetime.fromisoformat(pause["ends_at"]), None),
                note=pause["note"], severities=Counter(Severity(a["severity"]) for a in alerts),
                rules=[(names[rule], n) for rule, n in rules.most_common()],
                recovered=sum(a["recovered_at"] is not None for a in alerts))


def recovery_of(row: sqlite3.Row) -> Recovery | None:
    """How what a system alert reported ended; None while it goes on, and for the other alerts."""
    if not row["recovery_json"]:
        return None
    r = json.loads(row["recovery_json"])
    return Recovery(datetime.fromisoformat(r["began"]), datetime.fromisoformat(r["ended"]), r["whole"])


def alert_view(row: sqlite3.Row) -> AlertView:
    return AlertView(id=row["id"], rule_name=row["rule_name"], pack_key=row["pack_key"],
                     severity=Severity(row["severity"]), subject_key=row["subject_key"],
                     fired_at=datetime.fromisoformat(row["fired_at"]), late=bool(row["late"]),
                     message_key=row["message_key"], params=json.loads(row["params_json"]),
                     facts=json.loads(row["facts_json"]), confidence=json.loads(row["confidence_json"]))


def console_url(pce: PceSettings) -> str:
    """Where people sign in to the PCE: the configured address, else Illumio Console for SaaS and the API
    address on premises (spec §6.5, PCE health and addresses)."""
    if pce.console_url:
        return pce.console_url
    return SAAS_CONSOLE if pce.deployment_type is DeploymentType.SAAS else pce.url


def rule_words(rule_name: str | None, pack_key: str | None, message_key: str, lang: Language) -> str:
    return rule_name or (translate(lang, pack_key) if pack_key else message_key)


def rule_title(v: AlertView, lang: Language) -> str:
    return rule_words(v.rule_name, v.pack_key, v.message_key, lang)


Zone = tuple[tzinfo | None, str | None]  # display_zone's answer


def display_zone(display: DisplaySettings) -> Zone:
    """The display time zone and how to name it next to a time ("local": the server's own zone's name)."""
    return display.zone(), None if display.timezone == "local" else display.timezone


def _when(t: datetime, tz: tzinfo | None, label: str | None = None) -> str:
    local = t.astimezone(tz)
    return f"{local.strftime('%Y-%m-%d %H:%M')} {label or local.strftime('%Z')}".rstrip()


def _text_value(value: Any) -> str:
    if isinstance(value, list | tuple):
        return ", ".join(_text_value(x) for x in value)
    if isinstance(value, float):
        return f"{value:g}"
    return "" if value is None else str(value)


def tamper_reading(v: AlertView, lang: Language) -> str | None:
    """A tampering alert's reading (spec §6.5.2, §6.5.4): a signal event's process, PID and actions, or that a
    confirmed event carries no process information; and the host's pattern."""
    p = v.params
    if "classification" not in p:
        return None
    try:
        pattern = translate(lang, TAMPER_PATTERN_KEYS[TamperPattern(p.get("pattern") or TamperPattern.TOO_FEW)])
    except ValueError:
        pattern = translate(lang, TAMPER_PATTERN_KEYS[TamperPattern.TOO_FEW])
    if p.get("has_process_info"):
        names = []
        for a in p.get("actions") or []:
            try:
                names.append(translate(lang, TAMPER_ACTION_KEYS[TamperAction(a)]))
            except ValueError:
                names.append(str(a))
        return translate(lang, "alert_tamper_signal", {"process": str(p.get("process") or "?"),
                                                       "pid": str(p.get("pid") or "?"), "actions": ", ".join(names),
                                                       "pattern": pattern})
    return translate(lang, "alert_tamper_confirmed", {"pattern": pattern})


def pce_health_reading(v: AlertView, lang: Language) -> str | None:
    """Why the PCE health check failed: the failing probe's words, what the PCE said, and how many checks in a row.
    Alerts written before these were kept have none."""
    p = v.params
    if v.message_key != "alert_system_pce_health" or not p.get("detail_key"):
        return None
    parts = [translate(lang, str(p["detail_key"]), {"status": str(p.get("category") or "")})]
    if p.get("category") in _PROBE_HTTP_UNSAID and p.get("http_status"):
        parts[0] += f" (HTTP {p['http_status']})"
    if p.get("notes"):
        parts.append(translate(lang, "alert_pce_health_notes", {"notes": " / ".join(map(str, p["notes"]))}))
    if p.get("consecutive"):
        parts.append(translate(lang, "alert_pce_health_streak", {"n": str(p["consecutive"])}))
    return " ".join(parts)


def report_reading(v: AlertView, lang: Language) -> str | None:
    """What went wrong with a schedule's report: not made (the report's own reason), or made and not emailed."""
    p = v.params
    key = REPORT_PROBLEM_KEYS.get(str(p.get("problem") or ""))
    if v.message_key != "alert_system_report_failing" or key is None:
        return None
    reason = translate(lang, str(p["error_key"])) if p.get("error_key") else ""
    detail = str(p.get("detail") or "")
    return translate(lang, key, {"reason": " ".join(x for x in (reason, detail) if x) or "?"})


# What a caller chose goes into a message only when it looks like what it should be: whoever tries to sign in could
# otherwise write into it ("your password has expired, go to ..."). The alert's page shows it as it was typed.
_EMAIL_NAME = re.compile(r"[\w.+-]{1,64}@[\w-]+(?:\.[\w-]+)+", re.ASCII)
_ACCOUNT = re.compile(r"[\w.+\\-]{1,64}", re.ASCII)
_API_KEY = re.compile(r"\w{1,64}", re.ASCII)
_CALL = re.compile(r"[A-Z]{3,7} (?:/[\w-]+)*/?", re.ASCII)


def _account(name: str) -> str | None:
    """The user name without what a chat program would make a link of ("www.evil.example" is one as good as
    "john.smith", "@somebody" a mention); None for what is no user name."""
    if _EMAIL_NAME.fullmatch(name):
        return name
    return name.replace(".", "[.]") if _ACCOUNT.fullmatch(name) else None


def caller_reading(v: AlertView, lang: Language) -> str | None:
    """Where the requests behind an event alert about no host came from, and what they were made with."""
    callers = v.params.get("callers")
    if not isinstance(callers, list) or not callers:
        return None
    between = translate(lang, "list_separator")
    said = []
    for c in callers:
        about = [translate(lang, "alert_caller_count", {"n": str(c["count"])})] if c.get("count", 0) > 1 else []
        accounts = [name for a in c.get("accounts") or [] if (name := _account(a))]
        if accounts:
            about.append(translate(lang, "alert_caller_accounts", {"names": between.join(accounts)}))
        if len(accounts) < len(c.get("accounts") or []):
            about.append(translate(lang, "alert_caller_odd_account"))
        if keys := [k for k in c.get("api_keys") or [] if _API_KEY.fullmatch(k)]:
            about.append(translate(lang, "alert_caller_keys", {"names": between.join(keys)}))
        # what was asked for matters when it was refused; a change's address in the API says less than its event type
        if "request." in str(v.params.get("event_types")):
            about += [x for x in c.get("calls") or [] if _CALL.fullmatch(x)]
        said.append(translate(lang, "alert_caller", {"address": str(c["address"]), "about": between.join(about)})
                    if about else str(c["address"]))
    if v.params.get("callers_more"):
        said.append(translate(lang, "alert_callers_more", {"n": str(v.params["callers_more"])}))
    return translate(lang, "alert_callers", {"callers": translate(lang, "alert_callers_between").join(said)})


CERTIFICATE_KEYS: Mapping[str, str] = {"web": "alert_certificate_web", "pce": "alert_certificate_pce",
                                       "siem": "alert_certificate_siem", "smtp": "alert_certificate_smtp"}


def message_key(v: AlertView) -> str:
    """A job that does not end is another sentence than one that fails, and a certificate past its date than one near it."""
    if v.message_key == "alert_system_certificate_expiring" and (v.params.get("days") or 0) < 0:
        return "alert_system_certificate_expired"
    stuck = v.message_key == "alert_system_job_failing" and v.params.get("stuck_minutes")
    return "alert_system_job_stuck" if stuck else v.message_key


def siem_reading(v: AlertView, lang: Language) -> str | None:
    """Why a SIEM destination is reported: it takes nothing, its DLQ is full, or it is too far behind."""
    p = v.params
    if v.message_key != "alert_system_siem_backlog":
        return None
    said = []
    if p.get("down_minutes"):
        said.append(translate(lang, "alert_siem_down", {"minutes": str(p["down_minutes"]),
                                                        "error": str(p.get("error") or "?")}))
    if p.get("dlq_full"):
        said.append(translate(lang, "alert_siem_dlq_full"))
    if (p.get("pending") or 0) > (p.get("warn") or 0):
        said.append(translate(lang, "alert_siem_behind", {"warn": str(p.get("warn"))}))
    return " ".join(said) or None


SOURCE_KEYS: Mapping[str, str] = {
    "traffic": "source_traffic", "events": "source_events", "inventory": "source_inventory",
    "ransomware": "source_ransomware", "backfill": "source_backfill"}
CHANNEL_NAME_KEYS: Mapping[str, str] = {
    "smtp": "channel_smtp", "line": "channel_line", "telegram": "channel_telegram", "teams": "channel_teams",
    "webhook": "channel_webhook"}
GAP_KEYS: Mapping[str, str] = {"failed": "gap_kind_failed", "truncated": "gap_kind_truncated"}


def _system_words(v: AlertView, lang: Language, zone: Zone) -> dict[str, str]:
    """A system alert's parameters that are stored as codes and UTC times, as the reader is shown them."""
    p = v.params
    out = {}
    if v.message_key == "alert_system_channel_failing" and p.get("channel") in CHANNEL_NAME_KEYS:
        out["channel"] = translate(lang, CHANNEL_NAME_KEYS[p["channel"]])
    if p.get("source") in SOURCE_KEYS:
        out["source"] = translate(lang, SOURCE_KEYS[p["source"]])
    if p.get("job"):
        name = translate(lang, key := f"job_name_{p['job']}")
        out["job"] = str(p["job"]) if name == key else name
    if v.message_key == "alert_system_certificate_expiring":
        out["certificate"] = translate(lang, CERTIFICATE_KEYS.get(str(p.get("place")), "alert_certificate_web"),
                                       {"name": str(p.get("name") or "")})
        out["date"] = f"{datetime.fromisoformat(str(p['not_after'])).astimezone(zone[0]):%Y-%m-%d}"
    if v.message_key != "alert_system_data_loss":
        return out
    if p.get("kind") in GAP_KEYS:
        out["kind"] = translate(lang, GAP_KEYS[p["kind"]])
    try:
        start, end = (datetime.fromisoformat(str(p[k])) for k in ("start", "end"))
    except (KeyError, ValueError):
        return out
    start, end = start.astimezone(zone[0]), end.astimezone(zone[0])
    # a clock set back in between can put the end before the start: each then says its own offset
    offset = " %z" if start.utcoffset() != end.utcoffset() else ""
    label = zone[1] or f"{end:%Z}"
    return {**out, "start": f"{start:%Y-%m-%d %H:%M{offset}}", "end": f"{end:%Y-%m-%d %H:%M{offset}} {label}".rstrip()}


def _lasted(over: Recovery, lang: Language) -> str:
    minutes = max(1, round((over.ended - over.began).total_seconds() / 60))
    if minutes < 60:
        return translate(lang, "lasted_minutes", {"n": str(minutes)})
    hours, rest = divmod(minutes, 60)
    if hours < 48:
        return translate(lang, "lasted_hours_minutes" if rest else "lasted_hours", {"h": str(hours), "n": str(rest)})
    return translate(lang, "lasted_days_hours" if hours % 24 else "lasted_days", {"d": str(hours // 24), "h": str(hours % 24)})


def recovery_text(over: Recovery, lang: Language, zone: Zone = (UTC, "UTC")) -> str:
    """From when to when, how long, and for a PCE or a collection whether the data of that time is all there."""
    began, ended = over.began.astimezone(zone[0]), over.ended.astimezone(zone[0])
    label = zone[1] or f"{ended:%Z}"
    end = f"{ended:%H:%M}" if began.date() == ended.date() else f"{ended:%Y-%m-%d %H:%M}"
    text = translate(lang, "alert_recovered", {"start": f"{began:%Y-%m-%d %H:%M}", "end": f"{end} {label}".rstrip(),
                                               "lasted": _lasted(over, lang)})
    if over.whole is None:
        return text
    return f"{text} {translate(lang, 'alert_recovered_whole' if over.whole else 'alert_recovered_missing')}"


def _what_recovered(v: AlertView, over: Recovery, lang: Language, zone: Zone) -> str:
    """The recovery, after the one of several that it is about: the SIEM destination, the collection, the job or the
    channel (two destinations failing and one back again read the same without it)."""
    said = recovery_text(over, lang, zone)
    words = {k: _text_value(x) for k, x in v.params.items()} | _system_words(v, lang, zone)
    what = next((words[k] for k in ("destination", "source", "job", "channel") if words.get(k)), None)
    return translate(lang, "alert_recovered_of", {"what": what, "text": said}) if what else said


HELD_RULES = 3  # rules named in the word about a maintenance window; the others are counted


def held_text(held: Held, lang: Language, zone: Zone = (UTC, "UTC")) -> str:
    """From when to when, how many of each severity, and which rules raised the most."""
    between = translate(lang, "list_separator")
    levels = between.join(translate(lang, "alerts_level_count", {"level": translate(lang, SEVERITY_KEYS[s]), "n": str(n)})
                          for s in reversed(list(SEVERITY_KEYS)) if (n := held.severities.get(s)))
    named = [translate(lang, "alert_held_rule", {"rule": rule_words(name, pack, key, lang), "n": str(n)})
             for (name, pack, key), n in held.rules[:HELD_RULES]]
    if rest := sum(n for _, n in held.rules[HELD_RULES:]):
        named.append(translate(lang, "alert_held_rest", {"n": str(rest)}))
    said = [recovery_text(held.window, lang, zone), translate(lang, "alert_held_levels", {"levels": levels}),
            translate(lang, "alert_held_rules", {"rules": between.join(named)})]
    if held.recovered:
        said.append(translate(lang, "alert_held_recovered", {"n": str(held.recovered)}))
    if held.note:
        said.append(translate(lang, "alert_held_note", {"note": held.note}))
    return " ".join(said)


def summary(v: AlertView, lang: Language, zone: Zone = (UTC, "UTC")) -> str:
    """The alert's one sentence: its message with the facts and parameters filled in (and a tampering alert's
    reading after it). zone: display_zone, for the times in it."""
    values = {**{k: _text_value(x) for k, x in v.facts.items()}, **{k: _text_value(x) for k, x in v.params.items()}}
    hosts = v.params.get("hosts")
    total = v.params.get("hosts_total")
    if isinstance(hosts, list) and isinstance(total, int) and total > len(hosts):
        values["hosts"] = f"{_text_value(hosts)} (+{total - len(hosts)})"
    if v.message_key == "alert_system_pce_health" and isinstance(v.params.get("failures"), list):
        values["failures"] = ", ".join(translate(lang, PROBE_NAME_KEYS[f]) if f in PROBE_NAME_KEYS else str(f)
                                       for f in v.params["failures"])
    values |= _system_words(v, lang, zone)
    reading = tamper_reading(v, lang) or pce_health_reading(v, lang) or report_reading(v, lang) \
        or siem_reading(v, lang) or (translate(lang, "alert_certificate_renewed") if v.params.get("renewed") else None) \
        or caller_reading(v, lang)
    text = translate(lang, message_key(v), values)
    return f"{text} {reading}" if reading else text


def next_steps(v: AlertView, lang: Language, *, on_page: bool = False) -> list[str]:
    """What to do next about the alert (domain.guidance): none when there is nothing specific to say. on_page: read on
    the alert's own page, where what a step names is right below it; a message says where to find it."""
    where = translate(lang, "guide_where_below" if on_page else "guide_where_alert_page")
    return [translate(lang, k, {"where": where}) for k in guide_keys(v.message_key, v.params, v.pack_key)]


def alert_url(base: str, alert_id: int | None = None) -> str | None:
    """The alert's page in this console, or its alerts page; None when no external address is set."""
    if not base:
        return None
    return f"{base.rstrip('/')}/alerts/{alert_id}" if alert_id is not None else f"{base.rstrip('/')}/"


def caveats(v: AlertView, lang: Language) -> list[str]:
    """What the reader must weigh (anti-goal 8): late data, a gap in the window, partial field coverage."""
    out = []
    if v.released:
        out.append(translate(lang, "alert_msg_released"))
    if v.late:
        out.append(translate(lang, "alert_msg_late"))
    c = v.confidence
    if c.get("incomplete_gaps"):
        out.append(translate(lang, "alert_msg_incomplete"))
    if c.get("field") and c.get("total"):
        out.append(translate(lang, "alert_msg_coverage", {"covered": str(c.get("covered") or 0),
                                                           "total": str(c["total"])}))
    return out


@dataclass(frozen=True)
class _Parts:
    """One alert's words: every shape is written from these, so the text and the HTML say the same."""
    severity: str
    title: str
    summary: str
    when: str
    caveats: list[str]
    steps: list[str]


def _parts(v: AlertView, lang: Language, tz: tzinfo | None, label: str | None) -> _Parts:
    if v.over is not None:
        return _Parts(severity=translate(lang, "alert_recovered_label"), title=rule_title(v, lang),
                      summary=_what_recovered(v, v.over, lang, (tz, label)), when="", caveats=[], steps=[])
    if v.held is not None:
        return _Parts(severity=translate(lang, "alert_held_label"), title=translate(lang, "alert_held_title", {"n": str(v.held.total)}),
                      summary=held_text(v.held, lang, (tz, label)), when="", caveats=[], steps=[])
    return _Parts(severity=translate(lang, SEVERITY_KEYS[v.severity]), title=rule_title(v, lang),
                  summary=summary(v, lang, (tz, label)), when=_when(v.fired_at, tz, label), caveats=caveats(v, lang),
                  steps=next_steps(v, lang))


def _line(v: AlertView, lang: Language, tz: tzinfo | None, label: str | None) -> str:
    p = _parts(v, lang, tz, label)
    return " · ".join(x for x in (f"[{p.severity}] {p.title} — {p.summary}", p.when, *p.caveats) if x)


def _mail_html(subj: str, alerts: Sequence[AlertView], lang: Language, tz: tzinfo | None, label: str | None,
               more: str | None, console_url: str | None, gui_base: str) -> str:
    """Laid out as the report email is (inline styles, the report shell's colours): a card per alert with its
    severity named in words and its colour on the left edge, then the time and caveats, then what to do next."""
    t = TOKENS
    e = html.escape
    cards = []
    for v in alerts:
        p = _parts(v, lang, tz, label)
        border = t["tone-ok-border" if v.over is not None else "tone-neutral-border" if v.held is not None
                   else SEVERITY_BORDER.get(v.severity, "tone-neutral-border")]
        meta = " · ".join(x for x in (p.when, *p.caveats) if x)
        steps = "".join(f'<div style="color:{t["text-2"]};margin-top:4px">→ {e(s)}</div>' for s in p.steps)
        if url := alert_url(gui_base, _opens(v)):
            steps += (f'<div style="margin-top:6px"><a style="color:{t["accent-fg"]}" href="{e(url)}">'
                      f'{e(translate(lang, "alert_msg_open" if v.held is None else "alert_msg_open_list"))}</a></div>')
        cards.append(
            f'<div data-severity="{e(_status(v) if _aside(v) else v.severity.value)}" style="border-left:4px solid {border};'
            f'background:{t["surface-2"]};padding:8px 12px;margin:8px 0">'
            f'<div style="color:{t["text-1"]};font-weight:600">[{e(p.severity)}] {e(p.title)}</div>'
            f'<div style="color:{t["text-1"]};margin-top:2px">{e(p.summary)}</div>'
            + (f'<div style="color:{t["text-3"]};font-size:12px;margin-top:2px">{e(meta)}</div>' if meta else "")
            + f'{steps}</div>')
    foot = f'<p style="color:{t["text-2"]}">{e(more)}</p>' if more else ""
    link = (f'<p><a style="color:{t["accent-fg"]}" href="{e(console_url)}">'
            f'{e(translate(lang, "alert_msg_console_link"))}</a></p>' if console_url else "")
    body = (f'<div style="font-family:sans-serif;color:{t["text-1"]};max-width:720px;overflow-wrap:anywhere">'
            f'<h2 style="margin:0 0 4px">{e(subj)}</h2>{"".join(cards)}{foot}{link}</div>')
    lang_attr = "zh-TW" if lang is Language.ZH_TW else "en"
    return f'<!DOCTYPE html><html lang="{lang_attr}"><head><meta charset="utf-8"></head><body>{body}</body></html>'


def _aside(v: AlertView) -> bool:
    """Not an alert itself: the word that one is over, or what a maintenance window held back."""
    return v.over is not None or v.held is not None


def _status(v: AlertView) -> str:
    return "recovered" if v.over is not None else "held" if v.held is not None else "firing"


def _opens(v: AlertView) -> int | None:
    """The alert a link about it opens; None (the alerts page) for what is about several."""
    return v.id if v.held is None else None


def subject(alerts: Sequence[AlertView], lang: Language) -> str:
    # what is over, or was held back, names the message only when there is no alert in it
    top = max(alerts, key=lambda a: (not _aside(a), a.held is not None, list(SEVERITY_KEYS).index(a.severity)))
    p = _parts(top, lang, None, None)
    more = f" (+{len(alerts) - 1})" if len(alerts) > 1 else ""
    return f"[illumio-ops] {p.severity.upper()} {p.title}{more}"


def _fit(lines: list[str], limit: int, lang: Language, *, escape: bool) -> str:
    """Whole alerts while they fit, then one line saying how many are left; a single alert longer than the limit
    is cut and marked."""
    out: list[str] = []
    used = 0
    for i, raw in enumerate(lines):
        line = html.escape(raw) if escape else raw
        rest = len(lines) - i
        tail = translate(lang, "alert_msg_more", {"n": str(rest)})
        reserve = len(tail) + 1 if rest > 1 else 0
        if used + len(line) + 1 + reserve <= limit:
            out.append(line)
            used += len(line) + 1
            continue
        if not out:  # the first alert alone is too long: keep what fits of it
            mark = translate(lang, "alert_msg_truncated")
            room = limit - len(mark) - reserve - 2
            cut = raw
            while cut and len(html.escape(cut) if escape else cut) > room:
                cut = cut[:max(0, len(cut) - max(1, len(cut) // 10))]
            out.append((html.escape(cut) if escape else cut) + " " + mark)
            if rest > 1:
                out.append(translate(lang, "alert_msg_more", {"n": str(rest - 1)}))
            return "\n".join(out)
        out.append(tail)
        return "\n".join(out)
    return "\n".join(out)


def _with_steps(line: str, v: AlertView, lang: Language, url: str | None = None) -> str:
    steps = [] if _aside(v) else next_steps(v, lang)
    return "\n".join([line, *(f"→ {s}" for s in steps),
                      *([translate(lang, "alert_msg_open_url", {"url": url})] if url else [])])


def _held_payload(v: AlertView, held: Held, lang: Language, zone: Zone, gui_base: str) -> dict[str, Any]:
    """The webhook's entry for what a maintenance window held back: the same keys as an alert's, no alert's id."""
    p = _parts(v, lang, *zone)
    return {"id": None, "rule": p.title, "severity": v.severity.value, "subject": None, "status": _status(v),
            "fired_at": held.window.ended.isoformat(), "late": False, "summary": p.summary,
            "facts": {"held": held.total, "from": held.window.began.isoformat(), "to": held.window.ended.isoformat(),
                      "severities": {s.value: n for s, n in held.severities.items()}},
            "caveats": [], "next_steps": [], "url": alert_url(gui_base)}


def render(alerts: Sequence[AlertView], channel: ChannelKind, *, lang: Language, tz: tzinfo | None,
           console_url: str | None, tz_label: str | None = None, gui_base: str = "") -> Rendered:
    """gui_base: this console's external address ("" when it is not set): each alert then says where it is opened, or,
    where there is no room for a link each, the message says it once."""
    subj = subject(alerts, lang)
    # the message's one link: the alert it is about, or the alerts page when it is about several
    link = alert_url(gui_base, _opens(alerts[0]) if len(alerts) == 1 else None)
    lines = [_line(a, lang, tz, tz_label) for a in alerts]
    if channel in LIMITS:
        # Short channels carry the next steps only for a message about one alert; with several, room goes to them.
        if len(alerts) == 1:
            lines = [_with_steps(lines[0], alerts[0], lang)]
        escape = channel is ChannelKind.TELEGRAM
        # Telegram: only the subject line is bold. The body carries no tags, so a cut in _fit cannot leave one
        # unclosed (Telegram refuses a message whose markup does not parse).
        head = f"<b>{html.escape(subj)}</b>" if escape else subj
        said = translate(lang, "alert_msg_open_url", {"url": link}) if link else ""
        foot = f"\n{html.escape(said) if escape else said}" if said else ""
        if len(foot) > LIMITS[channel] // 4:  # an address set in the file can be any length: the alerts come first
            foot = ""
        body = _fit(lines, LIMITS[channel] - len(head) - len(foot) - 1, lang, escape=escape)
        return Rendered(subject=subj, text=f"{head}\n{body}{foot}", html=None, card=None, payload=None)
    cap = MAX_ITEMS[channel]
    shown, rest = list(alerts[:cap]), max(0, len(alerts) - cap)
    more = translate(lang, "alert_msg_more", {"n": str(rest)}) if rest else None
    if channel is ChannelKind.TEAMS:
        items: list[dict[str, Any]] = [{"type": "TextBlock", "text": translate(lang, "alert_card_title",
                                                                              {"n": str(len(alerts))}),
                                        "weight": "Bolder", "size": "Medium", "wrap": True}]
        # Alert lines carry PCE data (hostnames, users, processes): a TextBlock would render Markdown in them, so
        # they go in TextRuns, which Teams shows as plain text.
        for a in shown:
            items.append({"type": "RichTextBlock", "inlines": [{"type": "TextRun", "text": _line(a, lang, tz, tz_label)}]})
            items += [{"type": "RichTextBlock", "inlines": [{"type": "TextRun", "text": f"→ {step}", "isSubtle": True}]}
                      for step in ([] if _aside(a) else next_steps(a, lang))]
        if more:
            items.append({"type": "RichTextBlock", "inlines": [{"type": "TextRun", "text": more, "isSubtle": True}]})
        actions = {"actions": [{"type": "Action.OpenUrl", "url": link, "title": translate(
            lang, "alert_msg_open" if len(alerts) == 1 and alerts[0].held is None else "alert_msg_open_list")}]} if link else {}
        card = {"type": "message", "attachments": [{
            "contentType": "application/vnd.microsoft.card.adaptive",
            "content": {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard",
                        "version": "1.4", "body": items, **actions}}]}
        return Rendered(subject=subj, text="\n".join(lines[:cap]), html=None, card=card, payload=None)
    if channel is ChannelKind.SMTP:
        plain = "\n".join([subj, "", *(_with_steps(line, a, lang, alert_url(gui_base, _opens(a)))
                                       for line, a in zip(lines[:cap], shown, strict=True)),
                           *([more] if more else []),
                           *([translate(lang, "alert_msg_console", {"url": console_url})] if console_url else [])])
        page = _mail_html(subj, shown, lang, tz, tz_label, more, console_url, gui_base)
        return Rendered(subject=subj, text=plain, html=page, card=None, payload=None)
    payload = {"subject": subj, "truncated": rest, "alerts": [
        _held_payload(a, a.held, lang, (tz, tz_label), gui_base) if a.held is not None else
        {"id": a.id, "rule": rule_title(a, lang), "severity": a.severity.value, "subject": a.subject_key,
         "status": _status(a),
         "fired_at": a.fired_at.isoformat(), "late": a.late,
         "summary": summary(a, lang, (tz, tz_label)) if a.over is None else _what_recovered(a, a.over, lang, (tz, tz_label)),
         "facts": dict(a.facts), "caveats": caveats(a, lang), "next_steps": [] if a.over is not None else next_steps(a, lang),
         "url": alert_url(gui_base, a.id)} for a in shown]}
    return Rendered(subject=subj, text="\n".join(lines[:cap]), html=None, card=None, payload=payload)
