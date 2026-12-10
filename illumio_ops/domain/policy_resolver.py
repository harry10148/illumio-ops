"""IP list CIDR expansion used by inventory collection."""
from __future__ import annotations

import ipaddress
from collections.abc import Mapping
from typing import Any


def _network(value: str) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network] | None:
    """An address, CIDR or a-b range as networks; None for what is not one (ANY, an FQDN, a summary token)."""
    try:
        if "-" in value:
            a, b = (ipaddress.ip_address(x.strip()) for x in value.split("-", 1))
            return list(ipaddress.summarize_address_range(a, b))
        return [ipaddress.ip_network(value, strict=False)]
    except (ValueError, TypeError):
        return None


def _minus(nets: list[Any], excluded: list[Any]) -> list[Any]:
    for ex in excluded:
        nxt: list[Any] = []
        for n in nets:
            if n.version != ex.version or not n.overlaps(ex):
                nxt.append(n)
            elif not ex.supernet_of(n):  # n contains part of ex: keep the rest
                nxt.extend(n.address_exclude(ex))
        nets = nxt
    return nets


def _subtract(values: list[str], excludes: set[str]) -> list[str]:
    """values minus the excluded addresses, by containment, not by string (security review): an excluded CIDR
    removes the hosts and the part of a wider network it covers. What is not an address (an FQDN) is removed only
    by an identical exclusion. Single hosts are set lookups; network arithmetic only where a side is wider than one
    host (security review: 5,000 x 5,000 hosts took 28 s)."""
    if not excludes:
        return values
    hosts: set[Any] = set()
    wide: list[Any] = []
    for e in excludes:
        for n in _network(e) or []:
            (hosts.add(n.network_address) if n.num_addresses == 1 else wide.append(n))
    if not hosts and not wide:
        return [v for v in values if v not in excludes]
    out: list[str] = []
    for v in values:
        if v in excludes:
            continue
        nets = _network(v)
        if nets is None:
            out.append(v)
        elif len(nets) == 1 and nets[0].num_addresses == 1:
            addr = nets[0].network_address
            if addr not in hosts and not any(addr in w for w in wide):
                out.append(v)
        else:
            inside = [ipaddress.ip_network(h) for h in hosts if any(h in n for n in nets)]
            rest = _minus(nets, [*wide, *inside])
            if rest == nets:
                out.append(v)
            else:
                out.extend(str(n.network_address) if n.num_addresses == 1 else str(n) for n in rest)
    return out


def _ip_list_values(ranges: list[dict[str, Any]]) -> list[str]:
    """An IP list's ranges with its exclusion ranges taken out (security review: 5.x listed an excluded range as
    included)."""
    def text(r: dict[str, Any]) -> str | None:
        frm, to = r.get("from_ip"), r.get("to_ip")
        return f"{frm}-{to}" if frm and to else (str(frm) if frm else None)
    inc = [t for r in ranges if not r.get("exclusion") and (t := text(r))]
    exc = {t for r in ranges if r.get("exclusion") and (t := text(r))}
    return _subtract(inc, exc)


def ip_list_networks(ipl: Mapping[str, Any]) -> tuple[str, ...]:
    """An IP list's networks, its exclusions taken out; an FQDN has no address to compare and is dropped."""
    out = [str(n) for v in _ip_list_values(ipl.get("ip_ranges") or []) for n in _network(v) or []]
    return tuple(dict.fromkeys(out))

