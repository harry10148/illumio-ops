"""Mirrored records ("echoes"): a connection's reply half, reported as a connection of its own with its ends swapped.

Network flow data an exporter sends the PCE (NetFlow, IPFIX or sFlow through Flowlink, or the flow ingest API) has a
record for each direction of a connection, and the PCE keeps a record's destination port only. The reply half of
Fortigate → 139.138.105.82:443 (139.138.105.82:443 → Fortigate:14438) so becomes 139.138.105.82 → Fortigate:14438,
:14447, :14448 …, one per client port the gateway used; mail → its DNS server :53/UDP comes with the server → mail
on random UDP ports, 5938 among them. Read as it stands, such a record says a public address opened the host's
TeamViewer, WinRM or Global Catalog port: on lab 227 000 of the 260 000 records "from outside to a managed host"
were these. The PCE marks ingested flows' decision unknown (its documentation) and gave them state snapshot (lab).

Who reported a record is the PCE's client_type (domain/flows.py: "flowlink" for flow ingest, "server" or "endpoint"
for a VEN). Before 6.18.0 the store kept none, and told ingested records by their look: a snapshot without a decision
(lab .106, 2026-12-08, 37 days: 463 000 such records had no VEN at either end; 99.6% carried no process name). That
look also took in VEN records: an idle VEN reports snapshots without a decision too, and its records of pce.lab.local
to itself, a proxy's and an SSH server's were judged echoes. Now only an ingested record can be an echo, never one of
an address to itself; a record stored without client_type is told by the look, process name included (2026-12-09: of
582 such records in a lab sample, 577 were flowlink's and 5 an idle VEN's).

A VEN at either end settles it. An ingested record of a connection the VEN reported is its copy (domain/flows.py:
connections), not an echo. An ingested record the opposite way of a VEN's record between the same two addresses, at
the same time and on another port, is the other half of the connection the VEN reported: an echo (not when the VEN
reported it blocked: a blocked connection has no other half). With no VEN's record either way, an echo is told from
the record it mirrors by which end's port is a service, read as service_score: a service port is there on (nearly)
every day its host is reached at all, the way that host's busiest port is; a client port turns up on some of them. An
ingested record is an echo when a record of the opposite direction between the same two addresses, overlapping it in
time, has a port that scores higher than its own. When neither scores higher, it is kept: unclear counts as reported
(spec §6.5.7).

Scored against the host's busiest port, not by days alone: a NAT gateway reused its client ports on 8 to 13 of 37
days, more days than a web server it reached on two was ever seen on, so days alone judged 12 800 of its real
connections to port 443 echoes (lab .106, 2026-12-08). Against its own busiest port (443, every day) a client port
scores a quarter; the server's one port scores in full. Checked on the .106 store: the five addresses' 98 000
echoes still found, the BitTorrent host's listening port kept, real connections judged echoes on ports under 1024
down from 9 000 to 89. Only TCP and UDP: ICMP has no port (the PCE says 0 or 1).

An echo is kept in the store and in the archive, flagged; it is no connection of its own, so it counts nowhere a
connection counts (a two-sided connection's second record does not either).
"""
from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Hashable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

PORT_PROTOCOLS = frozenset({6, 17})  # TCP, UDP
# How far apart in time an echo and the record it mirrors may be: the two halves of a connection are exported for the
# same span, so their times overlap; the margin is for the exporter's and the collector's batching. Kept this tight on
# purpose: the looser it is, the easier a real connection could be passed off as an echo by one the other way at
# another time (a day's window found 2% more echoes on lab .106, none of the five addresses' that the tight one missed).
MIRROR_WINDOW = timedelta(minutes=10)


@dataclass(frozen=True)
class EchoRow:
    key: Hashable
    src_ip: str
    dst_ip: str
    port: int | None
    proto: int
    ingest: bool  # flow ingest reported it (domain/flows.py: ingested)
    blocked: bool  # a VEN reported it blocked: no reply ever came back
    first: datetime
    last: datetime


def candidate(r: EchoRow) -> bool:
    """Only an ingested record between two addresses can be an echo: a VEN knows the direction of what it reports."""
    return r.ingest and r.port is not None and r.proto in PORT_PROTOCOLS and r.src_ip != r.dst_ip


# Where the operating systems' ephemeral (client) ports start: Linux 32768, Windows and macOS 49152. A tie-break only,
# between two ingested records with no VEN's record of their connection: a long-lived client socket is its host's
# busiest port as surely as the server's port is the server's (lab .106: a tunnel client's UDP port 33970, used every
# day, outscored on days alone the tunnel servers' 7844, and 140 of its connections were judged echoes of their own
# replies; its VEN's records now decide that one). Not ports under 1024 before the rest: scanners send from such
# ports (lab: 139.162.124.188 from 594 and 899 to the gateway's 4500 and 10443), and so does an NFS client.
EPHEMERAL_FLOOR = 32768
# The days of ports a store needs before its echoes are told: until then a host's service ports and its client ports
# look alike. Lab traffic, one day judged with the days before it: 1 day, 23 697 records counted, 1 131 echoes; 3 days,
# 14 082 and 10 751; 7 and 14 days, 13 926 and 10 910.
HISTORY_DAYS = 3


