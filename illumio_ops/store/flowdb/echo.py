"""Echoes in the store (domain/echo.py): the days of each destination port, and the judging of the records between
two addresses. The writers (store.flowdb.flows) apply what is judged: the flag, the primary row, the rollups."""
from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from illumio_ops.domain.echo import MIRROR_WINDOW, EchoRow, candidate, echoes, service_score
from illumio_ops.store.flowdb.db import db_time


@dataclass(frozen=True)
class Judged:
    id: int
    conn_key: str
    echo: bool


def note_ports(conn: sqlite3.Connection, ports: Iterable[tuple[str, int | None, int, str]]) -> None:
    """(dst_ip, port, proto, day) of records written: a record without a port names none."""
    conn.executemany("INSERT OR IGNORE INTO port_days (dst_ip, port, proto, day) VALUES (?, ?, ?, ?)",
                     [p for p in ports if p[1] is not None])


def note_day(conn: sqlite3.Connection, day: str) -> None:
    """Every destination port of one UTC day's records (a day stored before this was kept)."""
    start = datetime.fromisoformat(f"{day}T00:00:00+00:00")
    conn.execute("INSERT OR IGNORE INTO port_days (dst_ip, port, proto, day) SELECT DISTINCT dst_ip, port, proto, ? "
                 "FROM flows WHERE last_detected >= ? AND last_detected < ? AND port IS NOT NULL",
                 (day, db_time(start), db_time(start + timedelta(days=1))))


def delete_port_days_before(conn: sqlite3.Connection, day: str) -> int:
    return conn.execute("DELETE FROM port_days WHERE day < ?", (day,)).rowcount


def recurrence(conn: sqlite3.Connection) -> Callable[[str, int, int], int]:
    """A port's service_score on an address (domain/echo.py), from the days the store has noted. Each address's
    busiest port is read once per call (a gateway has thousands of ports)."""
    tops: dict[tuple[str, int], int] = {}

    def score(ip: str, port: int, proto: int) -> int:
        if (ip, proto) not in tops:
            tops[(ip, proto)] = int(conn.execute(
                "SELECT COALESCE(MAX(n), 0) FROM (SELECT COUNT(*) AS n FROM port_days WHERE dst_ip = ? AND proto = ? "
                "GROUP BY port)", (ip, proto)).fetchone()[0])
        days = int(conn.execute("SELECT COUNT(*) FROM port_days WHERE dst_ip = ? AND port = ? AND proto = ?",
                                (ip, port, proto)).fetchone()[0])
        return service_score(days, tops[(ip, proto)])
    return score


_ROWS = ("SELECT id, conn_key, src_ip, dst_ip, port, proto, state, policy_decision, first_detected, last_detected, "
         "echo FROM flows WHERE src_ip = ? AND dst_ip = ? AND proto = ? AND last_detected >= ? AND first_detected <= ?")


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
                        state=r["state"], decision=r["policy_decision"],
                        first=datetime.fromisoformat(r["first_detected"]),
                        last=datetime.fromisoformat(r["last_detected"])) for r in raw]
        if not any(candidate(r) for r in rows):
            if any(r["echo"] for r in raw):  # a record judged before, no longer a candidate (its state moved on)
                out += [Judged(r["id"], r["conn_key"], False) for r in raw if r["echo"]]
            continue
        found = echoes(rows, days, judge=lambda r: candidate(r) and lo <= db_time(r.last) <= hi)
        for r in raw:
            if not lo <= r["last_detected"] <= hi:
                continue
            flag = r["id"] in found
            if flag != bool(r["echo"]):
                out.append(Judged(r["id"], r["conn_key"], flag))
    return out


def backlog(conn: sqlite3.Connection, step: int, *, newest_first: bool) -> list[str]:
    order = "DESC" if newest_first else "ASC"
    return [d for (d,) in conn.execute(f"SELECT day FROM echo_backlog WHERE step = ? ORDER BY day {order}", (step,))]


def day_pairs(conn: sqlite3.Connection, day: str) -> set[tuple[str, str, int]]:
    """The address pairs with a candidate record last seen on `day`."""
    start = datetime.fromisoformat(f"{day}T00:00:00+00:00")
    rows = conn.execute("SELECT DISTINCT src_ip, dst_ip, proto FROM flows WHERE last_detected >= ? AND last_detected < ? "
                        "AND state = 'snapshot' AND policy_decision = 'unknown' AND port IS NOT NULL",
                        (db_time(start), db_time(start + timedelta(days=1))))
    return {(min(a, b), max(a, b), p) for a, b, p in rows}


def enqueue(conn: sqlite3.Connection, days: Iterable[str]) -> None:
    """Days loaded without upsert_flows: judged again from step 1."""
    conn.executemany("INSERT INTO echo_backlog (day, step) VALUES (?, 1) ON CONFLICT(day) DO UPDATE SET step = 1",
                     [(d,) for d in sorted(set(days))])


def ports_noted(conn: sqlite3.Connection, day: str) -> None:
    conn.execute("UPDATE echo_backlog SET step = 2 WHERE day = ?", (day,))


def judged_day(conn: sqlite3.Connection, day: str) -> None:
    conn.execute("DELETE FROM echo_backlog WHERE day = ?", (day,))
