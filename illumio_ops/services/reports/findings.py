"""The findings engine (5.x B001–B009 and L001–L010 over the v6 flow store; P5b-1 Task 2).

The period's primary flow rows are read once, grouped in SQLite into a temporary table (millions of groups at 1,000
hosts never enter Python); every rule is a query on that table. "Flows" are connection records (COUNT of primary
rows), as 5.x counted rows. What differs from 5.x:
- B001 grades by environment instead of comparing /24 subnets (works for IPv6; 5.x's subnet test was string slicing).
- Port sets are protocol-aware: a UDP reply on an ephemeral port numbered 445 is not SMB.
- Management ports (B006, L006, L008, L010) are the configured remote-execution class the detectors read.
- L006 reads the stored exposure graph (hosts) instead of a second BFS over apps.
- B008 compares each source → destination × port total over the period (rows are per-day buckets).
- INFO (B009) becomes LOW: v6 severities start at low.
- A rule that raises is reported as not evaluated; the others still run (5.x showed one ENG01 card).
- A rule that counts flows "not blocked", or takes a share, counts the flows the PCE reported a decision for
  (UI redesign spec §9.2, from 6.10.0): B001, B004, B005, B006, L002, L005, L007. A flow without a decision is neither
  allowed nor a risk left open — it is listed in the reports' own chapter. The rules that ask whether something
  happened at all (B007, B008, B009, L001) read every flow, as before; the others name the decision they count.
"""
from __future__ import annotations

import dataclasses
import json
import sqlite3
import traceback
from collections.abc import Callable, Collection, Sequence
from datetime import datetime
from typing import Any

from loguru import logger

from illumio_ops.domain.filter import FilterSpec
from illumio_ops.domain.findings_rules import (
    ACTION_CODES,
    ACTION_SHORT_KEYS,
    BY_ID,
    CATEGORY_KEYS,
    CLEARTEXT_PORTS,
    CRITICAL_PORTS,
    DB_PORTS,
    DISCOVERY_PORTS,
    HIGH_PORTS,
    IDENTITY_PORTS,
    MEDIUM_PORTS,
    WINDOWS_MGMT_PORTS,
    RuleOutcome,
    ranked,
)
from illumio_ops.domain.identity import key_outside
from illumio_ops.domain.report import (
    FINDING_HOSTS_MAX,
    Column,
    Finding,
    Section,
    TableBlock,
    techniques_text,
)
from illumio_ops.domain.values import Language, PortClass, Severity
from illumio_ops.services import flowsource
from illumio_ops.services.analysis.context import load_lateral_context
from illumio_ops.services.context import AppContext
from illumio_ops.services.reports import reads
from illumio_ops.services.reports.common import (
    analysis_window,
    earlier_record,
    host_name,
    pb_deny_sentence,
    port_text,
    severity_name,
    tr,
    traced_host_names,
    workload_hrefs,
)
from illumio_ops.services.reports.finish import NOT_RUN_REASONS
from illumio_ops.settings.schema import ReportRuleThresholds
from illumio_ops.store.flowdb import analysis

MiB = 1024 * 1024
TOP = 5
_AGG = "rpt_agg"
_PAIRS = "rpt_pairs"


def _ports(pairs: Collection[tuple[int, int | None]]) -> tuple[str, list[Any]]:
    return reads.port_clause(sorted(pairs, key=str))


CROSS_ENV = "src_env != '' AND dst_env != '' AND src_env != dst_env"
# On the grouped rows (flowsource.group_for_findings): the PCE gave the flow a decision, and that decision is not
# "blocked" (allowed or potentially blocked). The decisions themselves are spelled once, in flowsource.
DECIDED = "decided = 1"
NOT_BLOCKED = f"{DECIDED} AND decision != 'blocked'"
# The destination inside the estate (not a public address no workload holds, domain.detectors.beyond_estate). The
# rules that read a port as the service on it, or count destinations a host could move on to, keep to these: at a
# public address the far end picks the port (a peer-to-peer client's peers listen on 88, 445, 5938 …), and the
# internet is not where a host spreads. Lab .106, 2026-12-02..12-08: one account "reached 111,954 hosts", all but a
# few of them a BitTorrent client's peers. Transfers out (B008, L009) count every destination.
INSIDE = "dst_outside = 0"


