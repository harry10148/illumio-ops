"""Lateral-movement analysis results (owner of detections, analysis_runs, analysis_results,
lateral_snapshot_daily and focus_items). The services serialise; this module only stores."""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from illumio_ops.domain.values import SEVERITY_ORDER, Severity
from illumio_ops.store.flowdb.db import db_time, transaction


@dataclass(frozen=True)
class DetectionWrite:
    detector: str
    fingerprint: str
    subject_key: str
    severity: str
    first_seen: datetime
    last_seen: datetime
    critical_asset: bool
    summary_json: str
    segment_json: str
    confidence_json: str
    ends_json: str = "[]"
    # Not seen by the rules, the pages or the SIEM until let_through (services/analysis/settle.py)
    waits: bool = False


@dataclass(frozen=True)
class FocusWrite:
    fingerprint: str
    kind: str
    score: float
    item_json: str


def _higher(a: str, b: str) -> str:
    return a if SEVERITY_ORDER.index(Severity(a)) >= SEVERITY_ORDER.index(Severity(b)) else b


# Past this many ends a detection's are unknown (never left out by an alert rule): the merge stays bounded.
MAX_ENDS = 5000


def _bounded(ends: str) -> str | None:
    return None if len(json.loads(ends)) > MAX_ENDS else ends


def _ends(old: str | None, new: str) -> str | None:
    """Every end either pass saw, the earlier ones first; unknown stays unknown (a row stored before ends were, or
    one that passed MAX_ENDS)."""
    if old is None:
        return None
    merged = [tuple(e) for e in json.loads(old)]
    seen = set(merged)
    for e in (tuple(x) for x in json.loads(new)):
        if e not in seen:
            seen.add(e)
            merged.append(e)
    return None if len(merged) > MAX_ENDS else json.dumps([list(e) for e in merged])


def _distance(row: sqlite3.Row, d: DetectionWrite) -> timedelta:
    """How far apart a stored detection and a new one are in time (zero when they overlap)."""
    zero = timedelta(0)
    return max(zero, d.first_seen - datetime.fromisoformat(row["last_seen"]),
               datetime.fromisoformat(row["first_seen"]) - d.last_seen)


def upsert_detections(conn: sqlite3.Connection, rows: Sequence[DetectionWrite], *, dedup: Mapping[str, timedelta],
                      late: bool, at: datetime) -> tuple[int, int]:
    """(new rows, updated rows). A detection within its detector's dedup window of a row of the same
    fingerprint — before or after it, the nearest such row — extends that row; the severity never goes
    down, and the evidence stays the newer of the two (a late pass reaching back must not replace it). A withdrawn
    row is over: the same fingerprint found again is a detection of its own."""
    new = updated = 0
    stamp = db_time(at)
    with transaction(conn):
        for d in rows:
            gap = dedup[d.detector]
            near = conn.execute(
                "SELECT id, first_seen, last_seen, severity, ends_json, available_at FROM detections WHERE detector = ? AND fingerprint = ? "
                "AND last_seen >= ? AND first_seen <= ? AND withdrawn_at IS NULL",
                (d.detector, d.fingerprint, db_time(d.first_seen - gap), db_time(d.last_seen + gap))).fetchall()
            old = min(near, key=lambda r: (_distance(r, d), -int(r["id"])), default=None)
            if old is not None:
                newer = d.last_seen >= datetime.fromisoformat(old["last_seen"])
                severity = _higher(old["severity"], d.severity)
                if severity != old["severity"] and old["available_at"] is not None:  # one still waiting is sent as it is then
                    conn.execute("INSERT INTO detection_rises (detection_id, severity_from, severity_to, at) "
                                 "VALUES (?, ?, ?, ?)", (old["id"], old["severity"], severity, stamp))
                conn.execute(
                    "UPDATE detections SET first_seen = MIN(first_seen, ?), last_seen = MAX(last_seen, ?), "
                    "occurrences = occurrences + 1, severity = ?, critical_asset = MAX(critical_asset, ?), "
                    "summary_json = CASE WHEN ? THEN ? ELSE summary_json END, "
                    "segment_json = CASE WHEN ? THEN ? ELSE segment_json END, "
                    "confidence_json = CASE WHEN ? THEN ? ELSE confidence_json END, ends_json = ?, updated_at = ? "
                    "WHERE id = ?",
                    (db_time(d.first_seen), db_time(d.last_seen), severity,
                     int(d.critical_asset), newer, d.summary_json, newer, d.segment_json, newer, d.confidence_json,
                     _ends(old["ends_json"], d.ends_json), stamp, old["id"]))
                updated += 1
            else:
                conn.execute(
                    "INSERT INTO detections (detector, fingerprint, subject_key, severity, first_seen, last_seen, "
                    "occurrences, late, critical_asset, summary_json, segment_json, confidence_json, ends_json, "
                    "created_at, updated_at, available_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (d.detector, d.fingerprint, d.subject_key, d.severity, db_time(d.first_seen),
                     db_time(d.last_seen), int(late), int(d.critical_asset), d.summary_json, d.segment_json,
                     d.confidence_json, _bounded(d.ends_json), stamp, stamp, None if d.waits else stamp))
                new += 1
    return new, updated


