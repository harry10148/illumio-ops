"""Text helpers shared by the report builders: translation, host names, ports, detector names, and the
previous-period comparison of a key metric."""
from __future__ import annotations

import ipaddress
import json
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from itertools import islice
from typing import Any
from urllib.parse import quote_plus

from illumio_ops.domain.lateral import HostInfo
from illumio_ops.domain.policy import ActorRef, RuleRef
from illumio_ops.domain.protocols import service_label
from illumio_ops.domain.report import HTML_ROW_CAP, ChartTone, Share, ShareBlock
from illumio_ops.domain.tamper import TAMPER_PATTERN_KEYS
from illumio_ops.domain.values import DetectorKind, Language, PortClass, Severity
from illumio_ops.i18n import translate

DETECTOR_NAME_KEYS: Mapping[str, str] = {
    DetectorKind.FANOUT: "detector_name_fanout",
    DetectorKind.NEW_ADMIN_CONNECTION: "detector_name_new_admin_connection",
    DetectorKind.PIVOT_CHAIN: "detector_name_pivot_chain",
    DetectorKind.BLOCKED_SURGE: "detector_name_blocked_surge",
    DetectorKind.NON_ADMIN_GROUP: "detector_name_non_admin_group",
    DetectorKind.CROSS_ENV: "detector_name_cross_env",
    DetectorKind.ACCOUNT_FANOUT: "detector_name_account_fanout",
    DetectorKind.UNEXPECTED_INITIATOR: "detector_name_unexpected_initiator",
    DetectorKind.PEER_DEVIATION: "detector_name_peer_deviation",
    DetectorKind.VOLUME_SURGE: "detector_name_volume_surge",
    DetectorKind.ACCOUNT_NEW_SOURCE: "detector_name_account_new_source",
    DetectorKind.SUSPICIOUS_TOOL: "detector_name_suspicious_tool",
    DetectorKind.NEW_PROCESS: "detector_name_new_process",
    DetectorKind.AUTH_TO_NON_DC: "detector_name_auth_to_non_dc",
    DetectorKind.NEW_DC_CLIENT: "detector_name_new_dc_client",
    DetectorKind.DIRECTORY_SURGE: "detector_name_directory_surge",
    DetectorKind.DIRECTION_REVERSAL: "detector_name_direction_reversal",
    DetectorKind.NEW_PAIR_PORT: "detector_name_new_pair_port",
    DetectorKind.QUIET_HOST_WAKES: "detector_name_quiet_host_wakes",
    DetectorKind.DATA_STAGING: "detector_name_data_staging",
    DetectorKind.OFF_HOURS: "detector_name_off_hours",
}
PORT_CLASS_KEYS: Mapping[PortClass, str] = {
    PortClass.REMOTE: "rpt_port_class_remote", PortClass.DIRECTORY: "rpt_port_class_directory",
    PortClass.DATABASE: "rpt_port_class_database",
}
SEVERITY_KEYS = {"low": "severity_low", "medium": "severity_medium", "high": "severity_high",
                 "critical": "severity_critical"}
# The PCE's own values for a VEN's policy sync state and an event's outcome. A value outside these has no wording
# here and is shown as the PCE sent it.
SYNC_STATE_KEYS = {"applied": "rpt_sync_applied", "synced": "rpt_sync_applied", "syncing": "rpt_sync_syncing",
                   "staged": "rpt_sync_staged"}
EVENT_STATUS_KEYS = {"success": "rpt_status_success", "failure": "rpt_status_failure"}
# A policy decision where it is a name (a table cell, a state): plain words with the PCE's own word in brackets, the
# same table the console uses (web/src/terms.ts). decision_unknown is not reworded yet (stage 3b).
DECISION_KEYS = {"allowed": "term_decision_allowed", "potentially_blocked": "term_decision_potentially_blocked",
                 "blocked": "term_decision_blocked", "unknown": "decision_unknown"}