class _Run:
    def __init__(self, conn: sqlite3.Connection, t: ReportRuleThresholds, lang: Language, admin: set[tuple[int, int | None]],
                 names: Callable[[str], str], exposure: dict[str, Any] | None,
                 earlier: Callable[[str], bool] = lambda key: False) -> None:
        self.conn, self.t, self.lang, self.admin, self.names, self.exposure = conn, t, lang, admin, names, exposure
        self.earlier = earlier  # an earlier record of a host now known by another key (common.earlier_record)
        self.hosts: list[str] = []  # the hosts the current rule's rankings named (RuleOutcome.hosts)
        self.hosts_top = False

    def pb_reasons(self, cond: str, params: list[Any]) -> tuple[int, int]:
        """Of the Potentially Blocked flows `cond` matches: how many the PCE said a Deny Rule decided, and how many
        carry no known reason (RuleOutcome.pb_deny, pb_unsure)."""
        pb = f"({cond}) AND decision = 'potentially_blocked'"
        return self.sum(pb, params, "deny_flows"), self.sum(pb, params, "unsure_flows")

    def sum(self, cond: str, params: list[Any], column: str = "flows") -> int:
        return int(self.conn.execute(f"SELECT COALESCE(SUM({column}), 0) FROM {_AGG} WHERE {cond}",
                                     params).fetchone()[0])

    def top(self, sql: str, params: list[Any]) -> tuple[str, str]:
        """'name (n), …' for the top rows of a (key, count) query, and the name of the first row (a rule's focus):
        one read gives both, and the first name is never cut back out of the joined text (a name may hold a comma)."""
        rows = [(self.names(str(k)), n) for k, n in self.conn.execute(sql + f" LIMIT {TOP}", params)]
        if sql.startswith(("SELECT src_key", "SELECT dst_key")):
            self.hosts += [name for name, _ in rows]
            self.hosts_top = self.hosts_top or len(rows) == TOP
        return ", ".join(f"{name} ({n:,})" for name, n in rows), rows[0][0] if rows else ""

    def ports_text(self, cond: str, params: list[Any]) -> str:
        """The top ports, and how many more with how many flows: the list adds up to the count it follows ("these
        305 flows' ports" listed 304: 6.19.2 reader test, .106)."""
        rows = self.conn.execute(f"SELECT port, proto, SUM(flows) AS n FROM {_AGG} WHERE {cond} GROUP BY port, proto "
                                 "ORDER BY n DESC", params).fetchall()
        text = ", ".join(f"{port_text(p, q)} ({n:,})" for p, q, n in rows[:TOP])
        if len(rows) > TOP:
            text += tr(self.lang, "rpt_ports_more", n=f"{len(rows) - TOP:,}", flows=f"{sum(r[2] for r in rows[TOP:]):,}")
        return text


def _b001(r: _Run) -> RuleOutcome | None:
    pc, pp = _ports(CRITICAL_PORTS)
    base = f"{pc} AND {NOT_BLOCKED} AND {INSIDE}"
    total = r.sum(base, pp)
    if not total:
        return None
    allowed = r.sum(f"{base} AND decision = 'allowed'", pp)
    pb = r.sum(f"{base} AND decision = 'potentially_blocked'", pp)
    cross = r.sum(f"{base} AND {CROSS_ENV}", pp)
    cross_allowed = r.sum(f"{base} AND {CROSS_ENV} AND decision = 'allowed'", pp)
    top, first = r.top(f"SELECT dst_key, SUM(flows) n FROM {_AGG} WHERE {base} GROUP BY dst_key ORDER BY n DESC", pp)
    deny, unsure = r.pb_reasons(base, pp)
    params = {"n_total": total, "n_allowed": allowed, "n_pb": pb, "n_cross_env": cross,
              "named_ports": r.ports_text(base, pp), "top_destinations": top}
    if cross:
        # the advice is about the cross-environment flows: their ports and destinations, not those of all of them
        # (it named the whole batch's, which did not add up to its count: 6.19.1 reader test, .106)
        crossing = f"{base} AND {CROSS_ENV}"
        params["cross_ports"] = r.ports_text(crossing, pp)
        params["cross_destinations"] = ", ".join(f"{r.names(str(k))} ({n:,})" for k, n in r.conn.execute(
            f"SELECT dst_key, SUM(flows) n FROM {_AGG} WHERE {crossing} GROUP BY dst_key ORDER BY n DESC LIMIT {TOP}",
            pp))  # not r.top: these hosts are among the finding's already
        rec = "rpt_rule_b001_rec_critical_cross_env" if cross_allowed else "rpt_rule_b001_rec_pb_cross_env"
        return RuleOutcome("B001", Severity.CRITICAL, "rpt_rule_b001_desc", rec, params, focus=first,
                           pb_deny=deny, pb_unsure=unsure)
    if allowed:
        return RuleOutcome("B001", Severity.HIGH, "rpt_rule_b001_desc", "rpt_rule_b001_rec_allowed", params,
                           focus=first, pb_deny=deny, pb_unsure=unsure)
    return RuleOutcome("B001", Severity.MEDIUM, "rpt_rule_b001_desc", "rpt_rule_b001_rec_pb", params, focus=first,
                       pb_deny=deny, pb_unsure=unsure)


