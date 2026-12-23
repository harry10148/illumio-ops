"""One file with everything an installation cannot collect again, and back (scripts/backup.sh runs this):

    python -m illumio_ops.backup create [--with-flows] --root PATH > FILE    while the service runs
    python -m illumio_ops.backup check < FILE
    python -m illumio_ops.backup restore --root PATH < FILE                  while the service is stopped

Always in it: the settings, the web certificate, the application database (alerts, report records, schedules, the
operator log) and the reports. --with-flows adds the flow store and the archive, which are large; without them, traffic
older than what the PCE keeps is gone after a restore onto a new host.

It goes through standard input and output so that the account this runs as (the service's own: a database opened by root
leaves files the service cannot write) needs no access to where backups are kept.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import io
import json
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import IO, Any

from illumio_ops import __version__
from illumio_ops.paths import InstallPaths, resolve_paths
from illumio_ops.runtime import EXIT_LOCKED, StartupError, acquire_service_lock
from illumio_ops.services import operator_log
from illumio_ops.services.context import AppContext
from illumio_ops.settings.store import SettingsInvalid, SettingsStore, validate_settings
from illumio_ops.store import alerts as alert_store
from illumio_ops.store import siem as siem_store
from illumio_ops.store.db import APP_MIGRATIONS, _migrations, migrate
from illumio_ops.store.flowdb.db import MIGRATIONS_PACKAGE as FLOW_MIGRATIONS

EX_DATAERR, EX_CANTCREAT, EX_NOPERM = 65, 73, 77
FORMAT = 1
MANIFEST, SUMS = "manifest.json", "SHA256SUMS"
_DATABASES = {"data/app.sqlite": APP_MIGRATIONS, "data/flows.sqlite": FLOW_MIGRATIONS}
_FILES = {"config/settings.json", *_DATABASES}
_TREES = ("config/tls/", "data/archive/", "reports/")
_CHUNK = 1024 * 1024


class BackupError(Exception):
    """The message is for the person at the shell."""


def _say(line: str) -> None:
    sys.stderr.write(line + "\n")


# ── create ───────────────────────────────────────────────────────────────────

class _Hashing(io.RawIOBase):
    """The file as tarfile reads it, summed on the way."""

    def __init__(self, inner: IO[bytes]) -> None:
        self._inner, self.sum = inner, hashlib.sha256()

    def read(self, size: int = -1) -> bytes:
        data = self._inner.read(size)
        self.sum.update(data)
        return data


def _snapshot(db: Path, to: Path) -> int:
    """A whole copy of a database in use, as of one moment, checked. Its schema version."""
    with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)) as src, closing(sqlite3.connect(to)) as dst:
        src.backup(dst)  # in one step: writers go on (WAL), and the copy does not start over because of them
        said = dst.execute("PRAGMA quick_check(1)").fetchone()[0]
        if said != "ok":
            raise BackupError(f"{db} is damaged ({said}): no backup was made. Keep the earlier ones.")
        return int(dst.execute("PRAGMA user_version").fetchone()[0])


def _tree(base: Path, name: str) -> Iterator[tuple[str, Path]]:
    for p in sorted(base.rglob("*")):
        rel = p.relative_to(base)
        if p.is_file() and not p.is_symlink() and not any(part.startswith(".") for part in rel.parts):
            yield f"{name}/{rel.as_posix()}", p


def _db_bytes(db: Path) -> int:
    return sum(p.stat().st_size for p in (db, db.with_name(db.name + "-wal")) if p.exists())


def create(paths: InstallPaths, out: IO[bytes], *, with_flows: bool) -> dict[str, Any]:
    settings = paths.settings_file.read_bytes()
    try:
        s = validate_settings(json.loads(settings))
    except (SettingsInvalid, ValueError):
        raise BackupError(f"{paths.settings_file} is not valid; run the rescue command check-settings first") from None
    dbs = [paths.app_db, *([paths.flows_db] if with_flows else [])]
    need, free = sum(map(_db_bytes, dbs)), shutil.disk_usage(paths.data_dir).free
    if free < need * 1.1:
        raise BackupError(f"the copies of the databases need {need // 1048576:,} MB in {paths.data_dir} for a while, and "
                          f"{free // 1048576:,} MB are free")
    for left in paths.data_dir.glob(".backup-*"):  # copies of a run that was killed
        if left.stat().st_mtime < time.time() - 86_400:
            shutil.rmtree(left, ignore_errors=True)
    sums: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix=".backup-", dir=paths.data_dir) as tmp:
        copies, schemas = {}, {}
        for db in dbs:
            if db.exists():
                name = f"data/{db.name}"
                copies[name] = Path(tmp) / db.name
                schemas[name] = _snapshot(db, copies[name])
        files = [*copies.items(), *_tree(paths.tls_dir, "config/tls"), *_tree(paths.reports_dir, "reports"),
                 *(_tree(paths.archive_dir, "data/archive") if with_flows else ())]
        manifest = {"product": "illumio-ops", "format": FORMAT, "version": __version__,
                    "created_at": datetime.now(UTC).isoformat(timespec="seconds"), "schemas": schemas,
                    "with_flows": with_flows, "pce": s.pce.url, "bytes": sum(p.stat().st_size for _, p in files if p.exists())}
        with tarfile.open(fileobj=out, mode="w|gz") as tar:
            def add(name: str, fh: IO[bytes], size: int) -> None:
                info = tarfile.TarInfo(name)
                info.size, info.mode, info.mtime = size, 0o600, int(datetime.now(UTC).timestamp())
                reading = _Hashing(fh)
                tar.addfile(info, reading)
                sums[name] = reading.sum.hexdigest()

            for name, data in ((MANIFEST, json.dumps(manifest, indent=2).encode()), ("config/settings.json", settings)):
                add(name, io.BytesIO(data), len(data))
            for name, path in files:
                try:
                    fh = path.open("rb")
                except FileNotFoundError:
                    continue  # a report deleted meanwhile
                with fh:
                    add(name, fh, os.fstat(fh.fileno()).st_size)
            text = "".join(f"{digest}  {name}\n" for name, digest in sums.items()).encode()
            last = tarfile.TarInfo(SUMS)
            last.size, last.mode = len(text), 0o600
            tar.addfile(last, io.BytesIO(text))
    out.flush()
    outside = [str(p) for p in (s.web.tls.cert_file, s.web.tls.key_file, s.pce.verify_tls,
                                *(d.verify_tls for d in s.siem.destinations))
               if isinstance(p, str) and p and not Path(p).is_relative_to(paths.config_dir)]
    if outside:
        _say("Not in the backup, as they are outside the installation: " + ", ".join(dict.fromkeys(outside)))
    return manifest


# ── read back ────────────────────────────────────────────────────────────────

def _allowed(name: str) -> bool:
    p = PurePosixPath(name)
    if p.is_absolute() or ".." in p.parts or p.as_posix() != name:
        return False
    return name in _FILES or any(name.startswith(t) for t in _TREES)


def _read(src: IO[bytes], keep: Callable[[dict[str, Any], str], IO[bytes] | None]) -> dict[str, Any]:
    """Goes through a backup from end to end; keep(name, size) gives the file to write each member to, or None. Refuses
    one that is cut off, changed or not ours."""
    manifest: dict[str, Any] | None = None
    seen: dict[str, str] = {}
    listed: dict[str, str] | None = None
    try:
        with tarfile.open(fileobj=src, mode="r|gz") as tar:
            for m in tar:
                fh = tar.extractfile(m) if m.isreg() else None
                if fh is None or listed is not None or m.name in seen or not (m.name in (MANIFEST, SUMS) or _allowed(m.name)):
                    raise BackupError(f"this is not a backup of illumio-ops ({m.name})")
                if m.name == SUMS:
                    listed = {name: digest for digest, name in (line.split("  ", 1) for line in fh.read().decode().splitlines())}
                    continue
                digest = hashlib.sha256()
                if m.name == MANIFEST:
                    data = fh.read()
                    digest.update(data)
                    manifest = json.loads(data)
                    _usable(manifest)
                elif manifest is None:
                    raise BackupError("this is not a backup of illumio-ops (it does not start with a manifest)")
                else:
                    with keep(manifest, m.name) or io.BytesIO() as to:
                        while chunk := fh.read(_CHUNK):
                            digest.update(chunk)
                            if not isinstance(to, io.BytesIO):
                                to.write(chunk)
                seen[m.name] = digest.hexdigest()
    except (KeyError, TypeError, AttributeError):  # a manifest of another shape
        raise BackupError("this is not a backup this version of illumio-ops can read") from None
    except (tarfile.TarError, EOFError, OSError, ValueError) as exc:
        raise BackupError(f"the backup cannot be read to its end ({type(exc).__name__}: {exc})") from None
    if manifest is None or listed is None:
        raise BackupError("the backup is cut off: its list of files is missing")
    if wrong := sorted(set(listed.items()) ^ set(seen.items())):
        raise BackupError(f"the backup is damaged: {wrong[0][0]} is not what was saved")
    if not _FILES.difference({"data/flows.sqlite"}) <= set(seen):
        raise BackupError("the backup has no settings or no application database")
    return manifest


def _usable(manifest: Any) -> None:
    if not isinstance(manifest, dict) or manifest.get("product") != "illumio-ops" or manifest.get("format") != FORMAT:
        raise BackupError("this is not a backup this version of illumio-ops can read")
    for name, version in manifest["schemas"].items():
        if version > len(_migrations(_DATABASES[name])):
            raise BackupError(f"the backup was made by illumio-ops {manifest['version']}, newer than this one ({__version__}): "
                              "install that version first")


def check(src: IO[bytes]) -> dict[str, Any]:
    return _read(src, lambda _manifest, _name: None)


# ── restore ──────────────────────────────────────────────────────────────────

def restore(paths: InstallPaths, src: IO[bytes], stamp: str) -> dict[str, Any]:
    """Everything is unpacked next to its place and checked before anything there is touched; what was there stays beside
    it as *.before-restore-<time>. A failure on the way puts back what was moved."""
    bases = {"config": paths.config_dir, "data": paths.data_dir, "reports": paths.reports_dir}  # each may be a mount
    stages = {k: b / f".restore-{stamp}" for k, b in bases.items()}

    def keep(manifest: dict[str, Any], name: str) -> IO[bytes]:
        if not stages["config"].exists():
            free = shutil.disk_usage(paths.data_dir).free
            if free < manifest["bytes"] * 1.05:
                raise BackupError(f"the backup unpacks to {manifest['bytes'] // 1048576:,} MB, and {free // 1048576:,} MB are free "
                                  f"in {paths.data_dir}")
            for d in stages.values():
                d.mkdir(mode=0o700)
        top, rest = name.split("/", 1)
        to = stages[top] / rest
        to.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        return os.fdopen(os.open(to, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")

    moved: list[tuple[Path, Path]] = []

    def move(a: Path, b: Path) -> None:
        a.rename(b)
        moved.append((a, b))

    try:
        manifest = _read(src, keep)
        try:
            validate_settings(json.loads((stages["config"] / "settings.json").read_text(encoding="utf-8")))
        except (SettingsInvalid, ValueError):
            raise BackupError(f"the settings in the backup would not start with {__version__}") from None
        try:
            # What the backup has takes the place of what is there; what it leaves out (the flow store) stays.
            places = [("config", "settings.json"), ("config", "tls"), ("data", "app.sqlite")]
            if manifest["with_flows"]:
                places += [("data", "flows.sqlite"), ("data", "archive")]
            for top, name in places:
                for suffix in ("", "-wal", "-shm") if name.endswith(".sqlite") else ("",):
                    if (here := bases[top] / f"{name}{suffix}").exists():
                        move(here, bases[top] / f"{name}.before-restore-{stamp}{suffix}")
                if (new := stages[top] / name).exists():
                    move(new, bases[top] / name)
            aside = paths.reports_dir / f".before-restore-{stamp}"  # all of them: a new report would take a number again
            aside.mkdir(mode=0o700)
            for p in [p for p in paths.reports_dir.iterdir() if not p.name.startswith(".")]:
                move(p, aside / p.name)
            for p in list(stages["reports"].iterdir()):
                move(p, paths.reports_dir / p.name)
        except OSError as exc:
            for a, b in reversed(moved):
                b.rename(a)
            raise BackupError(f"could not put the files in place ({exc}); everything is as it was") from None
    finally:
        for d in stages.values():
            shutil.rmtree(d, ignore_errors=True)
    paths.ensure_dirs()
    return manifest


# ── the command ──────────────────────────────────────────────────────────────

def _context(paths: InstallPaths) -> AppContext:
    store = SettingsStore(paths.settings_file)
    store.load()
    return AppContext(paths=paths, settings=store)


def _carry_on(ctx: AppContext, before: Path, *, with_flows: bool) -> None:
    """The restored database goes on where the one it replaced had got to. Its alerts take no number the SIEM has been
    given for another; and with the flow store left as it is, what was sent and evaluated from it since the backup is not
    sent and alerted about a second time."""
    with ctx.db() as conn:
        migrate(conn)  # it may be an older version's
    if not before.exists():
        return
    with closing(sqlite3.connect(f"file:{before}?mode=ro", uri=True)) as old, ctx.db() as conn:
        old.row_factory = sqlite3.Row
        alert_store.raise_id_floor(conn, alert_store.last_id_given(old))
        if not with_flows:
            for (_, source), cur in siem_store.cursors(old).items():
                if source in siem_store.FLOW_SOURCES:
                    siem_store.move_on(conn, cur)
            alert_store.carry_eval_state(conn, old)


def _record(ctx: AppContext, action: str, manifest: dict[str, Any]) -> None:
    operator_log.record(ctx, action, actor=os.environ.get("SUDO_USER") or getpass.getuser(), channel="shell", changes=[
        operator_log.Change(field=k, after=manifest[k]) for k in ("version", "created_at", "with_flows")])


def _what(manifest: dict[str, Any]) -> str:
    return (f"made {manifest['created_at']} by illumio-ops {manifest['version']}, "
            f"{'with' if manifest['with_flows'] else 'without'} the flow store, for PCE {manifest['pce'] or '(not set)'}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m illumio_ops.backup")
    sub = ap.add_subparsers(dest="command", required=True)
    for name in ("create", "check", "restore"):
        sp = sub.add_parser(name)
        sp.add_argument("--root", type=Path, default=None)
        if name == "create":
            sp.add_argument("--with-flows", action="store_true")
    args = ap.parse_args(argv)
    try:
        if args.command == "check":
            _say(f"The backup is whole: {_what(check(sys.stdin.buffer))}.")
            return 0
        paths = resolve_paths(args.root)
        if not paths.data_dir.is_dir():
            raise BackupError(f"{paths.root} holds no installation")
        if os.geteuid() != paths.data_dir.stat().st_uid:
            _say(f"Run this as the account that owns {paths.data_dir} (backup.sh does).")
            return EX_NOPERM
        if args.command == "create":
            if sys.stdout.isatty():
                raise BackupError("the backup goes to standard output: send it to a file")
            manifest = create(paths, sys.stdout.buffer, with_flows=args.with_flows)
            _record(_context(paths), "backup.create", manifest)
            return 0
        try:
            fd = acquire_service_lock(paths)
        except StartupError as exc:
            _say(exc.message)
            return EXIT_LOCKED
        try:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            manifest = restore(paths, sys.stdin.buffer, stamp)
            ctx = _context(paths)
            try:
                _carry_on(ctx, paths.data_dir / f"app.sqlite.before-restore-{stamp}", with_flows=manifest["with_flows"])
            except sqlite3.Error as exc:  # the files are in place: this must not read as "not restored"
                _say(f"The progress of the database that was replaced could not be read ({exc}): what was sent to the SIEM or "
                     "alerted about since the backup may be sent again.")
            _record(ctx, "backup.restore", manifest)
        finally:
            os.close(fd)
        _say(f"Restored: {_what(manifest)}. What was there is kept as *.before-restore-{stamp} in config/, data/ and reports/.")
        return 0
    except BackupError as exc:
        _say(f"{exc}")
        return EX_DATAERR
    except (OSError, sqlite3.Error) as exc:
        _say(f"{type(exc).__name__}: {exc}")
        return EX_CANTCREAT


if __name__ == "__main__":
    raise SystemExit(main())
