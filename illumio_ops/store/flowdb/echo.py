"""Echoes in the store (domain/echo.py): the days of each destination port, and the judging of the records between
two addresses. The writers (store.flowdb.flows) apply what is judged: the flag, the primary row, the rollups."""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from illumio_ops.domain.echo import (
    MIRROR_WINDOW,
    EchoRow,
    candidate,
    echoes,
    service_score,
)
from illumio_ops.store.flowdb.db import db_time


@dataclass(frozen=True)
class Judged:
    id: int
    conn_key: str
    echo: bool


_DAYS_OF = "SELECT COUNT(*) FROM port_days p WHERE p.dst_ip = ? AND p.port = ? AND p.proto = ?"
_RAISE_TOP = ("INSERT INTO port_tops (dst_ip, proto, top) VALUES (?, ?, ?) "
              "ON CONFLICT(dst_ip, proto) DO UPDATE SET top = MAX(top, excluded.top)")


def note_ports(conn: sqlite3.Connection, ports: Iterable[tuple[str, int | None, int, str]]) -> None:
    """(dst_ip, port, proto, day) of records written: a record without a port names none."""
    rows = [p for p in ports if p[1] is not None]
    conn.executemany("INSERT OR IGNORE INTO port_days (dst_ip, port, proto, day) VALUES (?, ?, ?, ?)", rows)
    conn.executemany(_RAISE_TOP, [(ip, proto, conn.execute(_DAYS_OF, (ip, port, proto)).fetchone()[0])
                                  for ip, port, proto in sorted({(p[0], p[1], p[2]) for p in rows})])


DAY_SLICES = 4  # a day's ports are noted a quarter at a time (a busy day's at once took 3 s on lab .106)


def note_day(conn: sqlite3.Connection, day: str, part: int) -> None:
    """The destination ports of one UTC day's records (a day stored before this was kept), part `part` of
    DAY_SLICES + 1: the day's slices, then its addresses' busiest ports."""
    if part < DAY_SLICES:
        start = datetime.fromisoformat(f"{day}T00:00:00+00:00") + timedelta(days=part / DAY_SLICES)
        conn.execute("INSERT OR IGNORE INTO port_days (dst_ip, port, proto, day) SELECT DISTINCT dst_ip, port, proto, "
                     "? FROM flows WHERE last_detected >= ? AND last_detected < ? AND port IS NOT NULL",
                     (day, db_time(start), db_time(start + timedelta(days=1 / DAY_SLICES))))
        return
    conn.execute("INSERT INTO port_tops (dst_ip, proto, top) SELECT dst_ip, proto, MAX(n) FROM ("
                 "SELECT d.dst_ip, d.proto, (SELECT COUNT(*) FROM port_days p WHERE p.dst_ip = d.dst_ip "
                 "AND p.port = d.port AND p.proto = d.proto) AS n FROM port_days d WHERE d.day = ?) "
                 "WHERE true GROUP BY dst_ip, proto ON CONFLICT(dst_ip, proto) DO UPDATE SET top = MAX(top, excluded.top)",
                 (day,))


def delete_port_days_before(conn: sqlite3.Connection, day: str) -> int:
    """Drop the days retention no longer keeps, and count every address's busiest port again."""
    n = conn.execute("DELETE FROM port_days WHERE day < ?", (day,)).rowcount
    if n:
        conn.execute("DELETE FROM port_tops")
        conn.execute("INSERT INTO port_tops (dst_ip, proto, top) SELECT dst_ip, proto, MAX(n) FROM ("
                     "SELECT dst_ip, proto, COUNT(*) AS n FROM port_days GROUP BY dst_ip, port, proto) "
                     "GROUP BY dst_ip, proto")
    return n


def recurrence(conn: sqlite3.Connection) -> Callable[[str, int, int], int]:
    """A port's service_score on an address (domain/echo.py), from the days the store has noted and its busiest
    port's (port_tops)."""
    def score(ip: str, port: int, proto: int) -> int:
        top = conn.execute("SELECT top FROM port_tops WHERE dst_ip = ? AND proto = ?", (ip, proto)).fetchone()
        days = int(conn.execute(_DAYS_OF, (ip, port, proto)).fetchone()[0])
        return service_score(days, int(top[0]) if top else 0, port)
    return score


_ROWS = ("SELECT id, conn_key, src_ip, dst_ip, port, proto, ingest, policy_decision, first_detected, last_detected, echo "
         "FROM flows WHERE src_ip = ? AND dst_ip = ? AND proto = ? AND last_detected >= ? AND first_detected <= ?")