def _simple(rule_id: str, ports: Collection[tuple[int, int | None]], decision: str, severity: Severity,
            desc: str, rec: str) -> Callable[[_Run], RuleOutcome | None]:
    def rule(r: _Run) -> RuleOutcome | None:
        pc, pp = _ports(ports)
        cond = f"{pc} AND decision = '{decision}' AND {INSIDE}"
        n = r.sum(cond, pp)
        if not n:
            return None
        top, first = r.top(f"SELECT dst_key, SUM(flows) n FROM {_AGG} WHERE {cond} GROUP BY dst_key ORDER BY n DESC",
                           pp)
        deny, unsure = r.pb_reasons(cond, pp)
        return RuleOutcome(rule_id, severity, desc, rec, {
            "n_flows": n, "named_ports": r.ports_text(cond, pp),
            "unique_src": r.conn.execute(f"SELECT COUNT(DISTINCT src_key) FROM {_AGG} WHERE {cond}", pp).fetchone()[0],
            "top_destinations": top}, focus=first, pb_deny=deny, pb_unsure=unsure)
    return rule


def _b004(r: _Run) -> RuleOutcome | None:
    cond = f"src_managed = 0 AND {DECIDED}"
    n = r.sum(cond, [])
    if n <= r.t.unmanaged_connection:
        return None
    top, first = r.top(f"SELECT src_key, SUM(flows) n FROM {_AGG} WHERE {cond} GROUP BY src_key "
                       "ORDER BY n DESC", [])
    return RuleOutcome("B004", Severity.MEDIUM, "rpt_rule_b004_desc", "rpt_rule_b004_rec", {
        "n_flows": n, "threshold": r.t.unmanaged_connection, "top_sources": top}, focus=first)


def _b005(r: _Run) -> RuleOutcome | None:
    total = r.sum(DECIDED, [])
    if not total:  # no flow carries a decision: there is nothing to take a share of
        return None
    pct = 100 * r.sum("decision = 'allowed'", []) / total
    if pct >= r.t.min_policy_coverage_pct:
        return None
    # the share by connections too: the report's other numbers are by connections, and one record can hold many,
    # so the two differ a lot (.106: 0.2% of the records, 16.9% of the connections) and a reader saw a contradiction
    connections = r.sum(DECIDED, [], column="connections")
    conn_pct = 100 * r.sum("decision = 'allowed'", [], column="connections") / connections if connections else 0.0
    # the same share both ways says so, not "the two differ" (.135: 0.0% and 0.0%, 6.19.3 acceptance)
    desc = "rpt_rule_b005_desc_same" if f"{pct:.1f}" == f"{conn_pct:.1f}" else "rpt_rule_b005_desc"
    return RuleOutcome("B005", Severity.MEDIUM, desc, "rpt_rule_b005_rec", {
        "coverage_pct": f"{pct:.1f}", "threshold": f"{r.t.min_policy_coverage_pct:g}", "n_flows": total,
        "coverage_conn_pct": f"{conn_pct:.1f}"})


def _fanout(r: _Run, cond: str, params: list[Any], key: str, limit: int) -> list[tuple[str, int]]:
    return [(k, n) for k, n in r.conn.execute(
        f"SELECT {key}, COUNT(DISTINCT dst_key) AS n FROM {_AGG} WHERE {cond} GROUP BY {key} HAVING n > ? "
        "ORDER BY n DESC", [*params, limit])]


def _b006(r: _Run) -> RuleOutcome | None:
    pc, pp = _ports(r.admin)
    base = f"{pc} AND {NOT_BLOCKED} AND {INSIDE}"
    over = _fanout(r, base, pp, "src_key", r.t.lateral_outbound_dst)
    if not over:
        return None
    allowed_over = _fanout(r, f"{base} AND decision = 'allowed'", pp, "src_key", r.t.lateral_outbound_dst)
    sev, rec = ((Severity.HIGH, "rpt_rule_b006_rec_allowed") if allowed_over
                else (Severity.MEDIUM, "rpt_rule_b006_rec_pb"))
    return RuleOutcome("B006", sev, "rpt_rule_b006_desc", rec, {
        "n_sources": len(over), "threshold": r.t.lateral_outbound_dst,
        "top_sources": ", ".join(f"{r.names(k)} ({n})" for k, n in over[:TOP])}, focus=r.names(over[0][0]))


