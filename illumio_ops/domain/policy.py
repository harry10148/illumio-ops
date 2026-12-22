"""PCE rules as data: what a rule href names (rule set, type, actors, services), and what a draft recompute
says about one flow (P3 Task 0: enforcement_boundaries carries the deny rules that block it, rules the
allow rules or essential-service rules that allow it)."""
from __future__ import annotations

import ipaddress
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from illumio_ops.domain.rule_schedule import strip_notes
from illumio_ops.domain.values import RuleAction, parse_draft_policy_decision

ActorKind = Literal["label", "label_group", "ip_list", "workload", "all_workloads", "virtual_service", "other"]


@dataclass(frozen=True)
class ActorRef:
    kind: ActorKind
    key: str | None
    value: str | None
    name: str | None
    href: str | None
    exclusion: bool = False  # "everything except this" (a deny rule may exclude a label)


@dataclass(frozen=True)
class ServiceRef:
    port: int | None
    to_port: int | None
    proto: int | None
    name: str | None
    href: str | None


@dataclass(frozen=True)
class RuleRef:
    href: str
    rule_type: RuleAction
    enabled: bool
    ruleset_name: str
    ruleset_href: str
    description: str | None
    consumers: tuple[ActorRef, ...]
    providers: tuple[ActorRef, ...]
    services: tuple[ServiceRef, ...]
    ruleset_enabled: bool = True

    @property
    def in_effect(self) -> bool:
        """Enabled, in an enabled ruleset: a disabled ruleset's rules open and block nothing, whatever they say."""
        return self.enabled and self.ruleset_enabled


_ACTOR_KEYS: tuple[tuple[str, ActorKind], ...] = (
    ("label", "label"), ("label_group", "label_group"), ("ip_list", "ip_list"), ("workload", "workload"),
    ("virtual_service", "virtual_service"))


def _actor(raw: Mapping[str, Any], labels: Mapping[str, tuple[str, str]], names: Mapping[str, str]) -> ActorRef:
    exclusion = bool(raw.get("exclusion"))
    if raw.get("actors") == "ams" or raw.get("all_workloads"):
        return ActorRef("all_workloads", None, None, None, None, exclusion)
    for field, kind in _ACTOR_KEYS:
        obj = raw.get(field)
        if isinstance(obj, Mapping):
            href = str(obj["href"]) if obj.get("href") else None
            key: str | None = None
            value: str | None = None
            if kind == "label":
                key, value = labels[href] if href is not None and href in labels else (obj.get("key"), obj.get("value"))
            name = obj.get("name") or (names.get(href) if href else None) or obj.get("hostname")
            return ActorRef(kind, key, value, name, href, exclusion)
    return ActorRef("other", None, None, None, None, exclusion)


def _service(raw: Mapping[str, Any], names: Mapping[str, str]) -> ServiceRef:
    href = raw.get("href")
    return ServiceRef(port=raw.get("port"), to_port=raw.get("to_port"), proto=raw.get("proto"),
                      name=raw.get("name") or (names.get(href) if href else None), href=href)


def _rule(raw: Mapping[str, Any], rule_type: RuleAction, rs: Mapping[str, Any],
          labels: Mapping[str, tuple[str, str]], names: Mapping[str, str]) -> RuleRef:
    return RuleRef(
        href=str(raw["href"]), rule_type=rule_type, enabled=bool(raw.get("enabled", True)),
        ruleset_name=str(rs.get("name") or ""), ruleset_href=str(rs.get("href") or ""),
        ruleset_enabled=bool(rs.get("enabled", True)),
        # without the note illumio-ops writes there to mark its own schedule: that is not what the rule is called
        description=strip_notes(str(raw.get("description") or "")) or None,
        consumers=tuple(_actor(a, labels, names) for a in raw.get("consumers") or ()),
        providers=tuple(_actor(a, labels, names) for a in raw.get("providers") or ()),
        services=tuple(_service(s, names) for s in raw.get("ingress_services") or ()))


def _deny_type(raw: Mapping[str, Any]) -> RuleAction:
    if raw.get("override") is True or str(raw.get("rule_type", "")).lower() == "override_deny":
        return RuleAction.OVERRIDE_DENY
    return RuleAction.DENY