def judge(conn: sqlite3.Connection, spans: Mapping[tuple[str, str, int], tuple[str, str]]) -> list[Judged]:
    """Re-judge the records of each address pair (a, b, proto) last seen within its (lo, hi) span: the records whose
    flag changes. The records they are read against reach MIRROR_WINDOW further on either side."""
    days = recurrence(conn)
    out: list[Judged] = []
    for (a, b, proto), (lo, hi) in sorted(spans.items()):
        wide = (db_time(datetime.fromisoformat(lo) - MIRROR_WINDOW), db_time(datetime.fromisoformat(hi) + MIRROR_WINDOW))
        raw = conn.execute(_ROWS, (a, b, proto, *wide)).fetchall()
        if a != b:
            raw += conn.execute(_ROWS, (b, a, proto, *wide)).fetchall()
        rows = [EchoRow(key=r["id"], src_ip=r["src_ip"], dst_ip=r["dst_ip"], port=r["port"], proto=r["proto"],
                        ingest=bool(r["ingest"]), blocked=r["policy_decision"] == "blocked", first=datetime.fromisoformat(r["first_detected"]),
                        last=datetime.fromisoformat(r["last_detected"])) for r in raw]
        if not any(candidate(r) for r in rows):
            if any(r["echo"] for r in raw):  # a record judged before, no longer a candidate (its reporter now known)
                out += [Judged(r["id"], r["conn_key"], False) for r in raw if r["echo"]]
            continue
        def in_span(r: EchoRow, lo: str = lo, hi: str = hi) -> bool:
            return candidate(r) and lo <= db_time(r.last) <= hi
        found = echoes(rows, days, judge=in_span)
        for r in raw:
            if not lo <= r["last_detected"] <= hi:
                continue
            flag = r["id"] in found
            if flag != bool(r["echo"]):
                out.append(Judged(r["id"], r["conn_key"], flag))
    return out


def reporters_between(conn: sqlite3.Connection, src_ip: str, dst_ip: str, ports: Iterable[int], proto: int | None,
                      since: str, until: str) -> set[tuple[bool, bool]]:
    """The (echo, reported by flow ingest) kinds among the records from src_ip to dst_ip on these ports of this
    protocol (None: any) seen at some time in [since, until] (stored times)."""
    wanted = sorted(ports)
    return {(bool(r["echo"]), bool(r["ingest"])) for r in conn.execute(
        "SELECT DISTINCT echo, ingest FROM flows WHERE src_ip = ? AND dst_ip = ? "
        f"AND port IN ({','.join('?' * len(wanted))}) AND (? IS NULL OR proto = ?) AND last_detected >= ? "
        "AND first_detected <= ?", (src_ip, dst_ip, *wanted, proto, proto, since, until))}


def backlog(conn: sqlite3.Connection, step: int, *, newest_first: bool) -> list[str]:
    order = "DESC" if newest_first else "ASC"
    return [d for (d,) in conn.execute(f"SELECT day FROM echo_backlog WHERE step = ? ORDER BY day {order}", (step,))]


def day_pairs(conn: sqlite3.Connection, day: str) -> set[tuple[str, str, int]]:
    """The address pairs with an ingested record last seen on `day`: its echoes are judged, its copies of a VEN's
    connections paired (store/flowdb/flows.py)."""
    start = datetime.fromisoformat(f"{day}T00:00:00+00:00")
    rows = conn.execute("SELECT DISTINCT src_ip, dst_ip, proto FROM flows WHERE last_detected >= ? AND last_detected < ? "
                        "AND ingest = 1",
                        (db_time(start), db_time(start + timedelta(days=1))))
    return {(min(a, b), max(a, b), p) for a, b, p in rows}


def enqueue(conn: sqlite3.Connection, days: Iterable[str]) -> None:
    """Days loaded without upsert_flows: judged again from step 1."""
    conn.executemany("INSERT INTO echo_backlog (day, step) VALUES (?, 1) "
                     "ON CONFLICT(day) DO UPDATE SET step = 1, after = ''", [(d,) for d in sorted(set(days))])


def _after(conn: sqlite3.Connection, day: str) -> Any:
    row = conn.execute("SELECT after FROM echo_backlog WHERE day = ?", (day,)).fetchone()
    return json.loads(row[0]) if row and row[0] else None


def parts_noted(conn: sqlite3.Connection, day: str) -> int:
    """How many of the day's note_day parts are done."""
    return int(_after(conn, day) or 0)


def part_noted(conn: sqlite3.Connection, day: str, part: int) -> None:
    conn.execute("UPDATE echo_backlog SET after = ? WHERE day = ?", (json.dumps(part + 1), day))


def pairs_left(conn: sqlite3.Connection, day: str) -> list[tuple[str, str, int]]:
    """The day's address pairs not judged yet, in order."""
    after = _after(conn, day)
    last = tuple(after) if after else None
    return [p for p in sorted(day_pairs(conn, day)) if last is None or p > last]