# What the rules, the pages, the reports and the SIEM read: let through, and not withdrawn since.
LIVE = "available_at IS NOT NULL AND withdrawn_at IS NULL"


def next_stamp(conn: sqlite3.Connection, at: datetime) -> datetime:
    """The time to mark this run's changes with: `at`, or just after the newest mark when another job's run, begun
    later, was written first — the rules read what is past their last mark, and would never see an earlier one."""
    newest = conn.execute("SELECT MAX(updated_at) FROM detections").fetchone()[0]
    if newest is None or db_time(at) > newest:  # compared as stored: to the millisecond
        return at
    return datetime.fromisoformat(newest) + timedelta(milliseconds=1)


def unsettled(conn: sqlite3.Connection, *, limit: int) -> list[sqlite3.Row]:
    """The detections not judged for good yet (ix_detections_unsettled): every one still waiting — the SIEM waits for
    the oldest of them — then the newest `limit` of those let through before they were judged."""
    waiting = conn.execute("SELECT * FROM detections WHERE settled = 0 AND available_at IS NULL ORDER BY id").fetchall()
    return waiting + conn.execute("SELECT * FROM detections WHERE settled = 0 AND available_at IS NOT NULL "
                                  "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()


def let_through(conn: sqlite3.Connection, detection_id: int, *, at: datetime, for_good: bool) -> None:
    """The first time also marks the row changed, so that an evaluation already past it sees it."""
    stamp = db_time(at)
    conn.execute("UPDATE detections SET updated_at = CASE WHEN available_at IS NULL THEN ? ELSE updated_at END, "
                 "available_at = COALESCE(available_at, ?), settled = MAX(settled, ?) WHERE id = ?",
                 (stamp, stamp, int(for_good), detection_id))


def withdraw(conn: sqlite3.Connection, detection_id: int, *, at: datetime) -> None:
    conn.execute("UPDATE detections SET withdrawn_at = ?, settled = 1 WHERE id = ?", (db_time(at), detection_id))


def withdrawn_untold(conn: sqlite3.Connection) -> list[tuple[int, str]]:
    """(id, fingerprint) of the withdrawn detections whose alerts have not been marked yet."""
    return [(int(r[0]), str(r[1])) for r in conn.execute(
        "SELECT id, fingerprint FROM detections WHERE withdrawn_at IS NOT NULL AND alerts_told = 0 ORDER BY id")]


def alerts_told(conn: sqlite3.Connection, ids: Collection[int]) -> None:
    with transaction(conn):
        conn.executemany("UPDATE detections SET alerts_told = 1 WHERE id = ?", [(i,) for i in ids])


def detections_since(conn: sqlite3.Connection, since: datetime, *, detectors: Collection[str] = (),
                     limit: int) -> list[sqlite3.Row]:
    sql = f"SELECT * FROM detections WHERE last_seen >= ? AND {LIVE}"
    params: list[Any] = [db_time(since)]
    if detectors:
        sql += f" AND detector IN ({','.join('?' * len(detectors))})"
        params.extend(detectors)
    return conn.execute(sql + " ORDER BY last_seen DESC, id DESC LIMIT ?", [*params, limit]).fetchall()


def detection_by_id(conn: sqlite3.Connection, detection_id: int) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute("SELECT * FROM detections WHERE id = ?", (detection_id,)).fetchone()
    return row


def detections_of_subject(conn: sqlite3.Connection, subject: str, *, start: datetime, end: datetime,
                          limit: int) -> list[sqlite3.Row]:
    """A subject's detections first seen between start and end, newest first (ix_detections_subject): a cap keeps the
    latest."""
    return conn.execute(f"SELECT * FROM detections WHERE subject_key = ? AND first_seen >= ? AND first_seen <= ? AND {LIVE} "
                        "ORDER BY first_seen DESC, id DESC LIMIT ?",
                        (subject, db_time(start), db_time(end), limit)).fetchall()


def detection_counts_of_subject(conn: sqlite3.Connection, subject: str, *, start: datetime, end: datetime,
                                but: int = 0) -> list[sqlite3.Row]:
    """What a subject was detected for between start and end, once per detector and severity: how often (n), and when
    first and last (ix_detections_subject). but: a detection left out."""
    return conn.execute("SELECT detector, severity, COUNT(*) AS n, MIN(first_seen) AS first, MAX(first_seen) AS last "
                        f"FROM detections WHERE subject_key = ? AND first_seen >= ? AND first_seen <= ? AND id <> ? "
                        f"AND {LIVE} GROUP BY detector, severity", (subject, db_time(start), db_time(end), but)).fetchall()


def detections_about(conn: sqlite3.Connection, subjects: Collection[str], *, since: datetime,
                     detectors: Collection[str]) -> list[sqlite3.Row]:
    """Every detection of these detectors about these subjects seen since `since` (ix_detections_subject); no cap,
    the subjects bound it."""
    ordered = sorted(set(subjects))
    kinds = sorted(set(detectors))
    out: list[sqlite3.Row] = []
    for i in range(0, len(ordered), 500):
        chunk = ordered[i:i + 500]
        out += conn.execute(
            f"SELECT * FROM detections WHERE subject_key IN ({','.join('?' * len(chunk))}) AND last_seen >= ? "
            f"AND detector IN ({','.join('?' * len(kinds))}) AND {LIVE}", [*chunk, db_time(since), *kinds]).fetchall()
    return out


def detections_changed_since(conn: sqlite3.Connection, since: tuple[str, int], *, limit: int) -> list[sqlite3.Row]:
    """Detections changed after (updated_at, id), in that order (alert evaluation). One detection run stamps all
    its rows alike, so the id breaks the tie: a page cut inside one stamp continues where it stopped."""
    return conn.execute(f"SELECT * FROM detections WHERE (updated_at > ? OR (updated_at = ? AND id > ?)) AND {LIVE} "
                        "ORDER BY updated_at, id LIMIT ?", (since[0], since[0], since[1], limit)).fetchall()


def max_detection_update(conn: sqlite3.Connection) -> tuple[str, int]:
    row = conn.execute("SELECT updated_at, id FROM detections ORDER BY updated_at DESC, id DESC LIMIT 1").fetchone()
    return (str(row["updated_at"]), int(row["id"])) if row is not None else ("", 0)


# A detection stays as it was made. One the rules before the counting last changed made (6.18.0: a gateway's copies
# and echoes of a connection counted as connections of their own, the port at a public address read as a service)
# and no run since has found again is not what the rules find now: on lab .106, of the 44 high or critical
# detections first seen 2026-12-02..12-08 a replay by the 6.18.0 rules made 1. The reads that rank, count or list
# detections for a report or a page leave such a detection out (a run stamps updated_at only when it finds one, and
# never before created_at); detections_set_aside counts what they left out, for the report to say so. The same holds
# for one detector whose own rules changed (detector_change, 6.19.6: the pivot chain needs a new leg).
_COUNTED_NOW = "updated_at >= COALESCE((SELECT MAX(changed_at) FROM counting_change), '')"
_DETECTOR_NOW = ("updated_at >= COALESCE((SELECT MAX(c.changed_at) FROM detector_change c "
                 "WHERE c.detector = detections.detector), '')")
_RULES_NOW = f"{_COUNTED_NOW} AND {_DETECTOR_NOW}"
CURRENT = f"{_RULES_NOW} AND {LIVE}"


def detections_set_aside(conn: sqlite3.Connection, start: datetime, end: datetime) -> int:
    """How many detections first seen in [start, end) the reads leave out: made by the rules before the counting
    changed, or before their detector's rules changed, and not found again since."""
    return int(conn.execute(f"SELECT COUNT(*) FROM detections WHERE first_seen >= ? AND first_seen < ? "
                            f"AND {LIVE} AND NOT ({_RULES_NOW})", (db_time(start), db_time(end))).fetchone()[0])


@dataclass(frozen=True)
class DetectorSetAside:
    detector: str
    version: str
    changed_at: datetime
    n: int


def detections_set_aside_by_detector(conn: sqlite3.Connection, start: datetime,
                                     end: datetime) -> list[DetectorSetAside]:
    """Of those, the ones only their detector's own change leaves out (the counting change's are said apart), by
    detector, with the detector's last change."""
    found = conn.execute(f"SELECT detector, COUNT(*) FROM detections WHERE first_seen >= ? AND first_seen < ? "
                         f"AND {LIVE} AND {_COUNTED_NOW} AND NOT {_DETECTOR_NOW} GROUP BY detector ORDER BY detector",
                         (db_time(start), db_time(end))).fetchall()
    out = []
    for detector, n in found:
        version, changed_at = conn.execute("SELECT version, changed_at FROM detector_change WHERE detector = ? "
                                           "ORDER BY changed_at DESC LIMIT 1", (detector,)).fetchone()
        out.append(DetectorSetAside(str(detector), str(version), datetime.fromisoformat(changed_at), int(n)))
    return out


def detections_ranked(conn: sqlite3.Connection, since: datetime, *, limit: int) -> tuple[list[sqlite3.Row], int]:
    """(the `limit` most important detections seen since `since` — severity, then a critical asset, then
    the newest — and how many there are in all)."""
    rank = " ".join(f"WHEN '{s.value}' THEN {i}" for i, s in enumerate(SEVERITY_ORDER))
    rows = conn.execute(f"SELECT * FROM detections WHERE last_seen >= ? AND {CURRENT} ORDER BY CASE severity {rank} "
                        "ELSE -1 END DESC, critical_asset DESC, last_seen DESC, id DESC LIMIT ?",
                        (db_time(since), limit)).fetchall()
    total = conn.execute(f"SELECT COUNT(*) FROM detections WHERE last_seen >= ? AND {CURRENT}",
                         (db_time(since),)).fetchone()[0]
    return rows, int(total)


def first_seen_of(conn: sqlite3.Connection, fingerprints: Sequence[str]) -> dict[str, datetime]:
    """When each of these detections was first seen, over every time it is kept for (those the reads leave out aside)."""
    rows = conn.execute("SELECT fingerprint, MIN(first_seen) FROM detections WHERE fingerprint IN "
                        f"(SELECT value FROM json_each(?)) AND {CURRENT} GROUP BY fingerprint",
                        (json.dumps(list(fingerprints)),))
    return {str(r[0]): datetime.fromisoformat(r[1]) for r in rows}


def detections_first_seen_between(conn: sqlite3.Connection, start: datetime, end: datetime, *,
                                  limit: int) -> tuple[list[sqlite3.Row], int]:
    """(detections that first appeared in [start, end) — most important first, as detections_ranked — and how
    many there are in all)."""
    rank = " ".join(f"WHEN '{s.value}' THEN {i}" for i, s in enumerate(SEVERITY_ORDER))
    window = (db_time(start), db_time(end))
    rows = conn.execute(f"SELECT * FROM detections WHERE first_seen >= ? AND first_seen < ? AND {CURRENT} ORDER BY "
                        f"CASE severity {rank} ELSE -1 END DESC, critical_asset DESC, first_seen DESC, id DESC LIMIT ?",
                        (*window, limit)).fetchall()
    total = conn.execute(f"SELECT COUNT(*) FROM detections WHERE first_seen >= ? AND first_seen < ? AND {CURRENT}",
                         window).fetchone()[0]
    return rows, int(total)


def severe_detections_active(conn: sqlite3.Connection, start: datetime, end: datetime) -> list[sqlite3.Row]:
    """The high and critical detections seen in [start, end), whenever they first appeared: the most severe first,
    then the one that has gone on the longest."""
    rank = " ".join(f"WHEN '{s.value}' THEN {i}" for i, s in enumerate(SEVERITY_ORDER))
    return conn.execute(f"SELECT * FROM detections WHERE first_seen < ? AND last_seen >= ? AND severity IN "
                        f"('high', 'critical') AND {CURRENT} ORDER BY CASE severity {rank} ELSE -1 END DESC, first_seen, id",
                        (db_time(end), db_time(start))).fetchall()


def detection_counts(conn: sqlite3.Connection, start: datetime, end: datetime) -> dict[str, tuple[int, int]]:
    """detector -> (detections first seen in [start, end), how many of them high or critical)."""
    return {r[0]: (r[1], r[2]) for r in conn.execute(
        "SELECT detector, COUNT(*), SUM(severity IN ('high', 'critical')) FROM detections "
        f"WHERE first_seen >= ? AND first_seen < ? AND {CURRENT} GROUP BY detector", (db_time(start), db_time(end)))}


def lateral_snapshots(conn: sqlite3.Connection, first_day: str, last_day: str) -> list[tuple[str, dict[str, Any]]]:
    """(day, metrics) for the stored days in [first_day, last_day], oldest first."""
    return [(r[0], json.loads(r[1])) for r in conn.execute(
        "SELECT day, metrics_json FROM lateral_snapshot_daily WHERE day >= ? AND day <= ? ORDER BY day",
        (first_day, last_day))]


def get_run(conn: sqlite3.Connection, kind: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute("SELECT * FROM analysis_runs WHERE kind = ?", (kind,)).fetchone()
    return row


def set_run(conn: sqlite3.Connection, kind: str, *, started_at: datetime | None = None, ok_at: datetime | None = None,
            watermark: datetime | None = None, error: str | None = None,
            status: Mapping[str, Any] | None = None) -> None:
    """Set the given fields, keep the others. A success clears the last error."""
    values: dict[str, Any] = {}
    if started_at is not None:
        values["last_started_at"] = db_time(started_at)
    if ok_at is not None:
        values["last_ok_at"] = db_time(ok_at)
        values["last_error"] = None
    if watermark is not None:
        values["watermark"] = db_time(watermark)
    if error is not None:
        values["last_error"] = error
    if status is not None:
        values["status_json"] = json.dumps(status, default=str)
    with transaction(conn):
        conn.execute("INSERT INTO analysis_runs (kind) VALUES (?) ON CONFLICT(kind) DO NOTHING", (kind,))
        if values:
            conn.execute(f"UPDATE analysis_runs SET {', '.join(f'{k} = ?' for k in values)} WHERE kind = ?",
                         [*values.values(), kind])


def write_result(conn: sqlite3.Connection, kind: str, *, params: Mapping[str, Any], result: Mapping[str, Any],
                 at: datetime) -> None:
    conn.execute("INSERT INTO analysis_results (kind, computed_at, params_json, result_json) VALUES (?, ?, ?, ?) "
                 "ON CONFLICT(kind) DO UPDATE SET computed_at = excluded.computed_at, "
                 "params_json = excluded.params_json, result_json = excluded.result_json",
                 (kind, db_time(at), json.dumps(params, default=str), json.dumps(result, default=str)))


def read_result(conn: sqlite3.Connection, kind: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute("SELECT * FROM analysis_results WHERE kind = ?", (kind,)).fetchone()
    return row


def read_focus(conn: sqlite3.Connection) -> sqlite3.Row | None:
    """The focus list (services/analysis/focus.py), or None while it was made before the detection rules last changed
    (counting_change, detector_change): it ranks detections the reads now leave out (CURRENT) until the hourly
    analysis makes it again, 30 seconds after the upgraded service starts. Lab .106, 6.19.6 preview: the old rule's
    pivot chain led the lateral report as its worst finding while the report's own note said those chains are left
    out. Without it the readers say the list is not made yet, as on a new install."""
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM analysis_results WHERE kind = 'focus' AND computed_at >= COALESCE((SELECT MAX(changed_at) "
        "FROM (SELECT changed_at FROM counting_change UNION ALL SELECT changed_at FROM detector_change)), '')"
    ).fetchone()
    return row


def write_lateral_snapshot(conn: sqlite3.Connection, day: str, metrics: Mapping[str, Any]) -> None:
    conn.execute("INSERT INTO lateral_snapshot_daily (day, metrics_json) VALUES (?, ?) "
                 "ON CONFLICT(day) DO UPDATE SET metrics_json = excluded.metrics_json",
                 (day, json.dumps(metrics, default=str)))


def upsert_focus(conn: sqlite3.Connection, items: Sequence[FocusWrite], *, at: datetime) -> dict[str, datetime]:
    """Record the current items (first_seen kept across runs, also after an item was inactive) and mark
    every other item inactive. Returns each given item's first_seen."""
    stamp = db_time(at)
    with transaction(conn):
        for it in items:
            conn.execute(
                "INSERT INTO focus_items (fingerprint, kind, first_seen, last_seen, active, score, item_json) "
                "VALUES (?, ?, ?, ?, 1, ?, ?) ON CONFLICT(fingerprint) DO UPDATE SET kind = excluded.kind, "
                "last_seen = excluded.last_seen, active = 1, score = excluded.score, item_json = excluded.item_json",
                (it.fingerprint, it.kind, stamp, stamp, it.score, it.item_json))
        keep = [it.fingerprint for it in items]
        conn.execute(f"UPDATE focus_items SET active = 0 WHERE fingerprint NOT IN ({','.join('?' * len(keep))})",
                     keep)
        if not keep:
            return {}
        return {fp: datetime.fromisoformat(first) for fp, first in conn.execute(
            f"SELECT fingerprint, first_seen FROM focus_items WHERE fingerprint IN ({','.join('?' * len(keep))})",
            keep)}


def count_detections_before(conn: sqlite3.Connection, before: datetime, *, after_id: int) -> int:
    """Detections delete_expired would delete with an id above after_id (a SIEM cursor's, P7)."""
    return int(conn.execute(f"SELECT COUNT(*) FROM detections WHERE id > ? AND last_seen < ? AND {LIVE}",
                            (after_id, db_time(before))).fetchone()[0])


def count_rises_before(conn: sqlite3.Connection, before: datetime, *, after_id: int) -> int:
    """The same for the severity rises, which go with their detections."""
    return int(conn.execute("SELECT COUNT(*) FROM detection_rises r JOIN detections d ON d.id = r.detection_id "
                            f"WHERE r.id > ? AND d.last_seen < ? AND {LIVE}", (after_id, db_time(before))).fetchone()[0])


def delete_expired(conn: sqlite3.Connection, *, detections_before: datetime, focus_before: datetime,
                   snapshot_day_before: str) -> int:
    with transaction(conn):
        n = conn.execute("DELETE FROM detections WHERE last_seen < ?", (db_time(detections_before),)).rowcount
        conn.execute("DELETE FROM detection_rises WHERE detection_id NOT IN (SELECT id FROM detections)")
        n += conn.execute("DELETE FROM focus_items WHERE active = 0 AND last_seen < ?",
                          (db_time(focus_before),)).rowcount
        n += conn.execute("DELETE FROM lateral_snapshot_daily WHERE day < ?", (snapshot_day_before,)).rowcount
    return n


def copy_from(conn: sqlite3.Connection, schema: str) -> None:
    """Copy detections and the analysis results from an attached store (an on-demand store starts from the
    install's; the posture report computes its exposure again from the pull). The daily posture snapshots stay
    behind: an old day's numbers would outrank what the pull shows (review #4)."""
    conn.execute(f"INSERT INTO detections SELECT * FROM {schema}.detections")
    conn.execute(f"INSERT INTO analysis_results SELECT * FROM {schema}.analysis_results")