# The same decision inside a sentence: the PCE's own word alone (a sentence is not reworded).
DECISION_IN_SENTENCE_KEYS = {"allowed": "decision_allowed", "potentially_blocked": "decision_potentially_blocked",
                             "blocked": "decision_blocked", "unknown": "decision_unknown"}
MODE_KEYS = {"idle": "term_mode_idle", "visibility_only": "term_mode_visibility_only",
             "selective": "term_mode_selective", "full": "term_mode_full"}


def tr(lang: Language, msg: str, /, **params: object) -> str:
    return translate(lang, msg, {k: "" if v is None else str(v) for k, v in params.items()})


# The sentence beside a Potentially Blocked number some of whose flows the PCE said a Deny Rule decided: by unit, and
# with the number a floor when some of them carry no reason (stored before 6.19.8).
_PB_DENY_KEYS = {(False, False): "rpt_pb_deny_records", (False, True): "rpt_pb_deny_records_floor",
                 (True, False): "rpt_pb_deny_connections", (True, True): "rpt_pb_deny_connections_floor"}


def pb_deny_sentence(lang: Language, deny: int, unsure: int, *, connections: bool) -> str | None:
    """What a Potentially Blocked number holds besides flows no rule allows yet: the ones the PCE marked as stopped
    by a Deny Rule (or an Override Deny), whom "write the rule" does not fit — a rule already says to block them, and
    Selective blocks them as Full does. None when the PCE marked none: the number's own wording (no rule allows them)
    stands, as it did before the PCE's reason was kept. `unsure`, of the same number, the ones without a known reason
    (flowsource.UNSURE_REASON_SQL): then `deny` is at least. Lab 2026-12-10: a Deny Rule on a Visibility Only host's
    inbound port made its connections Potentially Blocked; the PCE's GUI said nothing more."""
    if deny <= 0:
        return None
    return tr(lang, _PB_DENY_KEYS[(connections, unsure > 0)], n=f"{deny:,}", unsure=f"{unsure:,}")


def utc_days_note(start: datetime, end: datetime, lang: Language) -> tuple[str, ...]:
    """The data note of a report that counts traffic over a period whose days are not UTC days: the PCE keeps
    traffic by UTC day (services/collect/windows.py), so the first and the last day are counted whole. Nothing when
    the period starts and ends at a UTC midnight."""
    def midnight(at: datetime) -> bool:
        u = at.astimezone(UTC)
        return (u.hour, u.minute, u.second, u.microsecond) == (0, 0, 0, 0)
    return () if midnight(start) and midnight(end) else (tr(lang, "rpt_quality_utc_days"),)


# What the console's host page opens (web/src/components/HostLink.tsx OPENS): a workload or an address, not a
# Kubernetes or container workload.
HOST_PAGE_KEY = re.compile(r"^(/orgs/\d+/workloads/|ip:)")


def host_url(base: str | None, key: str | None, section: str | None) -> str | None:
    """The address of a host's page in the console, the same one the web app's hostPath makes (its
    URLSearchParams leaves '*' and writes '~' as %7E; Python's urlencode does the opposite). None: no external
    address is set, or the key is not one the host page opens — the name stays text."""
    if not base or not key or not base.startswith(("http://", "https://")) or not HOST_PAGE_KEY.match(key):
        return None
    query = quote_plus(key, safe="*").replace("~", "%7E")
    return f"{base.rstrip('/')}/hosts?key={query}" + (f"#{section}" if section else "")


def unnamed_host(key: str, lang: Language, *, managed: bool | None = None) -> str | None:
    """Words for a workload href nothing names (its href means nothing to a reader): a workload not in the inventory
    has been removed; a Kubernetes or container workload is not one the inventory holds. None: not such an href."""
    if "/workloads/" in key and managed is not False:
        return tr(lang, "rpt_host_removed", id=key.rsplit("/", 1)[-1][-6:])
    if "/workloads/" in key and managed is False:
        return tr(lang, "rpt_host_unmanaged", id=key.rsplit("/", 1)[-1][-6:])
    if "/kubernetes_workloads/" in key or "/container_workloads/" in key:
        return tr(lang, "rpt_host_container", id=key.rsplit("/", 1)[-1][-6:])
    return None


