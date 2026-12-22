"""Unmanaged-address content for the new-connections report (spec §6.5.5 盤點): addresses without a VEN that
managed hosts talk to, from daily rollups — which could get a VEN, which use management ports, which are public."""
from __future__ import annotations

import ipaddress
import json
import sqlite3
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from illumio_ops.domain.netaddr import address_scope
from illumio_ops.domain.report import (
    FINDING_HOSTS_MAX,
    Column,
    Finding,
    Kpi,
    Section,
    TableBlock,
)
from illumio_ops.domain.values import Severity
from illumio_ops.services.analysis.context import load_lateral_context
from illumio_ops.services.reports import reads
from illumio_ops.services.reports.common import (
    DECISION_KEYS,
    host_keys,
    port_text,
    tr,
    utc_days_note,
)
from illumio_ops.services.reports.generate import (
    coverage_text,
    previous_period,
    traffic_covered,
)
from illumio_ops.services.reports.registry import BuildInput

ROW_LIMIT = 100_000
PUBLIC_ROWS = 10  # public addresses listed on their own (by managed hosts reached); the whole list has them all
CANDIDATE_MIN_PEERS = 3
TOP_PORTS = 3
SCOPE_KEYS = {"public": "rpt_unm_public", "private": "rpt_unm_private", "shared": "rpt_unm_shared",
              "multicast": "rpt_unm_multicast", "other": "rpt_unm_other"}


def _public(address: str) -> bool:
    """An address on the internet: not a multicast group, which the counts and the public list called public
    (239.255.255.250, SSDP on the local network, headed the public list on .135, 2026-12-11)."""
    return address_scope(address) == "public"
# One side of each rollup row is a managed host and the other an address without a VEN.
_SIDES = ("SELECT src_key AS ep, 'in' AS dir, dst_key AS peer, port, proto, policy_decision, connections, day "
          "FROM flow_rollup_daily WHERE day >= ? AND day <= ? AND src_key LIKE 'ip:%' AND dst_key NOT LIKE 'ip:%' "
          "UNION ALL "
          "SELECT dst_key, 'out', src_key, port, proto, policy_decision, connections, day "
          "FROM flow_rollup_daily WHERE day >= ? AND day <= ? AND dst_key LIKE 'ip:%' AND src_key NOT LIKE 'ip:%'")


def _can_be_host(address: str, directed_broadcasts: set[ipaddress.IPv4Address] | None = None) -> bool:
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return True
    return not (parsed.is_unspecified or parsed.is_multicast or parsed.is_loopback
                or parsed == ipaddress.IPv4Address("255.255.255.255")
                or (isinstance(parsed, ipaddress.IPv4Address) and directed_broadcasts is not None
                    and parsed in directed_broadcasts))


def _directed_broadcasts(conn: sqlite3.Connection) -> set[ipaddress.IPv4Address]:
    out: set[ipaddress.IPv4Address] = set()
    for (networks_json,) in conn.execute("SELECT networks_json FROM workloads WHERE networks_json IS NOT NULL"):
        try:
            networks = json.loads(networks_json)
        except (TypeError, ValueError):
            continue
        if not isinstance(networks, list):
            continue
        for value in networks:
            if not isinstance(value, str):
                continue
            try:
                network = ipaddress.ip_network(value, strict=False)
            except ValueError:
                continue
            if isinstance(network, ipaddress.IPv4Network) and network.prefixlen <= 30:
                out.add(network.broadcast_address)
    return out


@dataclass
class _Endpoint:
    key: str
    dirs: set[str]
    peers: int
    connections: int
    first_day: str
    last_day: str
    decisions: list[str]
    ports: list[tuple[int, int, int]] = field(default_factory=list)  # (connections, port, proto), busiest first
    admin_in: list[tuple[int, int]] = field(default_factory=list)    # management ports it connected to managed hosts on
    admin_peers: int = 0                                               # managed hosts it reached on those ports
    admin_peer_keys: list[str] = field(default_factory=list)          # those hosts, the most connections first

    @property
    def address(self) -> str:
        return self.key[3:]