def judged_pairs(conn: sqlite3.Connection, day: str, last: tuple[str, str, int]) -> None:
    conn.execute("UPDATE echo_backlog SET after = ? WHERE day = ?", (json.dumps(list(last)), day))


def ports_noted(conn: sqlite3.Connection, day: str) -> None:
    conn.execute("UPDATE echo_backlog SET step = 2, after = '' WHERE day = ?", (day,))


def judged_day(conn: sqlite3.Connection, day: str) -> None:
    conn.execute("DELETE FROM echo_backlog WHERE day = ?", (day,))


@dataclass(frozen=True)
class CountingChange:
    version: str
    changed_at: datetime
    settled_at: datetime | None  # None: days stored before are still being judged
    from_day: str | None = None  # before this UTC day the store kept no records to judge again: what it holds of
    # those days (rollups, the new-connection log) is the old count


def counting_change(conn: sqlite3.Connection) -> CountingChange | None:
    """The last change of the counting rules this store's traffic went through (None: it was counted by these rules
    from its first record)."""
    r = conn.execute("SELECT version, changed_at, settled_at, from_day FROM counting_change ORDER BY changed_at DESC "
                     "LIMIT 1").fetchone()
    if r is None:
        return None
    return CountingChange(r[0], datetime.fromisoformat(r[1]), datetime.fromisoformat(r[2]) if r[2] else None, r[3])


def settle(conn: sqlite3.Connection, at: datetime) -> None:
    """Every day stored before the change is judged: from `at` on, what is recorded is counted by the new rules."""
    if conn.execute("SELECT 1 FROM echo_backlog LIMIT 1").fetchone() is None:
        conn.execute("UPDATE counting_change SET settled_at = ? WHERE settled_at IS NULL", (db_time(at),))


def history_days(conn: sqlite3.Connection) -> int:
    """How many days of ports the store has noted: what its echoes are told by (domain/echo.py HISTORY_DAYS)."""
    return int(conn.execute("SELECT COUNT(DISTINCT day) FROM port_days").fetchone()[0])


def unjudged_days(conn: sqlite3.Connection, start: datetime, end: datetime) -> int:
    """How many UTC days of [start, end) still wait in the backlog."""
    first, last = db_time(start)[:10], db_time(end - timedelta(microseconds=1))[:10]
    return int(conn.execute("SELECT COUNT(*) FROM echo_backlog WHERE day >= ? AND day <= ?", (first, last)
                            ).fetchone()[0])


@dataclass(frozen=True)
class Accounting:
    """Where the records of a period went (last seen in it): every one is a connection (counted), the other end's
    VEN record of one, flow ingest's repeat of one already counted, or an echo."""
    records: int
    counted: int
    other_end: int
    copies: int
    echoes: int
    counted_ingested: int  # connections only flow ingest reported: their direction is told by their ports
    unsaid: int  # records stored without who reported them (before 6.18.0): told by their look
    unaccounted: int  # in none of the four (a primary flagged an echo, say): never expected, shown when there are

    @property
    def parts(self) -> int:
        return self.counted + self.other_end + self.copies + self.echoes


def accounting(conn: sqlite3.Connection, start: datetime, end: datetime) -> Accounting:
    # Each part counted on its own, so that they are seen to add up. A connection's record that is not its primary:
    # a VEN's is the other end's (a VEN record is primary before any ingested one, flows.connections), an ingested
    # one repeats a connection already counted.
    # The window is the reports' own (domain/filter.to_sql: seen during the period, even if it began before or lasted
    # past it), so that the counted part is the number of flows the reports show.
    r = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(is_primary = 1 AND echo = 0), 0), COALESCE(SUM(echo = 1 AND is_primary = 0), 0), "
        "COALESCE(SUM(is_primary = 0 AND echo = 0 AND ingest = 1), 0), "
        "COALESCE(SUM(is_primary = 0 AND echo = 0 AND ingest = 0), 0), "
        "COALESCE(SUM(is_primary = 1 AND echo = 0 AND ingest = 1), 0), COALESCE(SUM(client_type IS NULL), 0) "
        "FROM flows WHERE last_detected >= ? AND first_detected <= ?", (db_time(start), db_time(end))).fetchone()
    records, counted, echoes_n, copies, other_end, counted_ingested, unsaid = (int(v) for v in r)
    return Accounting(records=records, counted=counted, other_end=other_end, copies=copies, echoes=echoes_n,
                      counted_ingested=counted_ingested, unsaid=unsaid,
                      unaccounted=records - counted - other_end - copies - echoes_n)