def traced_host_names(ctx: Any, keys: Iterable[str], start: datetime, end: datetime,
                      lang: Language, *, periods: Sequence[tuple[datetime, datetime]] | None = None,
                      fallback: tuple[datetime, datetime] | None = None,
                      earlier: set[str] | None = None) -> dict[str, str]:
    """How a Workload the inventory does not hold is named in a report, from the last hostname and address its
    period's traffic recorded: a removed managed one as removed ("Fortigate (removed; was 10.9.8.7)", or the address
    alone when no hostname was recorded); an unmanaged one — still in the PCE, the inventory just holds managed
    Workloads — by that hostname, else that address, as the detections report names it (6.15.0); 6.19.1 called
    those "removed workload …c6c684" while the PCE still held them (.106 2026-12-09). One the period does not name is named from `fallback`'s traffic: the window an analysis read (the
    exposure graph looks back 30 days, so its hosts can be gone before the period starts: "removed workload
    …80103b", .106 6.19.1). A Workload the inventory holds, a Kubernetes or container workload, and one no window
    names are not in the result. `earlier`, when given, gets the removed ones a managed host's name is held by now
    (earlier_record)."""
    from illumio_ops.services.flowsource import uninventoried_traces
    keys = set(keys)
    traces = uninventoried_traces(ctx, keys, tuple(periods or ((start, end),)))
    if fallback is not None and (rest := keys - traces.keys()):
        traces |= uninventoried_traces(ctx, rest, (fallback,))
    out: dict[str, str] = {}
    for key, (hostname, address, managed, name_held) in traces.items():
        if not managed:
            out[key] = hostname or address_text(address, lang)
        elif hostname and name_held:  # the Workload was removed, a host by its name is managed now (paired again)
            out[key] = tr(lang, "rpt_host_replaced_then_address", hostname=hostname, address=address)
            if earlier is not None:
                earlier.add(key)
        elif hostname:
            out[key] = tr(lang, "rpt_host_removed_then_address", hostname=hostname, address=address)
        else:
            out[key] = tr(lang, "rpt_host_removed_address", address=address)
    return out


def earlier_record(key: str, earlier: Collection[str], address_hosts: Mapping[str, HostInfo]) -> bool:
    """A key that is an earlier record of a host the inventory now knows by another key: a removed Workload whose
    name a managed host holds now (paired again: traced_host_names' `earlier`), or an address a managed host holds
    now, recorded when it was not managed. It may be the same machine as that host, so a count over keys may count
    one machine twice (6.19.3 acceptance, .106: ca under 6 Workload records and its address, 68 hosts in the graph)."""
    if key in earlier:
        return True
    if key.startswith("ip:"):
        current = address_hosts.get(key.removeprefix("ip:"))
        return bool(current and current.hostname)
    return False


def workload_hrefs(value: Any) -> set[str]:
    """Every Workload href in a stored analysis result (nested mappings and lists): the hosts a report may name
    from it."""
    found: set[str] = set()
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if item.startswith("/orgs/") and "/workloads/" in item:
                found.add(item)
        elif isinstance(item, Mapping):
            stack.extend(item.values())
        elif isinstance(item, (list, tuple)):
            stack.extend(item)
    return found


def analysis_window(row: Any) -> tuple[datetime, datetime] | None:
    """The traffic window a stored analysis read: its observation_days back from when it was computed. None when
    the row is missing or records no window."""
    if row is None:
        return None
    try:
        days = float(json.loads(row["params_json"])["observation_days"])
        end = datetime.fromisoformat(row["computed_at"])
    except (KeyError, TypeError, ValueError):
        return None
    return end - timedelta(days=days), end


