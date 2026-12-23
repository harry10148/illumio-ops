"""Process start-up shared by `serve` and the rescue commands: the service lock,
settings (fail-closed), logging, the app database and the TLS material."""
from __future__ import annotations

import fcntl
import os
import sqlite3
import ssl
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from loguru import logger

from illumio_ops.paths import InstallPaths, resolve_paths
from illumio_ops.services.context import AppContext
from illumio_ops.services.ondemand import sweep_leftovers
from illumio_ops.services.siem.cursors import rewind_cursors
from illumio_ops.settings.schema import Settings
from illumio_ops.settings.secrets import (
    DEFAULT_ADMIN_PASSWORD,
    hash_password,
    new_secret_key,
)
from illumio_ops.settings.store import SettingsInvalid, SettingsStore
from illumio_ops.store import alerts as alert_store
from illumio_ops.store.db import ClosingConnection, connect, migrate, pending_migrations
from illumio_ops.store.flowdb.db import MIGRATIONS_PACKAGE as FLOW_MIGRATIONS
from illumio_ops.store.job_health import end_interrupted
from illumio_ops.tls import CertInfo, build_ssl_context, cert_info, ensure_self_signed

EXIT_LOCKED = 75   # EX_TEMPFAIL: another instance holds the lock
EXIT_CONFIG = 78   # EX_CONFIG: settings or TLS material unusable
EXIT_UNAVAILABLE = 69


class StartupError(Exception):
    def __init__(self, exit_code: int, message: str) -> None:
        self.exit_code = exit_code
        self.message = message
        super().__init__(message)