def service_score(days: int, top: int, port: int) -> int:
    """How much a port is its host's service: its days against the days of the host's busiest port (per mille), then
    whether it lies below the ephemeral ports, then its days. days: on how many days the host was a destination on the
    port; top: the most days any of its ports was."""
    share = 1000 * days // top if top else 0
    return (share * 2 + (port < EPHEMERAL_FLOOR)) * 1_000_000 + days


@dataclass(frozen=True)
class _Sightings:
    """One port's records in one direction, by first seen; reach[i]: the latest last seen among the first i + 1."""
    firsts: tuple[datetime, ...]
    reach: tuple[datetime, ...]

    def overlap(self, lo: datetime, hi: datetime) -> bool:
        """A record of these seen at some time within [lo, hi]."""
        i = bisect_right(self.firsts, hi)
        return i > 0 and self.reach[i - 1] >= lo


def _sightings(spans: list[tuple[datetime, datetime]]) -> _Sightings:
    spans.sort()
    reach, latest = [], spans[0][1]
    for _, last in spans:
        latest = max(latest, last)
        reach.append(latest)
    return _Sightings(tuple(f for f, _ in spans), tuple(reach))


def echoes(rows: Sequence[EchoRow], recurrence: Callable[[str, int, int], int],
           *, judge: Callable[[EchoRow], bool] = candidate) -> set[Hashable]:
    """The keys of the echoes among `rows` (records between the same two addresses, both directions, one protocol
    or several). recurrence(ip, port, proto): that port's service_score on `ip`. Each mirror is a record of its own
    (overlapping the candidate within MIRROR_WINDOW), never a port's span from its first record to its last."""
    by_port: dict[tuple[str, str, int], dict[int, list[tuple[datetime, datetime]]]] = {}
    for r in rows:
        if r.port is not None:
            by_port.setdefault((r.src_ip, r.dst_ip, r.proto), {}).setdefault(r.port, []).append((r.first, r.last))
    days = {(src, dst, proto, port): recurrence(dst, port, proto)
            for (src, dst, proto), ports in by_port.items() for port in ports}
    # Per direction its ports, most a service first: a candidate reads down the list only while a port scores more
    # than its own (a busy pair has thousands of client ports on one side).
    ranked = {(src, dst, proto): sorted(((days[(src, dst, proto, port)], port, _sightings(spans))
                                         for port, spans in ports.items()), key=lambda x: (-x[0], x[1]))
              for (src, dst, proto), ports in by_port.items()}
    # The records a VEN reported, per direction and port: a candidate is a copy of one of the same port, or the other
    # half of one the opposite way on another port, if that connection happened (one blocked had no other half).
    reported: dict[tuple[str, str, int], dict[int, list[tuple[datetime, datetime]]]] = {}
    happened: dict[tuple[str, str, int], dict[int, list[tuple[datetime, datetime]]]] = {}
    for r in rows:
        if not r.ingest and r.port is not None:
            reported.setdefault((r.src_ip, r.dst_ip, r.proto), {}).setdefault(r.port, []).append((r.first, r.last))
            if not r.blocked:
                happened.setdefault((r.src_ip, r.dst_ip, r.proto), {}).setdefault(r.port, []).append((r.first, r.last))
    seen_by_ven = {k: {port: _sightings(spans) for port, spans in ports.items()} for k, ports in reported.items()}
    answered = {k: {port: _sightings(spans) for port, spans in ports.items()} for k, ports in happened.items()}
    out: set[Hashable] = set()
    for r in rows:
        if not judge(r):
            continue
        assert r.port is not None  # candidate() holds it
        lo, hi = r.first - MIRROR_WINDOW, r.last + MIRROR_WINDOW
        same = seen_by_ven.get((r.src_ip, r.dst_ip, r.proto), {}).get(r.port)
        if same is not None and same.overlap(lo, hi):
            continue  # a copy of a connection a VEN reported
        if any(port != r.port and seen.overlap(lo, hi)
               for port, seen in answered.get((r.dst_ip, r.src_ip, r.proto), {}).items()):
            out.add(r.key)
            continue
        own = days[(r.src_ip, r.dst_ip, r.proto, r.port)]
        for d, port, seen in ranked.get((r.dst_ip, r.src_ip, r.proto), ()):
            if d <= own:
                break
            if port != r.port and seen.overlap(lo, hi):
                out.add(r.key)
                break
    return out


def pairs(tuples: Iterable[tuple[str, str, int]]) -> set[tuple[str, str, int]]:
    """Each (src, dst, proto) as its unordered address pair: an echo and its mirror are read together."""
    return {(min(a, b), max(a, b), proto) for a, b, proto in tuples}
