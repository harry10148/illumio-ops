"""Mirrored snapshot records ("echoes"): the same connection reported a second time with its ends swapped.

The PCE returns, for a connection a VEN sampled while it was open (state `snapshot`, no policy decision), a second
record whose source is the far end, whose destination is the host, and whose port is the host's own client port
(lab 2026-12-08, the PCE's own answer: Fortigate → 139.138.105.82:443 came with 139.138.105.82 → Fortigate:14438,
:14447, :14448 …, one every two minutes; mail → its DNS server :53/UDP with the server → mail on random UDP ports,
5938 among them). Read as it stands, such a record says a public address opened the host's TeamViewer, WinRM or
Global Catalog port: on lab 227 000 of the 260 000 records "from outside to a managed host" were these.

An echo is told from the record it mirrors by which end's port is a service, read as service_score: a service port
is there on (nearly) every day its host is reached at all, the way that host's busiest port is; a client port turns
up on some of them. A snapshot record without a decision is an echo when a record of the opposite direction between
the same two addresses, overlapping it in time, has a port that scores higher than its own. When neither scores higher,
it is kept: unclear counts as reported (spec §6.5.7).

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

SNAPSHOT = "snapshot"
UNDECIDED = "unknown"
PORT_PROTOCOLS = frozenset({6, 17})  # TCP, UDP
# How far apart in time an echo and the record it mirrors may be: an echo is sampled while the connection it mirrors
# is open, so their times overlap; the margin is for clocks and the PCE's rounding. Kept this tight on purpose: the
# looser it is, the easier a real connection could be passed off as an echo by one the other way at another time
# (a day's window found 2% more echoes on lab .106, none of the five addresses' that the tight one missed).
MIRROR_WINDOW = timedelta(minutes=10)


@dataclass(frozen=True)
class EchoRow:
    key: Hashable
    src_ip: str
    dst_ip: str
    port: int | None
    proto: int
    state: str | None
    decision: str
    first: datetime
    last: datetime


def candidate(r: EchoRow) -> bool:
    """Only a sampled record without a decision can be an echo: a record with a decision, or one of a connection
    seen opening or closing, was judged with its direction known."""
    return r.state == SNAPSHOT and r.decision == UNDECIDED and r.port is not None and r.proto in PORT_PROTOCOLS


def service_score(days: int, top: int) -> int:
    """How much a port is its host's service: its days against the days of the host's busiest port (per mille), then
    its days (between two ports that score alike, the one seen on more days). days: on how many days the host was a
    destination on the port; top: the most days any of its ports was."""
    return (1000 * days // top if top else 0) * 1000 + days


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
    out: set[Hashable] = set()
    for r in rows:
        if not judge(r):
            continue
        assert r.port is not None  # candidate() holds it
        own = days[(r.src_ip, r.dst_ip, r.proto, r.port)]
        for d, port, seen in ranked.get((r.dst_ip, r.src_ip, r.proto), ()):
            if d <= own:
                break
            if port != r.port and seen.overlap(r.first - MIRROR_WINDOW, r.last + MIRROR_WINDOW):
                out.add(r.key)
                break
    return out


def pairs(tuples: Iterable[tuple[str, str, int]]) -> set[tuple[str, str, int]]:
    """Each (src, dst, proto) as its unordered address pair: an echo and its mirror are read together."""
    return {(min(a, b), max(a, b), proto) for a, b, proto in tuples}