def _endpoints(conn: sqlite3.Connection, days: tuple[str, str],
               admin: list[tuple[int, int | None]]) -> dict[str, _Endpoint]:
    params = [*days, *days]
    out = {r[0]: _Endpoint(key=r[0], dirs=set(str(r[1]).split(",")), peers=r[2], connections=r[3], first_day=r[4],
                           last_day=r[5], decisions=sorted(set(str(r[6]).split(","))))
           for r in conn.execute(f"SELECT ep, group_concat(DISTINCT dir), COUNT(DISTINCT peer), SUM(connections), "
                                 f"MIN(day), MAX(day), group_concat(DISTINCT policy_decision) FROM ({_SIDES}) "
                                 "GROUP BY ep", params)}
    by_port: dict[str, list[tuple[int, int, int]]] = defaultdict(list)
    for ep, port, proto, n in conn.execute(f"SELECT ep, port, proto, SUM(connections) FROM ({_SIDES}) "
                                           "GROUP BY ep, port, proto", params):
        by_port[ep].append((int(n), port, proto))
    for ep, ports in by_port.items():
        if ep in out:
            out[ep].ports = sorted(ports, key=lambda x: (-x[0], x[1]))
    if admin:  # only connections the unmanaged end started into managed hosts (dir 'in'), on management ports
        clause, admin_params = reads.port_clause(admin)
        inbound = f"SELECT * FROM ({_SIDES}) WHERE dir = 'in' AND {clause}"
        for ep, port, proto in conn.execute(f"SELECT DISTINCT ep, port, proto FROM ({inbound}) ORDER BY port",
                                            [*params, *admin_params]):
            out[ep].admin_in.append((port, proto))
        for ep, peers in conn.execute(f"SELECT ep, COUNT(DISTINCT peer) FROM ({inbound}) GROUP BY ep",
                                      [*params, *admin_params]):
            out[ep].admin_peers = int(peers)
        for ep, peer in conn.execute(f"SELECT ep, peer FROM ({inbound}) GROUP BY ep, peer "
                                     "ORDER BY ep, SUM(connections) DESC, peer", [*params, *admin_params]):
            out[ep].admin_peer_keys.append(str(peer))
    return out


@dataclass(frozen=True)
class UnmanagedContent:
    kpis: tuple[Kpi, ...]
    sections: tuple[Section, ...]
    findings: tuple[Finding, ...]
    finding_sources: frozenset[str]
    data_quality: tuple[str, ...]