def address_text(address: str, lang: Language) -> str:
    """An address as a reader takes it: a multicast address (239.255.255.250 for SSDP, say) is a group of devices,
    not a host — said so, or it reads as a machine to find and switch to Full (6.19.0 reader test, .135)."""
    try:
        multicast = ipaddress.ip_address(address).is_multicast
    except ValueError:
        return address
    return tr(lang, "rpt_host_multicast", address=address) if multicast else address


def host_name(hosts: Mapping[str, HostInfo], key: str, lang: Language,
              address_hosts: Mapping[str, HostInfo] | None = None,
              removed_names: Mapping[str, str] | None = None) -> str:
    """A host as an operator knows it: its hostname, else an ip:<address> annotated with its unique current
    inventory Workload, else the bare address, else what it is (unnamed_host)."""
    if removed_names and key in removed_names:
        return removed_names[key]
    host = hosts.get(key)
    if host is not None and host.hostname:
        return host.hostname
    if key.startswith("ip:"):
        address = key.removeprefix("ip:")
        current = (address_hosts or {}).get(address)
        return tr(lang, "rpt_host_ip_now", address=address, hostname=current.hostname) if current and current.hostname \
            else address_text(address, lang)
    return (unnamed_host(key, lang, managed=host.managed if host else None) if host is None else None) or key


def host_key(hosts: Mapping[str, Any], key: object) -> str | None:
    """`key` when it names a host — one the inventory holds, a workload of the PCE, an ip:<address> — else None (an
    account, a name with no key behind it): what a table's host_keys carry for that cell."""
    if not isinstance(key, str) or not key:
        return None
    return key if key in hosts or key.startswith(("ip:", "/orgs/")) else None


def host_keys(**columns: Iterable[str | None]) -> dict[str, tuple[str | None, ...]]:
    """TableBlock.host_keys from each host column's keys in the order of the table's rows: only the first
    HTML_ROW_CAP are kept (the HTML prints no more rows, and nothing else reads them)."""
    return {column: tuple(islice(keys, HTML_ROW_CAP)) for column, keys in columns.items()}


def mode_word(lang: Language, mode: str) -> str:
    """An enforcement mode name (web/src/terms.ts modeWord); a mode this table does not know is shown as it is."""
    key = MODE_KEYS.get(mode)
    return tr(lang, key) if key else mode


# What each part of a chart means (domain.report ChartTone; the colours are report_shell.css's and render_email's), one
# answer for every report: severity darker as it is more severe (a darker LOW read as worse than MEDIUM); the VEN states
# from reporting to long out of contact; the modes from enforcing to not; the decisions as the PCE colours them; the
# grades from ready to furthest from it; a compatibility report from passed to failed. "none" is the part with no answer.
SEVERITY_PART: dict[Severity, ChartTone] = {Severity.CRITICAL: "crit", Severity.HIGH: "high",
                                            Severity.MEDIUM: "warn-soft", Severity.LOW: "neutral"}
BUCKET_PART: dict[str, ChartTone] = {"online": "ok", "lost_24h": "warn-soft", "lost_48h": "warn", "long_offline": "crit",
                                     "unknown": "none"}
MODE_PART: dict[str, ChartTone] = {"full": "ok", "selective": "ok-soft", "visibility_only": "info", "idle": "neutral",
                                   "unknown": "none"}
DECISION_PART: dict[str, ChartTone] = {"allowed": "ok", "potentially_blocked": "warn", "blocked": "crit",
                                       "unknown": "neutral"}
GRADE_PART: dict[str, ChartTone] = {"A": "ok", "B": "ok-soft", "C": "warn-soft", "D": "warn", "F": "crit"}
COMPAT_PART: dict[str, ChartTone] = {"pass": "ok", "warn": "warn-soft", "fail": "crit", "na": "neutral", "unknown": "none"}