# A machine's own accounts: root, a macOS daemon's _account, NT AUTHORITY\SYSTEM. Two hosts' root are two accounts, so
# they are counted per host; a domain account (CORP\alice, alice@corp) is one account wherever it signs in. The user
# column holds \ and @ spellings lower-cased (domain.segment.user_key_sql).
_LOCAL_USER = ("(instr(user, '\\') = 0 AND instr(user, '@') = 0 OR "
               + " OR ".join(f"user LIKE '{p}\\%'" for p in ("nt authority", "builtin", "nt service", "window manager",
                                                             "font driver host")) + ")")
_ACCOUNT = f"CASE WHEN {_LOCAL_USER} THEN user || char(31) || src_key ELSE user END"


def _b007(r: _Run) -> RuleOutcome | None:
    # On the ports an account signs in or runs commands over (L008's): every port counted the daemons' own traffic as
    # an account's — mDNS for _mdnsresponder, AirPlay and SSDP for a Mac's root — and asked for HR records and
    # rotated credentials for it (lab .106, 2026-12-02..12-08)
    pc, pp = _ports(r.admin | WINDOWS_MGMT_PORTS | DB_PORTS | IDENTITY_PORTS)
    over = _fanout(r, f"user != '' AND {pc} AND {INSIDE}", pp, _ACCOUNT, r.t.user_destination)
    if not over:
        return None

    def account(key: str) -> str:
        user, _, src = key.partition("\x1f")
        return tr(r.lang, "rpt_local_account", user=user, host=r.names(src)) if src else user
    return RuleOutcome("B007", Severity.HIGH, "rpt_rule_b007_desc", "rpt_rule_b007_rec", {
        "n_users": len(over), "threshold": r.t.user_destination,
        "top_users": ", ".join(f"{account(k)} ({n})" for k, n in over[:TOP])}, focus=account(over[0][0]))