def acquire_service_lock(paths: InstallPaths) -> int:
    fd = os.open(paths.service_lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise StartupError(EXIT_LOCKED, "illumio-ops is already running for this installation "
                                        "(stop the service first).") from None
    return fd


def configure_logging(paths: InstallPaths | None, level: str) -> None:
    """stderr only while paths is None (before the settings are known to be valid)."""
    logger.remove()
    # A message is one entry: a line break in a name or in what a server answered would write another one, made up, under
    # any module's name (a traceback, ours, keeps its lines). diagnose would write the values of variables, keys too.
    logger.configure(patcher=_one_entry)
    logger.add(sys.stderr, level=level, diagnose=False)
    if paths is not None:
        logger.add(paths.logs_dir / "illumio-ops.log", level=level, rotation="10 MB", retention=10, enqueue=True,
                   diagnose=False)


def _one_entry(record: Any) -> None:
    lines = str(record["message"]).splitlines()
    # What follows is written as a continuation, which the log page reads as part of this entry.
    record["message"] = "\n    | ".join(lines) if len(lines) > 1 else "".join(lines)


def load_settings(store: SettingsStore) -> Settings:
    try:
        return store.load()
    except SettingsInvalid as exc:
        lines = "\n".join(f"  {loc or '(file)'}: {msg}" for loc, msg in exc.errors)
        raise StartupError(EXIT_CONFIG, f"The settings file {store.path} is not valid; nothing was changed.\n"
                                        f"{lines}") from None


def write_back_settings_upgrade(store: SettingsStore) -> None:
    """Once per installation, at the first start on a settings file whose upgrade changed report schedules (a Rule
    Hit Count schedule becomes a policy usage one, schema 13 → 14): the file is written at the current schema and
    each change logged (SettingsStore.persist_upgrade). Called after configure_logging(paths, ...), so the lines
    are in the log file as well as the journal. A file that cannot be written does not stop the service: the
    upgraded settings are the ones in force either way, and the next start tries again."""
    try:
        store.persist_upgrade()
    except OSError as exc:
        logger.error("the upgraded settings could not be written back to {} ({}); the report schedules run as "
                     "upgraded, and the next start tries again", store.path, exc.strerror or type(exc).__name__)


@dataclass
class Runtime:
    paths: InstallPaths
    ctx: AppContext
    ssl_ctx: ssl.SSLContext | None
    lock_fd: int

    def release(self) -> None:
        os.close(self.lock_fd)


def _tls_material(paths: InstallPaths, s: Settings) -> tuple[ssl.SSLContext | None, CertInfo | None]:
    tls = s.web.tls
    if not tls.enabled:
        return None, None
    if tls.mode == "self_signed":
        try:
            cert, key = ensure_self_signed(paths.tls_dir, tls)
        except OSError as exc:
            raise StartupError(EXIT_CONFIG, f"Cannot write the self-signed certificate in {paths.tls_dir} "
                                            f"({exc.strerror or type(exc).__name__}).") from None
    else:
        cert, key = Path(tls.cert_file), Path(tls.key_file)
        if not (cert.is_file() and key.is_file()):
            raise StartupError(EXIT_CONFIG, f"TLS certificate or key file not found ({cert}, {key}).")
    try:
        ctx = build_ssl_context(tls)
    except ssl.SSLError:
        raise StartupError(EXIT_CONFIG, "The TLS cipher list in the settings is not accepted "
                                        "(web.tls.ciphers).") from None
    try:
        ctx.load_cert_chain(cert, key)
    except (ssl.SSLError, OSError) as exc:
        raise StartupError(EXIT_CONFIG, f"The TLS certificate and key cannot be used together "
                                        f"({type(exc).__name__}).") from None
    return ctx, cert_info(cert)


def prepare(root: Path | None) -> Runtime:
    paths = resolve_paths(root)
    # An existing but invalid settings file stops us before anything is written
    # (no directories, no lock file, no log file).
    if paths.settings_file.exists():
        load_settings(SettingsStore(paths.settings_file))
    paths.ensure_dirs()
    lock_fd = acquire_service_lock(paths)
    try:
        if swept := sweep_leftovers(paths):  # an on-demand pull cut off by a crash or a stop
            logger.info("removed {} leftover on-demand file(s)", swept)
        store = SettingsStore(paths.settings_file)
        try:
            s = load_settings(store)
        except FileNotFoundError:
            # Only a brand-new root gets first-start settings. If this installation already
            # has a database or certificates, the file was lost: starting on defaults would
            # reopen it with the default sign-in and no address restriction.
            if paths.app_db.exists() or any(paths.tls_dir.iterdir()):
                raise StartupError(EXIT_CONFIG, f"The settings file {store.path} is missing from an existing "
                                                "installation. Restore it from a backup, or run "
                                                "`python -m illumio_ops.rescue init` to start over.") from None
            s = store.create_initial(password_hash=hash_password(DEFAULT_ADMIN_PASSWORD),
                                     secret_key=new_secret_key())
            logger.warning("no settings file found: created {} with the default sign-in", store.path)
        with connect(paths.app_db, factory=ClosingConnection) as conn:
            try:
                migrate(conn)
            except RuntimeError as exc:
                raise StartupError(EXIT_CONFIG, str(exc)) from None
            end_interrupted(conn, datetime.now(UTC))
            given = alert_store.backfill_devices(conn)  # alerts from before 6.8.0 learn which hosts they are about
            if given:
                logger.info("{} earlier alerts were given the hosts they are about", given)
        ssl_ctx, cert = _tls_material(paths, s)
        ctx = AppContext(paths=paths, settings=store, served_tls=s.web.tls,
                         served_cert_fingerprint=cert.fingerprint_sha256 if cert else None,
                         served_cert_expires=cert.not_after if cert else None)
        # The flow database is migrated here, before the listener, as the app database is: on the first job's
        # connection an upgrade's one-off migration (0002: 20 min at 1,000 workloads) held up every job and GUI
        # request opening the store (D1, .106). A database newer than this program stops the start.
        conn = connect(paths.flows_db)
        try:
            pending = pending_migrations(conn, FLOW_MIGRATIONS)
        finally:
            conn.close()  # a reset deletes this file; no connection outside FlowDb may stay open on it
        if pending:
            logger.warning("upgrading the flow database ({} migration(s)) before serving; at 1,000 workloads "
                           "this can take 20 minutes", pending)
        try:
            ctx.flows().connect().close()
        except RuntimeError as exc:
            raise StartupError(EXIT_CONFIG, str(exc)) from None
        rewind_cursors(ctx)
        return Runtime(paths, ctx, ssl_ctx, lock_fd)
    except sqlite3.DatabaseError as exc:
        os.close(lock_fd)
        if not any(said in str(exc) for said in ("not a database", "malformed")):
            raise  # locked, the disk, or a fault of ours: nobody is told to move a sound file away
        # Not one a restart changes: systemd stops trying (EXIT_CONFIG), and says why once instead of every ten seconds.
        raise StartupError(EXIT_CONFIG, f"A database in {paths.data_dir} is damaged ({exc}). Nothing was changed. Restore "
                                        "app.sqlite and flows.sqlite from a backup, or move the damaged file away to start "
                                        "with an empty one: flows.sqlite is collected again, app.sqlite holds alerts, "
                                        "report records and schedules.") from None
    except BaseException:
        os.close(lock_fd)
        raise