def modes_share(lang: Language, title: str, counts: Mapping[str, int], empty_text: str,
                modes: Sequence[str] | None = None) -> ShareBlock:
    """Hosts by enforcement mode, enforcing first. `modes`: the parts, in order; by default the four modes, and the
    hosts whose mode is not known when there are some."""
    shown = modes if modes is not None else (*MODE_PART.keys(),)[:4] + (("unknown",) if counts.get("unknown") else ())
    return ShareBlock(title=title, empty_text=empty_text, parts=tuple(
        Share(label=mode_word(lang, m) if m != "unknown" else tr(lang, "rpt_ven_unknown"), value=counts.get(m, 0),
              tone=MODE_PART[m]) for m in shown))


def decisions_share(lang: Language, title: str, decided: Iterable[tuple[str, int]], undecided: int,
                    empty_text: str) -> ShareBlock:
    """Connections by decision, and those without one as a part of their own: a whole of the decided ones alone
    would hide them."""
    return ShareBlock(title=title, empty_text=empty_text, parts=(
        *(Share(label=tr(lang, DECISION_KEYS[d]), value=n, tone=DECISION_PART.get(d, "neutral")) for d, n in decided),
        Share(label=tr(lang, "rpt_chart_undecided"), value=undecided, tone="none")))


def port_text(port: int | None, proto: int | None, to_port: int | None = None) -> str:
    return service_label(port, proto, to_port)


def ports_text(ports: Any) -> str:
    """Service lists as [[port, proto, to_port?], ...] or [{port, proto, to_port?}, ...]."""
    out = []
    for p in ports or ():
        port, proto, *rest = (p.get("port"), p.get("proto"), p.get("to_port")) if isinstance(p, Mapping) else p
        out.append(port_text(port, int(proto) if proto is not None else None, rest[0] if rest else None))
    return ", ".join(out)


def detector_name(lang: Language, detector: str) -> str:
    key = DETECTOR_NAME_KEYS.get(detector)
    return tr(lang, key) if key else detector


def severity_name(lang: Language, severity: str) -> str:
    key = SEVERITY_KEYS.get(severity)
    return tr(lang, key) if key else severity


def sync_state_name(lang: Language, state: str | None) -> str:
    key = SYNC_STATE_KEYS.get(state or "")
    return tr(lang, key) if key else state or "—"


def event_status_name(lang: Language, status: str | None) -> str:
    key = EVENT_STATUS_KEYS.get(status or "")
    return tr(lang, key) if key else status or "—"


def tamper_pattern_name(lang: Language, pattern: str | None) -> str:
    key = next((k for p, k in TAMPER_PATTERN_KEYS.items() if p.value == pattern), None)
    return tr(lang, key) if key else pattern or "—"


def rule_label(lang: Language, ruleset_name: str, description: str | None, href: str) -> str:
    """A rule as a reader can find it on the PCE: its ruleset and its description, or its id when it has none."""
    if description:
        return f"{ruleset_name}: {description}"
    return tr(lang, "rpt_rule_no_description", ruleset=ruleset_name, id=href.rsplit("/", 1)[-1])


def rule_id(r: RuleRef) -> str:
    return f"#{r.href.rsplit('/', 1)[-1]}"


def _actor(a: ActorRef) -> str:
    text = a.name or (f"{a.key}={a.value}" if a.key else None) or a.kind
    return f"−{text}" if a.exclusion else text


def rule_scope(r: RuleRef, any_text: str) -> str:
    """'consumers → providers：services' of a rule, as the policy usage report's tables say what a rule covers."""
    consumers = ", ".join(_actor(a) for a in r.consumers) or any_text
    providers = ", ".join(_actor(a) for a in r.providers) or any_text
    services = ", ".join(s.name or port_text(s.port, s.proto) for s in r.services) or any_text
    return f"{consumers} → {providers}：{services}"