def index_rules(rule_sets: Sequence[Mapping[str, Any]], *, labels: Mapping[str, tuple[str, str]] | None = None,
                names: Mapping[str, str] | None = None) -> dict[str, RuleRef]:
    """Every allow, deny and override-deny rule by href. Rule objects name labels, IP lists and services by
    href only; `labels` and `names` (read from the PCE) give them their names."""
    labels, names = labels or {}, names or {}
    out: dict[str, RuleRef] = {}
    for rs in rule_sets:
        for raw in rs.get("rules") or ():
            if raw.get("href"):
                out[raw["href"]] = _rule(raw, RuleAction.ALLOW, rs, labels, names)
        for raw in rs.get("deny_rules") or ():
            if raw.get("href"):
                out[raw["href"]] = _rule(raw, _deny_type(raw), rs, labels, names)
    return out


@dataclass(frozen=True)
class DraftView:
    draft_decision: str
    deny_rule_hrefs: tuple[str, ...]
    override_deny_hrefs: tuple[str, ...]
    allow_rule_hrefs: tuple[str, ...]
    essential_service_rules: tuple[str, ...]


def _hrefs(items: Any) -> tuple[str, ...]:
    return tuple(str(i["href"]) for i in items or () if isinstance(i, Mapping) and i.get("href"))


def parse_draft(raw: Mapping[str, Any]) -> DraftView:
    """A flow's draft decision (an open domain: unknown values pass through) and the rules behind it."""
    rules = [r for r in raw.get("rules") or () if isinstance(r, Mapping)]
    return DraftView(
        draft_decision=parse_draft_policy_decision(str(raw.get("draft_policy_decision") or "unknown")),
        deny_rule_hrefs=_hrefs(raw.get("enforcement_boundaries")),
        override_deny_hrefs=_hrefs(raw.get("override_deny_rules")),
        allow_rule_hrefs=_hrefs(rules),
        essential_service_rules=tuple(str(r["essential_service_rule"]) for r in rules if r.get("essential_service_rule")))


_SEARCH_BUCKETS = (("sec_rules", RuleAction.ALLOW), ("deny_rules", RuleAction.DENY),
                   ("override_deny_rules", RuleAction.OVERRIDE_DENY))


def parse_rule_search(body: Any) -> list[RuleRef]:
    """The rules a Rule Search answered with; each carries its rule set, and its labels come with key and
    value (unlike rule set reads)."""
    if not isinstance(body, Mapping):
        return []
    out = []
    for bucket, rule_type in _SEARCH_BUCKETS:
        for raw in body.get(bucket) or ():
            if isinstance(raw, Mapping) and raw.get("href"):
                rs = raw.get("rule_set") if isinstance(raw.get("rule_set"), Mapping) else {}
                out.append(_rule(raw, rule_type, rs or {}, {}, {}))
    return out


def _in_range(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, rng: Mapping[str, Any]) -> bool:
    frm, to = rng.get("from_ip"), rng.get("to_ip")
    if not frm:
        return False
    try:
        if to:
            return ipaddress.ip_address(frm) <= ip <= ipaddress.ip_address(to)  # type: ignore[operator]
        if "/" in str(frm):
            return ip in ipaddress.ip_network(str(frm), strict=False)
        return ip == ipaddress.ip_address(frm)
    except (ValueError, TypeError):
        return False


def _size(rng: Mapping[str, Any]) -> int:
    frm, to = rng.get("from_ip"), rng.get("to_ip")
    try:
        if to:
            return int(ipaddress.ip_address(str(to))) - int(ipaddress.ip_address(str(frm))) + 1
        if "/" in str(frm):
            return ipaddress.ip_network(str(frm), strict=False).num_addresses
        return 1
    except (ValueError, TypeError):
        return 0


def iplist_href_for_ip(ip_lists: Sequence[Mapping[str, Any]], ip_text: str) -> str | None:
    """The narrowest IP list whose included ranges hold the address and whose excluded ranges do not. Every
    PCE has an "Any (0.0.0.0/0)" list: the narrowest match keeps a corporate list ahead of it, while a public
    address still lands on Any — the honest answer (5.x lab fact, 2026-09-03)."""
    try:
        ip = ipaddress.ip_address(ip_text)
    except ValueError:
        return None
    best: tuple[int, str] | None = None
    for ipl in ip_lists:
        ranges = ipl.get("ip_ranges") or []
        included = [r for r in ranges if not r.get("exclusion") and _in_range(ip, r)]
        if not included or not ipl.get("href") or any(_in_range(ip, r) for r in ranges if r.get("exclusion")):
            continue
        size = min(_size(r) for r in included)
        if best is None or size < best[0]:
            best = (size, str(ipl["href"]))
    return best[1] if best else None
