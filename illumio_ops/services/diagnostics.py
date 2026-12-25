"""A support snapshot. No service startup, migrations, locks or calls to the PCE."""

from __future__ import annotations

import argparse
import io
import json
import os
import platform
import shutil
import socket
import sqlite3
import ssl
import sys
import zipfile
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from illumio_ops import __version__
from illumio_ops.domain.timefmt import store_time
from illumio_ops.domain.values import Language
from illumio_ops.i18n import translate
from illumio_ops.paths import InstallPaths, resolve_paths
from illumio_ops.services.collect.status import collection_status
from illumio_ops.services.context import AppContext
from illumio_ops.services.diagnostic_mask import NAME_KEYS, Mask, fields_of, recover
from illumio_ops.services.logs import log_files
from illumio_ops.services.siem.status import siem_status
from illumio_ops.settings.secrets import redact
from illumio_ops.settings.store import SettingsStore
from illumio_ops.store.db import ClosingConnection
from illumio_ops.store.flowdb.db import FlowDb
from illumio_ops.store.job_health import list_health
from illumio_ops.store.siem import dlq_counts

LOG_LIMIT = 5 * 1024 * 1024


def _open(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, factory=ClosingConnection)
    conn.row_factory = sqlite3.Row
    return conn


class _Flows(FlowDb):
    def connect(self) -> sqlite3.Connection:
        return _open(self.path)


class _Context(AppContext):
    def db(self) -> sqlite3.Connection:
        return _open(self.paths.app_db)


def _section(read: Callable[[], Any]) -> Any:
    try:
        return read()
    except Exception as exc:  # noqa: BLE001 - one broken section must not stop the others
        # Validation messages can quote the entire input, including credentials.
        return {"error": type(exc).__name__}