def _b008(r: _Run) -> RuleOutcome | None:
    # The per-pair totals stay in SQLite (millions of pairs at scale); only the order statistics come out.
    r.conn.execute(f"DROP TABLE IF EXISTS temp.{_PAIRS}")
    r.conn.execute(f"CREATE TEMP TABLE {_PAIRS} AS SELECT src_key, dst_key, port, proto, SUM(bytes) AS b "
                   f"FROM {_AGG} WHERE bytes_rows > 0 GROUP BY src_key, dst_key, port, proto")
    n = int(r.conn.execute(f"SELECT COUNT(*) FROM {_PAIRS}").fetchone()[0])
    if n < 2:
        return None

    def nth(k: int) -> float:
        return float(r.conn.execute(f"SELECT b FROM {_PAIRS} ORDER BY b LIMIT 1 OFFSET ?", (k,)).fetchone()[0])
    p = nth(min(n - 1, int(n * r.t.high_bytes_percentile / 100)))
    mid = nth(n // 2) if n % 2 else (nth(n // 2 - 1) + nth(n // 2)) / 2
    limit = max(p, r.t.high_bytes_median_factor * mid, r.t.high_bytes_min_mb * MiB)
    n_out = int(r.conn.execute(f"SELECT COUNT(*) FROM {_PAIRS} WHERE b > ?", (limit,)).fetchone()[0])
    if not n_out:
        return None
    rows = r.conn.execute(f"SELECT src_key, dst_key, port, proto, b FROM {_PAIRS} WHERE b > ? ORDER BY b DESC "
                          f"LIMIT {TOP}", (limit,)).fetchall()
    pairs = [(f"{r.names(s_)} → {r.names(d)} {port_text(p_, q)}", b) for s_, d, p_, q, b in rows]
    return RuleOutcome("B008", Severity.MEDIUM, "rpt_rule_b008_desc", "rpt_rule_b008_rec", {
        "n_outliers": n_out, "limit_mb": f"{limit / MiB:.1f}", "n_with_bytes": n,
        "top_pairs": ", ".join(f"{pair} ({b / MiB:.1f} MB)" for pair, b in pairs)}, focus=pairs[0][0])


def _b009(r: _Run) -> RuleOutcome | None:
    n = r.sum(CROSS_ENV, [])
    if n <= r.t.cross_env_connection:
        return None
    pairs = [(f"{a} → {b}", n_) for a, b, n_ in r.conn.execute(
        f"SELECT src_env, dst_env, SUM(flows) n FROM {_AGG} WHERE {CROSS_ENV} GROUP BY 1, 2 ORDER BY n DESC "
        f"LIMIT {TOP}")]
    return RuleOutcome("B009", Severity.LOW, "rpt_rule_b009_desc", "rpt_rule_b009_rec", {
        "n_flows": n, "threshold": r.t.cross_env_connection,
        "top_pairs": ", ".join(f"{pair} ({n_:,})" for pair, n_ in pairs)}, focus=pairs[0][0] if pairs else "")


def _l001(r: _Run) -> RuleOutcome | None:
    pc, pp = _ports(CLEARTEXT_PORTS)
    cond = f"{pc} AND {INSIDE}"
    n = r.sum(cond, pp)
    if not n:
        return None
    allowed = r.sum(f"{cond} AND decision = 'allowed'", pp)
    return RuleOutcome("L001", Severity.HIGH if allowed else Severity.MEDIUM, "rpt_rule_l001_desc",
                       "rpt_rule_l001_rec", {"n_flows": n, "n_allowed": allowed, "named_ports": r.ports_text(cond, pp)})


_SPOOFABLE = {(137, 17): "NetBIOS", (138, 17): "NetBIOS", (5355, 17): "LLMNR", (5353, 17): "mDNS"}


def _l002(r: _Run) -> RuleOutcome | None:
    pc, pp = _ports(DISCOVERY_PORTS)
    cond = f"{pc} AND {NOT_BLOCKED} AND {INSIDE}"
    n = r.sum(cond, pp)
    if n < r.t.discovery_protocol:
        return None
    # why it matters, of the protocols seen: NetBIOS, LLMNR and mDNS can be poisoned; SSDP and WS-Discovery announce
    # devices (it named NetBIOS, LLMNR and mDNS when only SSDP was seen: 6.19.2 reader test, .135)
    seen = {name for (port, proto), name in _SPOOFABLE.items()
            if r.sum(f"{cond} AND port = ? AND proto = ?", [*pp, port, proto])}
    spoof = [name for name in ("NetBIOS", "LLMNR", "mDNS") if name in seen]
    return RuleOutcome("L002", Severity.MEDIUM, "rpt_rule_l002_desc", "rpt_rule_l002_rec",
                       {"n_flows": n, "named_ports": r.ports_text(cond, pp), "threshold": r.t.discovery_protocol,
                        "protocols": tr(r.lang, "rpt_list_sep").join(spoof)},
                       why_key="rpt_rule_l002_why_seen" if spoof else "rpt_rule_l002_why_announce")


def _l003(r: _Run) -> RuleOutcome | None:
    pc, pp = _ports(DB_PORTS)
    rows = r.conn.execute(
        f"SELECT dst_key, port, proto, COUNT(DISTINCT src_app) AS n FROM {_AGG} WHERE {pc} AND decision = 'allowed' "
        f"AND src_app != '' AND {INSIDE} GROUP BY dst_key, port, proto HAVING n > ? ORDER BY n DESC",
        [*pp, r.t.db_unique_src_app]).fetchall()
    if not rows:
        return None
    return RuleOutcome("L003", Severity.HIGH, "rpt_rule_l003_desc", "rpt_rule_l003_rec", {
        "n_targets": len(rows), "threshold": r.t.db_unique_src_app,
        "top_targets": ", ".join(f"{r.names(d)} {port_text(p, q)} ({n})" for d, p, q, n in rows[:TOP])},
        focus=f"{r.names(rows[0][0])} {port_text(rows[0][1], rows[0][2])}")


def _l004(r: _Run) -> RuleOutcome | None:
    pc, pp = _ports(DB_PORTS)
    cond = f"{pc} AND decision = 'allowed' AND {CROSS_ENV}"
    n = r.sum(cond, pp)
    if not n:
        return None
    top, first = r.top(f"SELECT dst_key, SUM(flows) n FROM {_AGG} WHERE {cond} GROUP BY dst_key ORDER BY n DESC", pp)
    return RuleOutcome("L004", Severity.HIGH, "rpt_rule_l004_desc", "rpt_rule_l004_rec", {
        "n_flows": n, "top_destinations": top}, focus=first)


def _l005(r: _Run) -> RuleOutcome | None:
    pc, pp = _ports(IDENTITY_PORTS)

    def apps(extra: str) -> int:
        return int(r.conn.execute(f"SELECT COUNT(DISTINCT src_app) FROM {_AGG} WHERE {pc} AND src_app != '' "
                                  f"AND {INSIDE} AND {extra}", pp).fetchone()[0])
    n = apps(NOT_BLOCKED)
    if n <= r.t.identity_unique_src_app:
        return None
    allowed = apps("decision = 'allowed'")
    high = allowed > r.t.identity_unique_src_app
    return RuleOutcome("L005", Severity.HIGH if high else Severity.MEDIUM, "rpt_rule_l005_desc",
                       "rpt_rule_l005_rec_allowed" if high else "rpt_rule_l005_rec_pb",
                       {"n_apps": n, "threshold": r.t.identity_unique_src_app})


def _l006(r: _Run) -> RuleOutcome | None:
    if r.exposure is None:  # lightweight mode, or before the first hourly run: unknown, not "no host"
        return RuleOutcome("L006", None, "", "", {}, error=tr(r.lang, "rpt_rule_l006_no_exposure"))
    # a host the estate holds: an address on the internet that connected in is an entry point, not a host one takes
    # over (the blast radius's definition; .135: six such addresses reached 34 hosts each)
    hosts = [h for h in (r.exposure or {}).get("hosts") or ()
             if int(h.get("reach_now") or 0) >= r.t.blast_radius and not key_outside(str(h.get("key") or ""))]
    if not hosts:
        return None
    hosts.sort(key=lambda h: -int(h.get("reach_now") or 0))
    # how many are earlier records of a host now known by another key: one machine may be counted twice, and the
    # reader is told so, not left to count "39 hosts" as 39 machines (6.19.3 acceptance, .106)
    earlier = sum(1 for h in hosts if r.earlier(str(h["key"])))
    return RuleOutcome("L006", Severity.HIGH, "rpt_rule_l006_desc_earlier" if earlier else "rpt_rule_l006_desc",
                       "rpt_rule_l006_rec", {
        "n_hosts": len(hosts), "threshold": r.t.blast_radius, "n_earlier": earlier,
        "top_hosts": ", ".join(f"{r.names(h['key'])} ({h['reach_now']})" for h in hosts[:TOP])},
        focus=r.names(hosts[0]["key"]))


def _l007(r: _Run) -> RuleOutcome | None:
    pc, pp = _ports(DB_PORTS | IDENTITY_PORTS | WINDOWS_MGMT_PORTS)
    cond = f"src_managed = 0 AND {pc} AND {NOT_BLOCKED} AND {INSIDE}"
    n = r.sum(cond, pp)
    if n < r.t.unmanaged_critical:
        return None
    top, first = r.top(f"SELECT src_key, SUM(flows) n FROM {_AGG} WHERE {cond} GROUP BY src_key ORDER BY n DESC", pp)
    return RuleOutcome("L007", Severity.HIGH, "rpt_rule_l007_desc", "rpt_rule_l007_rec", {
        "n_flows": n, "named_ports": r.ports_text(cond, pp), "top_sources": top}, focus=first)


def _l008(r: _Run) -> RuleOutcome | None:
    pc, pp = _ports(r.admin | WINDOWS_MGMT_PORTS | DB_PORTS | IDENTITY_PORTS)
    cond = f"{pc} AND decision = 'potentially_blocked' AND {INSIDE}"
    n = r.sum(cond, pp)
    if n < r.t.pb_lateral:
        return None
    apps = r.conn.execute(
        f"SELECT dst_app, SUM(flows) n FROM {_AGG} WHERE {cond} GROUP BY dst_app ORDER BY n DESC LIMIT {TOP}",
        pp).fetchall()
    deny, unsure = r.pb_reasons(cond, pp)
    # most of it going to hosts with no app label is not a "who": the focus stays empty. An app label named alone read
    # as a host ("the most is infra": 6.19.2 reader test, .135)
    return RuleOutcome("L008", Severity.HIGH, "rpt_rule_l008_desc", "rpt_rule_l008_rec", {
        "n_flows": n, "threshold": r.t.pb_lateral,
        "top_apps": ", ".join(f"{a or '—'} ({n_:,})" for a, n_ in apps)},
        focus=tr(r.lang, "rpt_focus_dst_app", app=apps[0][0]) if apps and apps[0][0] else "",
        pb_deny=deny, pb_unsure=unsure)


def _l009(r: _Run) -> RuleOutcome | None:
    cond = "src_managed = 1 AND dst_managed = 0 AND decision = 'allowed' AND bytes_rows > 0"
    total = r.sum(cond, [], "bytes")
    if total < r.t.exfil_mb * MiB:
        return None
    dsts = [(r.names(d), b) for d, b in r.conn.execute(
        f"SELECT dst_key, SUM(bytes) b FROM {_AGG} WHERE {cond} GROUP BY dst_key ORDER BY b DESC LIMIT {TOP}")]
    return RuleOutcome("L009", Severity.HIGH, "rpt_rule_l009_desc", "rpt_rule_l009_rec", {
        "total_mb": f"{total / MiB:.1f}", "threshold": f"{r.t.exfil_mb:g}",
        "top_dst_fmt": ", ".join(f"{name} ({b / MiB:.1f} MB)" for name, b in dsts)}, focus=dsts[0][0] if dsts else "")


def _l010(r: _Run) -> RuleOutcome | None:
    pc, pp = _ports(r.admin | WINDOWS_MGMT_PORTS)
    cond = f"{pc} AND decision = 'allowed' AND {CROSS_ENV}"
    n = r.sum(cond, pp)
    if n < r.t.cross_env_lateral:
        return None
    pairs = [(f"{a} → {b}", n_) for a, b, n_ in r.conn.execute(
        f"SELECT src_env, dst_env, SUM(flows) n FROM {_AGG} WHERE {cond} GROUP BY 1, 2 ORDER BY n DESC "
        f"LIMIT {TOP}", pp)]
    return RuleOutcome("L010", Severity.CRITICAL, "rpt_rule_l010_desc", "rpt_rule_l010_rec", {
        "n_flows": n, "named_ports": r.ports_text(cond, pp),
        "top_pairs": ", ".join(f"{pair} ({n_:,})" for pair, n_ in pairs)}, focus=pairs[0][0] if pairs else "")


RULE_FUNCTIONS: dict[str, Callable[[_Run], RuleOutcome | None]] = {
    "B001": _b001,
    "B002": _simple("B002", HIGH_PORTS, "allowed", Severity.HIGH, "rpt_rule_b002_desc",
                    "rpt_rule_b002_rec"),
    "B003": _simple("B003", MEDIUM_PORTS, "potentially_blocked", Severity.MEDIUM,
                    "rpt_rule_b003_desc", "rpt_rule_b003_rec"),
    "B004": _b004, "B005": _b005, "B006": _b006, "B007": _b007, "B008": _b008, "B009": _b009,
    "L001": _l001, "L002": _l002, "L003": _l003, "L004": _l004, "L005": _l005, "L006": _l006, "L007": _l007,
    "L008": _l008, "L009": _l009, "L010": _l010,
}


def run_rules(ctx: AppContext, spec: FilterSpec | Sequence[FilterSpec], thresholds: ReportRuleThresholds, lang: Language, *,
              now: datetime, scoped: bool = False) -> list[RuleOutcome]:
    """Every rule that fired or could not be evaluated, most severe first. scoped: the report is filtered (one
    app, some labels), so rules that read whole-estate analyses (L006's exposure graph) keep only the hosts
    that appear in the filtered flows."""
    lc = load_lateral_context(ctx, now=now)
    # proto None: any protocol (port_clause matches the port alone), as the detectors and flow_totals read it
    admin = {(e.port, e.proto) for e in lc.admin_ports.entries if e.category is PortClass.REMOTE}

    out: list[RuleOutcome] = []
    with reads.reading(ctx) as conn:
        row = analysis.read_result(conn, "exposure")
        exposure = json.loads(row["result_json"]) if row is not None else None
        flowsource.group_for_findings(conn, spec, env_key=lc.settings.environment_label_key, table=_AGG)
        named_keys = {str(r[0]) for r in conn.execute(
            f"SELECT src_key FROM {_AGG} UNION SELECT dst_key FROM {_AGG}")
                      if str(r[0]).startswith("/orgs/") and "/workloads/" in str(r[0])}
        # L006 names hosts from the exposure graph, which reads further back than the period: a removed host it
        # names that the period does not is named from the graph's window (.106 6.19.1: "removed workload …80103b")
        named_keys |= workload_hrefs(exposure) if exposure is not None else set()
        bounds = tuple(spec) if isinstance(spec, Sequence) else (spec,)
        replaced: set[str] = set()
        removed = (traced_host_names(ctx, named_keys, min(w.start for w in bounds), max(w.end for w in bounds),
                                      lang, periods=tuple((w.start, w.end) for w in bounds),
                                      fallback=analysis_window(row), earlier=replaced) if bounds else {})

        def names(key: str) -> str:
            return host_name(lc.hosts, key, lang, lc.address_hosts, removed)

        if scoped and exposure is not None:
            present = {k for (k,) in conn.execute(f"SELECT src_key FROM {_AGG} UNION SELECT dst_key FROM {_AGG}")}
            exposure = {**exposure, "hosts": [h for h in exposure.get("hosts") or () if h.get("key") in present]}
        run = _Run(conn, thresholds, lang, admin, names, exposure,
                   lambda key: earlier_record(key, replaced, lc.address_hosts))
        for rule_id, rule in RULE_FUNCTIONS.items():
            run.hosts, run.hosts_top = [], False
            try:
                outcome = rule(run)
                if outcome is not None and run.hosts:
                    outcome = dataclasses.replace(outcome, hosts=tuple(dict.fromkeys(run.hosts)),
                                                  hosts_top=run.hosts_top)
            except Exception as exc:  # noqa: BLE001 - one rule's failure is reported, the others still run
                logger.error("findings rule {} failed: {}", rule_id, traceback.format_exc())
                outcome = RuleOutcome(rule_id, None, "", "", {}, error=f"{type(exc).__name__}: {exc}"[:300])
            if outcome is not None:
                out.append(outcome)
    return ranked(out)


# ── outcomes as report content ───────────────────────────────────────────────

def _params(o: RuleOutcome) -> dict[str, Any]:
    return {k: f"{v:,}" if isinstance(v, int) and not isinstance(v, bool) else v for k, v in o.params.items()}


def _found(o: RuleOutcome, lang: Language) -> str:
    """What a rule found, with the Potentially Blocked flows among them the PCE said a Deny Rule decided (the rules
    counting Potentially Blocked flows tell them apart: B001, B003, L008)."""
    deny = pb_deny_sentence(lang, o.pb_deny, o.pb_unsure, connections=False)
    return " ".join(x for x in (tr(lang, o.desc_key, **_params(o)), deny) if x)


def as_findings(outcomes: list[RuleOutcome], lang: Language) -> tuple[Finding, ...]:
    """Every rule that fired, in the order given (outcomes are ranked): what it found (the fact), why that matters
    (the rule's fixed sentence), what the rule recommends, and the thing to do it belongs to (ACTION_CODES)."""
    out = []
    for o in outcomes:
        if o.severity is None:
            continue
        info = BY_ID[o.rule_id]
        code = ACTION_CODES[(o.rule_id, o.rec_key)]
        name = tr(lang, info.name_key)
        out.append(Finding(
            severity=o.severity, title=name, what=_found(o, lang), why=tr(lang, o.why_key or info.why_key, **_params(o)),
            action=tr(lang, o.rec_key, **_params(o)), techniques=info.techniques, action_code=code,
            hosts=o.hosts[:FINDING_HOSTS_MAX], hosts_more=max(0, len(o.hosts) - FINDING_HOSTS_MAX),
            hosts_top=o.hosts_top,
            action_short=tr(lang, ACTION_SHORT_KEYS[code]),
            action_focus=tr(lang, "rpt_act_focus", finding=name, top=o.focus) if o.focus else ""))
    return tuple(out)


def unevaluated_section(outcomes: list[RuleOutcome], lang: Language, *, title: str, intro: str, table_title: str,
                        evaluated: bool = True, not_run_key: str | None = None) -> tuple[Section, ...]:
    """The closing "rules" section: only the rules that could not be evaluated (every rule that fired is a finding
    in the summary). Nothing when all of them were evaluated; evaluated=False: the rules did not run, and the
    section stays to say so — because no traffic matched, or for the reason `not_run_key` names (one of
    finish.NOT_RUN_REASONS: the weekly overview could not get the traffic from the PCE). The first page says the
    same sentence (render_html.to_do)."""
    rest = [o for o in outcomes if o.severity is None]
    if evaluated and not rest:
        return ()
    return (Section(id="findings", title=title, intro=intro,
                    blocks=(outcomes_table(rest, lang, title=table_title, not_run_key=not_run_key),)),)


def outcomes_table(outcomes: list[RuleOutcome], lang: Language, *, title: str,
                   not_run_key: str | None = None) -> TableBlock:
    """The rules given, one row each: a rule that fired with what it found and what to do, a rule that could not be
    evaluated with the reason. An empty table says the rules did not run: the only case it is built empty for.
    not_run_key: why they did not, when it is not that no traffic matched (finish.NOT_RUN_REASONS)."""
    if not_run_key is not None and not_run_key not in NOT_RUN_REASONS:
        raise ValueError(f"{not_run_key} is not a registered reason (finish.NOT_RUN_REASONS)")
    def row(o: RuleOutcome) -> tuple[str, ...]:
        info = BY_ID[o.rule_id]
        head = (o.rule_id, tr(lang, info.name_key), tr(lang, CATEGORY_KEYS[info.category]))
        mitre = techniques_text(info.techniques)
        if o.severity is None:
            return (*head, tr(lang, "rpt_rule_not_evaluated"), tr(lang, "rpt_rule_error", error=o.error), "", mitre)
        return (*head, severity_name(lang, o.severity.value), _found(o, lang),
                tr(lang, o.rec_key, **_params(o)), mitre)
    columns = (Column(key="rule", label=tr(lang, "rpt_col_rule")), Column(key="name", label=tr(lang, "rpt_col_name")),
               Column(key="category", label=tr(lang, "rpt_col_category")),
               Column(key="severity", label=tr(lang, "rpt_col_severity")),
               Column(key="found", label=tr(lang, "rpt_col_found")),
               Column(key="action", label=tr(lang, "rpt_col_action")),
               Column(key="mitre", label=tr(lang, "rpt_col_mitre")))
    rows = tuple(row(o) for o in outcomes)
    return TableBlock(title=title, columns=columns, rows=rows, total_rows=len(rows),
                      empty_text=tr(lang, not_run_key or "rpt_rules_not_evaluated"))