def build_unmanaged_content(inp: BuildInput) -> UnmanagedContent:
    lang = inp.lang

    def t(msg: str, /, **params: object) -> str:
        return tr(lang, msg, **params)

    lc = load_lateral_context(inp.ctx, now=inp.now)
    admin = [(e.port, e.proto) for e in lc.admin_ports.entries]
    prev_start, _ = previous_period(inp.start, inp.end, inp.tz)
    prev_known = traffic_covered(inp.ctx, prev_start, inp.start, now=inp.now)
    with reads.reading(inp.ctx) as conn:
        now_eps = _endpoints(conn, reads.utc_days(inp.start, inp.end), admin)
        before_eps = _endpoints(conn, reads.utc_days(prev_start, inp.start), admin) if prev_known else {}
        directed_broadcasts = _directed_broadcasts(conn)

    def counts(eps: dict[str, _Endpoint]) -> dict[str, int]:
        return {"total": len(eps), "private": sum(1 for e in eps.values() if not _public(e.address)),
                "admin_sources": sum(1 for e in eps.values() if e.admin_in),
                "public": sum(1 for e in eps.values() if _public(e.address))}

    now_c, before_c = counts(now_eps), counts(before_eps)
    labels = {"total": ("unm_total", "rpt_unm_kpi_total"),
              "private": ("unm_private", "rpt_unm_kpi_private"),
              "admin_sources": ("unm_admin_sources", "rpt_unm_kpi_admin_sources"),
              "public": ("unm_public", "rpt_unm_kpi_public")}
    kpis = tuple(Kpi(key=key, label=t(label), value=now_c[source],
                     previous=before_c[source] if prev_known else None, better="lower")
                 for source, (key, label) in labels.items())

    def direction(e: _Endpoint) -> str:
        if e.dirs >= {"in", "out"}:
            return t("rpt_unm_dir_both")
        return t("rpt_unm_dir_in") if "in" in e.dirs else t("rpt_unm_dir_out")

    def scope(e: _Endpoint) -> str:
        return t(SCOPE_KEYS[address_scope(e.address)])

    def top_ports(e: _Endpoint) -> str:
        return ", ".join(port_text(p, q) for _, p, q in e.ports[:TOP_PORTS])

    def decisions(e: _Endpoint) -> str:
        return ", ".join(t(DECISION_KEYS.get(d, "decision_unknown")) for d in e.decisions)

    ordered = sorted(now_eps.values(), key=lambda e: (-e.peers, -e.connections, e.key))
    columns = (Column(key="address", label=t("rpt_col_address"), kind="host"),
               Column(key="scope", label=t("rpt_col_scope")),
               Column(key="direction", label=t("rpt_col_direction")),
               Column(key="peers", label=t("rpt_col_managed_peers"), kind="number"),
               Column(key="connections", label=t("rpt_col_connections"), kind="number"),
               Column(key="ports", label=t("rpt_col_top_ports")), Column(key="decisions", label=t("rpt_col_decisions")),
               Column(key="first", label=t("rpt_col_first_day")), Column(key="last", label=t("rpt_col_last_day")))

    def row(e: _Endpoint) -> tuple[Any, ...]:
        return (e.address, scope(e), direction(e), e.peers, e.connections, top_ports(e), decisions(e), e.first_day,
                e.last_day)

    def keys(eps: Sequence[_Endpoint]) -> dict[str, tuple[str | None, ...]]:
        return host_keys(address=(e.key for e in eps))  # ip:<address>: the host page opens for an address too

    # The page's tables leave out what the whole list has beside them (the kind of address, the days): nine columns
    # took a landscape page each.
    brief = tuple(c for c in columns if c.key in ("address", "direction", "peers", "connections", "ports", "decisions"))

    def brief_row(e: _Endpoint) -> tuple[Any, ...]:
        return (e.address, direction(e), e.peers, e.connections, top_ports(e), decisions(e))
    shown = ordered[:ROW_LIMIT]
    # The whole list, public ones included, runs to thousands of rows: the XLSX holds every row.
    all_table = TableBlock(title=t("rpt_unm_tbl_all"), columns=columns, rows=tuple(row(e) for e in shown),
                           total_rows=len(ordered), empty_text=t("rpt_unm_none"), xlsx_only=bool(ordered),
                           host_keys=keys(shown), host_section="connections",
                           limit_note=t("rpt_limit_top", shown=f"{len(shown):,}", total=f"{len(ordered):,}")
                           if len(ordered) > len(shown) else None)
    candidates = [e for e in ordered if _can_be_host(e.address, directed_broadcasts) and not _public(e.address)
                  and e.peers >= CANDIDATE_MIN_PEERS]
    cand_table = TableBlock(title=t("rpt_unm_tbl_candidates"), columns=brief,
                            rows=tuple(brief_row(e) for e in candidates), total_rows=len(candidates),
                            host_keys=keys(candidates), host_section="connections",
                            empty_text=t("rpt_unm_candidates_none", n=CANDIDATE_MIN_PEERS))
    admin_eps = sorted((e for e in ordered if e.admin_in), key=lambda e: (-e.admin_peers, e.key))
    admin_table = TableBlock(title=t("rpt_unm_tbl_admin"), columns=(
        Column(key="address", label=t("rpt_col_address"), kind="host"), Column(key="scope", label=t("rpt_col_scope")),
        Column(key="ports", label=t("rpt_col_admin_ports")),
        Column(key="peers", label=t("rpt_col_managed_peers"), kind="number")),
        rows=tuple((e.address, scope(e), ", ".join(port_text(p, q) for p, q in e.admin_in), e.admin_peers)
                   for e in admin_eps),
        total_rows=len(admin_eps), empty_text=t("rpt_unm_admin_none"), host_keys=keys(admin_eps),
        host_section="connections")
    public = [e for e in ordered if _public(e.address)]
    top_public = public[:PUBLIC_ROWS]
    public_table = TableBlock(title=t("rpt_unm_tbl_public"), columns=brief,
                              rows=tuple(brief_row(e) for e in top_public),
                              total_rows=len(public), empty_text=t("rpt_unm_public_none"),
                              host_keys=keys(top_public), host_section="connections",
                              limit_note=t("rpt_unm_public_top", n=PUBLIC_ROWS, total=f"{len(public):,}") if len(public) > PUBLIC_ROWS else None)
    # an internet source first, then by managed hosts reached: the findings run from the highest severity down
    flagged = sorted(admin_eps, key=lambda e: (not _public(e.address), -e.admin_peers, e.key))[:5]
    from illumio_ops.services.hosts import display_names
    peer_names = display_names(inp.ctx, {k for e in flagged for k in e.admin_peer_keys[:FINDING_HOSTS_MAX]},
                               lang=lang)
    findings = tuple(Finding(severity=Severity.MEDIUM if not _public(e.address) else Severity.HIGH,
                             hosts=tuple(peer_names.get(k) or k for k in e.admin_peer_keys[:FINDING_HOSTS_MAX]),
                             hosts_more=max(0, len(e.admin_peer_keys) - FINDING_HOSTS_MAX),
                             title=t("rpt_unm_finding_admin", address=e.address,
                                     ports=", ".join(port_text(p, q) for p, q in e.admin_in), peers=e.admin_peers),
                             why=t("rpt_unm_why_admin_public" if _public(e.address) else "rpt_unm_why_admin"),
                             action=t("rpt_unm_action_admin_public" if _public(e.address) else "rpt_unm_action_admin"),
                             action_code="unmanaged",
                             action_short=t("rpt_act_unmanaged"),
                             action_focus=t("rpt_unm_focus", address=e.address, peers=e.admin_peers))
                     for e in flagged)
    cov = coverage_text(inp.ctx, inp.start, inp.end, lang, now=inp.now, tz=inp.tz)
    quality = (*cov.lines, *utc_days_note(inp.start, inp.end, lang))
    intro = " ".join((t("rpt_unm_intro"), t("rpt_unm_candidates_intro", n=CANDIDATE_MIN_PEERS)))
    return UnmanagedContent(
        kpis=kpis,
        findings=findings,
        finding_sources=frozenset(e.key for e in flagged),
        data_quality=quality,
        sections=(Section(id="unmanaged", title=t("rpt_unm_sec"), intro=intro,
                          blocks=(cand_table, admin_table, public_table, all_table)),))