def _rows(path: Path, sql: str, args: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    with _open(path) as conn:
        return [dict(row) for row in conn.execute(sql, args)]


def _database(path: Path, tables: tuple[str, ...]) -> dict[str, Any]:
    with _open(path) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        # An upper bound after retention, but still a single index lookup for a huge flow store.
        counts = {t: conn.execute(f"SELECT MAX(rowid) FROM {t}").fetchone()[0] or 0 for t in tables}
    wal = Path(str(path) + "-wal")
    return {
        "schema_version": version,
        "max_rowid": counts,
        "bytes": path.stat().st_size,
        "wal_bytes": wal.stat().st_size if wal.exists() else 0,
    }


def _usage(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file() and not p.is_symlink())


def _uptime() -> float:
    boot = float(Path("/proc/uptime").read_text().split()[0])
    ticks = int(Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[19])
    return boot - ticks / os.sysconf("SC_CLK_TCK")


def _system(p: InstallPaths, store: SettingsStore, now: datetime, serving: bool) -> dict[str, Any]:
    release = platform.freedesktop_os_release()
    mem = {
        k.rstrip(":"): int(n) * 1024
        for k, n, *_ in map(str.split, Path("/proc/meminfo").read_text().splitlines())
        if k in ("MemTotal:", "MemAvailable:")
    }
    disk = shutil.disk_usage(p.data_dir if p.data_dir.exists() else p.root)
    return {
        "version": __version__,
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "openssl": ssl.OPENSSL_VERSION,
        "os": release.get("NAME"),
        "os_version": release.get("VERSION_ID"),
        "kernel": platform.release(),
        "machine": platform.machine(),
        "glibc": platform.libc_ver()[1],
        "cpu_count": os.cpu_count(),
        "memory_bytes": mem,
        "disk_bytes": disk.total,
        "free_bytes": disk.free,
        "process_uptime_seconds": _section(_uptime) if serving else None,
        "utc": now.isoformat(),
        "server_timezone": now.astimezone().strftime("%Z %z"),
        "display_timezone": _section(lambda: store.current().display.timezone),
        "settings_schema_version": _section(lambda: store.current().schema_version),
        "app": _section(lambda: _database(p.app_db, ("reports", "alerts", "operator_log", "siem_dlq"))),
        "flow": _section(lambda: _database(p.flows_db, ("flows", "events", "workloads"))),
        "archive_bytes": _section(lambda: _usage(p.archive_dir)),
        "reports_bytes": _section(lambda: _usage(p.reports_dir)),
    }


def _alerts(path: Path, store: SettingsStore, now: datetime) -> dict[str, Any]:
    status = {r["rule_id"]: r["status"] for r in _rows(path, "SELECT rule_id,status FROM alert_rule_status")}
    rules = [
        {"id": r.id, "type": r.type, "enabled": r.enabled, "notify": r.notify, "last_status": status.get(r.id)}
        for r in store.current().alerts.rules
    ]
    since = store_time(now - timedelta(days=7))
    channels = store.current().alerts.channels
    return {
        # why nobody was told: what each channel takes, and the windows notifications were held in (not what for)
        "channel_settings": {name: {"enabled": c.enabled, "min_severity": c.min_severity} for name, c in channels},
        "maintenance_windows": _rows(
            path, "SELECT starts_at,ends_at,keep_critical,ended_by IS NOT NULL AS ended_early,settled_at FROM notification_pauses "
            "ORDER BY ends_at DESC LIMIT 20"
        ),
        "deliveries_7d": _rows(
            path,
            "SELECT d.channel,d.status,d.about,count(*) AS count FROM alert_deliveries d JOIN alerts a ON a.id=d.alert_id "
            "WHERE a.fired_at BETWEEN ? AND ? GROUP BY 1,2,3",
            (since, store_time(now)),
        ),
        "channels": _rows(
            path, "SELECT channel,consecutive_failures,cooldown_until,last_error,last_ok_at FROM channel_state"
        ),
        "rules": rules,
        "counts_7d": _rows(
            path,
            "SELECT severity,rule_id,count(*) AS count FROM alerts "
            "WHERE fired_at BETWEEN ? AND ? GROUP BY severity,rule_id",
            (since, store_time(now)),
        ),
        "failures": _rows(
            path,
            "SELECT channel,attempts,last_error FROM alert_deliveries WHERE status='failed' ORDER BY id DESC LIMIT 50",
        ),
    }


def _siem(ctx: AppContext, now: datetime) -> dict[str, Any]:
    # A pending count can walk the entire unsent event history.
    data = siem_status(ctx, now=now, count_pending=False).model_dump(mode="json")
    with ctx.db() as conn:
        data["dlq_counts"] = dlq_counts(conn)
    data["errors"] = _rows(
        ctx.paths.app_db,
        "SELECT destination_id,source,error,attempts,quarantined_at FROM siem_dlq ORDER BY id DESC LIMIT 20",
    )
    return data


def _jobs(path: Path) -> list[dict[str, Any]]:
    with _open(path) as conn:
        return [job.model_dump(mode="json") for job in list_health(conn)]


class _Reads:
    """Reads that may fail one by one: what could not be read is left out, and that something was is remembered."""

    def __init__(self) -> None:
        self.failed = False

    @contextmanager
    def tried(self, *errors: type[Exception]) -> Iterator[None]:
        try:
            yield
        except errors:
            self.failed = True


def _hosts_of(value: str) -> set[str]:
    host = urlsplit(value).hostname if "://" in value else value
    return {host} if host and " " not in host else set()


def _earlier(app_db: Path, reads: _Reads) -> tuple[set[str], set[str]]:
    """The hosts and names of settings since changed or removed (a SIEM destination, the PCE before a switch): they are
    still in the log. Entry by entry, so that one that cannot be read leaves the others."""
    hosts: set[str] = set()
    names: set[str] = set()
    rows: list[Any] = []
    with reads.tried(sqlite3.Error), _open(app_db) as conn:
        rows = conn.execute("SELECT changes_json FROM operator_log").fetchall()
    for (text,) in rows:
        with reads.tried(ValueError, TypeError, KeyError, AttributeError):
            for change in json.loads(text)["changes"]:
                leaf = str(change.get("field")).rpartition(".")[2]
                for key, value in fields_of([{leaf: change.get("before")}, {leaf: change.get("after")}]):
                    if key in NAME_KEYS:
                        names.add(value)
                    elif key.endswith(("host", "url")):
                        with reads.tried(ValueError):
                            hosts |= _hosts_of(value)
    return hosts, names


def _mask(p: InstallPaths, store: SettingsStore, keep: bool) -> tuple[Mask, bool]:
    """(the mask, whether something that holds names could not be read: then some may be left in the logs)."""
    settings: list[Any] = []
    with suppress(OSError):
        settings.append(recover(p.settings_file.read_text(errors="replace")))
    with suppress(RuntimeError):
        settings.append(store.current().model_dump(mode="json"))
    reads = _Reads()
    reads.failed = not settings or "parts" in settings[0]  # not whole: only what could be picked out of it is known
    host = socket.gethostname()
    hosts = {host, host.split(".")[0]}
    names: set[str] = set()
    if not keep:
        with reads.tried(sqlite3.Error), _open(p.flows_db) as conn:
            hosts.update(r[0] for r in conn.execute("SELECT hostname FROM workloads") if isinstance(r[0], str))
        # A changed PCE may still be the one the collection database is bound to.
        with reads.tried(sqlite3.Error, ValueError), _open(p.flows_db) as conn:
            for row in conn.execute("SELECT pce_url FROM pce_binding"):
                if bound := urlsplit(row[0]).hostname:
                    hosts.add(bound)
        earlier = _earlier(p.app_db, reads)
        hosts |= earlier[0]
        names |= earlier[1]
        for sql in (
            "SELECT actor FROM operator_log",
            "SELECT name,ruleset_name FROM rule_schedules",
            "SELECT name FROM custom_reports",
            ("SELECT json_extract(j.value,'$.title') FROM custom_reports, json_each(sections_json) j"),
        ):
            with reads.tried(sqlite3.Error), _open(p.app_db) as conn:
                names.update(v for row in conn.execute(sql) for v in row if isinstance(v, str))
    return Mask(settings, hosts, names, keep), reads.failed


def _logs(folder: Path, mask: Mask, files: dict[str, bytes]) -> bool:
    left = LOG_LIMIT
    for path in log_files(folder):
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as f:
            size = f.seek(0, 2)
            f.seek(max(0, size - left - 1))
            raw = f.read(left + 1)
        if len(raw) > left:
            raw = raw.partition(b"\n")[2]
        data = mask.text(raw.decode(errors="replace")).encode()
        if len(data) > left:
            data = data[len(data) - left - 1 :].partition(b"\n")[2]
            files["logs/" + path.name] = data
            return True
        files["logs/" + path.name] = data
        if size > left:
            return True
        left -= len(data)
    return False


class SecretFound(ValueError):
    """Only the affected file may leave the exporter."""


def _said(name: str, data: str) -> str:
    """What a file says that this product did not write into it: the names of its fields are the product's own, and a
    password that is a word of one ("collection", "admin") would keep anything from ever being exported."""
    if name == "README.txt":
        return ""
    if not name.endswith(".json"):
        return data

    def values(node: Any) -> Iterator[str]:
        if isinstance(node, dict | list):
            for child in node.values() if isinstance(node, dict) else node:
                yield from values(child)
        elif isinstance(node, str):
            yield node
    return "\n".join(values(json.loads(data)))


def _check(blob: bytes, secrets: set[str]) -> None:
    needles = [s for s in secrets if len(s) >= 4]
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        for name in archive.namelist():
            said = _said(name, archive.read(name).decode())
            if any(s in said for s in needles):
                raise SecretFound(name)


def _language(store: SettingsStore) -> Language:
    try:
        return store.current().display.language
    except RuntimeError:
        return Language.EN


def _json(mask: Mask, read: Callable[[], Any]) -> bytes:
    def encode(value: Any) -> bytes:
        return json.dumps(value, indent=2, ensure_ascii=False).encode()

    # A damaged column can also fail during serialization.
    result = _section(lambda: encode(mask.data(read())))
    return result if isinstance(result, bytes) else encode(result)


def build(
    ctx_or_paths: AppContext | InstallPaths, *, keep_names: bool, now: datetime, extra: Mapping[str, bytes] = {}
) -> bytes:
    now = now.astimezone(UTC)
    if isinstance(ctx_or_paths, AppContext):
        p, store = ctx_or_paths.paths, ctx_or_paths.settings
    else:
        p = ctx_or_paths
        store = SettingsStore(p.settings_file)
        _section(store.load)
    mask, partial = _mask(p, store, keep_names)
    lang = _language(store)

    def context() -> AppContext:
        return _Context(p, store, flowdb=_Flows(p.flows_db))

    sections: dict[str, Callable[[], Any]] = {
        "system": lambda: _system(p, store, now, isinstance(ctx_or_paths, AppContext)),
        "collection": lambda: collection_status(context(), now=now).model_dump(mode="json"),
        "jobs": lambda: _jobs(p.app_db),
        "alerts": lambda: _alerts(p.app_db, store, now),
        "siem": lambda: _siem(context(), now),
        "reports": lambda: _rows(
            p.app_db,
            "SELECT report_type,status,trigger,created_at,started_at,finished_at,"
            "error_key,error_detail,email_status FROM reports ORDER BY id DESC LIMIT 50",
        ),
        "operator-log": lambda: _rows(
            p.app_db,
            "SELECT id,at,actor,channel,source_ip,action,target,outcome,reason "
            "FROM operator_log ORDER BY id DESC LIMIT 200",
        ),
        "settings": lambda: redact(store.current()),
    }
    files = {key + ".json": _json(mask, read) for key, read in sections.items()}
    cut = _section(lambda: _logs(p.logs_dir, mask, files))
    if isinstance(cut, dict):
        files["logs/error.json"] = json.dumps(cut, indent=2).encode()
    for name, content in extra.items():
        if Path(name).name != name or name in files or name in ("", "..", "README.txt"):
            raise ValueError("extra")
        files[name] = mask.text(content.decode(errors="replace")).encode()
    lines = [
        translate(lang, "diag_intro", {"version": __version__, "when": now.isoformat(), "system": platform.system()}),
        translate(lang, "diag_files"),
        translate(lang, "diag_excludes"),
        translate(lang, "diag_kept" if keep_names else "diag_masked"),
    ]
    if cut is True:
        lines.append(translate(lang, "diag_cut"))
    if not keep_names:
        lines.append(translate(lang, "diag_mask_short"))
    if partial and not keep_names:
        lines.append(translate(lang, "diag_mask_partial"))
    files["README.txt"] = ("\n".join(lines) + "\n").encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    blob = out.getvalue()
    _check(blob, mask.secrets)
    return blob


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path)
    parser.add_argument("--keep-names", action="store_true")
    parser.add_argument("--systemd", action="store_true")
    args = parser.parse_args()
    paths = resolve_paths(args.root)
    extra = {}
    if args.systemd:
        state, _, journal = sys.stdin.buffer.read().partition(b"\0")
        extra = {"systemd.txt": state, "journal.txt": journal}
    store = SettingsStore(paths.settings_file)
    _section(store.load)
    lang = _language(store)
    try:
        data = build(paths, keep_names=args.keep_names, now=datetime.now(UTC), extra=extra)
    except SecretFound as exc:
        sys.exit(translate(lang, "diag_blocked", {"file": str(exc)}))
    sys.stdout.buffer.write(data)
    sys.stderr.write(translate(lang, "diag_kept" if args.keep_names else "diag_masked") + "\n")


if __name__ == "__main__":
    main()
