"""`python -m illumio_ops serve`: refuses to start rather than guess."""
import fcntl
import json
import os
import signal
import socket
import ssl
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from illumio_ops.paths import resolve_paths
from illumio_ops.runtime import prepare
from illumio_ops.settings.store import SettingsStore
from tests.web.conftest import cached_hash

REPO = Path(__file__).resolve().parents[1]


def _run(root: Path, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    env = os.environ | {"PYTHONPATH": str(REPO), "ILLUMIO_OPS_RATELIMIT_URI": "memory://"}
    return subprocess.run([sys.executable, "-m", "illumio_ops", "serve", "--root", str(root)],
                          capture_output=True, text=True, timeout=timeout, env=env, cwd="/", check=False)


def _initial(root: Path, port: int = 5001) -> Path:
    paths = resolve_paths(root)
    paths.ensure_dirs()
    SettingsStore(paths.settings_file).create_initial(password_hash=cached_hash("illumio"),
                                                      secret_key="ab" * 32, port=port)
    return paths.settings_file


def test_serve_refuses_invalid_settings(tmp_path):
    f = _initial(tmp_path)
    d = json.loads(f.read_text())
    d["web"]["port"] = 0
    f.write_text(json.dumps(d))
    before = f.read_bytes()
    r = _run(tmp_path)
    assert r.returncode == 78
    assert "web.port" in r.stderr
    assert f.read_bytes() == before


def test_second_instance_refused(tmp_path):
    _initial(tmp_path)
    paths = resolve_paths(tmp_path)
    fd = os.open(paths.service_lock, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        r = _run(tmp_path)
    finally:
        os.close(fd)
    assert r.returncode == 75 and "already running" in r.stderr


def test_fresh_root_creates_initial_settings_0600(tmp_path):
    root = tmp_path / "fresh"  # no config/ or data/ yet
    rt = prepare(root)
    try:
        assert (rt.paths.settings_file.stat().st_mode & 0o777) == 0o600
        s = rt.ctx.settings.current()
        assert s.web.username == "illumio" and s.web.port == 5001
        assert rt.paths.app_db.is_file() and rt.ssl_ctx is not None
        assert rt.ctx.served_cert_fingerprint
    finally:
        rt.release()


def test_provided_cert_missing_is_refused(tmp_path):
    f = _initial(tmp_path)
    d = json.loads(f.read_text())
    d["web"]["tls"].update(mode="provided", cert_file="/nonexistent/cert.pem", key_file="/nonexistent/key.pem")
    f.write_text(json.dumps(d))
    r = _run(tmp_path)
    assert r.returncode == 78 and "certificate" in r.stderr.lower()


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_serve_starts_https_and_stops_on_sigterm(tmp_path):
    port = _free_port()
    _initial(tmp_path, port=port)
    env = os.environ | {"PYTHONPATH": str(REPO), "ILLUMIO_OPS_RATELIMIT_URI": "memory://"}
    proc = subprocess.Popen([sys.executable, "-m", "illumio_ops", "serve", "--root", str(tmp_path)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, cwd="/")
    try:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        body = None
        for _ in range(100):
            try:
                with urllib.request.urlopen(f"https://127.0.0.1:{port}/api/auth/csrf", context=ctx, timeout=2) as r:
                    body = json.loads(r.read())
                break
            except OSError:
                time.sleep(0.1)
        assert body is not None and body["ok"] is True
    finally:
        proc.send_signal(signal.SIGTERM)
        _out, err = proc.communicate(timeout=30)
    assert proc.returncode == 0, err[-2000:]
    assert (tmp_path / "data" / "app.sqlite").exists() and not (tmp_path / "data" / "app.sqlite-wal").exists()


def _tree(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


def test_invalid_settings_write_nothing_at_all(tmp_path):
    cfg = tmp_path / "config"
    cfg.mkdir()
    f = cfg / "settings.json"
    paths = resolve_paths(tmp_path)
    SettingsStore(paths.settings_file).create_initial(password_hash=cached_hash("illumio"), secret_key="ab" * 32)
    d = json.loads(f.read_text())
    d["web"]["port"] = 0
    f.write_text(json.dumps(d))
    before = _tree(tmp_path)
    r = _run(tmp_path)
    assert r.returncode == 78
    assert _tree(tmp_path) == before  # no logs/, no data/service.lock, nothing


def test_undecodable_settings_exit_78(tmp_path):
    f = _initial(tmp_path)
    f.write_bytes(b'{"schema_version": 1, "x": "\xff"}')
    r = _run(tmp_path)
    assert r.returncode == 78 and "Traceback" not in r.stderr


def test_bad_ciphers_exit_78(tmp_path):
    f = _initial(tmp_path)
    d = json.loads(f.read_text())
    d["web"]["tls"]["ciphers"] = "THIS_IS_NOT_A_CIPHER"
    f.write_text(json.dumps(d))
    r = _run(tmp_path)
    assert r.returncode == 78 and "Traceback" not in r.stderr


def test_unwritable_certificate_directory_exit_78(tmp_path):
    _initial(tmp_path)
    tls_dir = resolve_paths(tmp_path).tls_dir
    tls_dir.chmod(0o500)
    try:
        r = _run(tmp_path)
    finally:
        tls_dir.chmod(0o700)
    assert r.returncode == 78 and "Traceback" not in r.stderr


def test_missing_settings_on_an_existing_installation_is_refused(tmp_path):
    rt = prepare(tmp_path)  # first start: creates settings, database, certificate
    rt.release()
    rt.paths.settings_file.unlink()
    r = _run(tmp_path)
    assert r.returncode == 78 and "rescue" in r.stderr
    assert not rt.paths.settings_file.exists()


def test_flow_database_is_migrated_before_serving(tmp_path):
    # D1 (.106 upgrade): migrated on the first job's connection instead, the one-off 0002 (20 min at 1,000 workloads)
    # held up every job and GUI request opening the store; at startup the listener simply starts after it.
    import sqlite3

    from illumio_ops.store.db import _migrations
    from illumio_ops.store.flowdb.db import MIGRATIONS_PACKAGE

    rt = prepare(tmp_path / "root")
    try:
        with sqlite3.connect(rt.paths.flows_db) as conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == len(_migrations(MIGRATIONS_PACKAGE))
    finally:
        rt.release()


def test_newer_flow_database_is_refused_at_startup(tmp_path):
    import sqlite3

    from illumio_ops.runtime import StartupError

    paths = resolve_paths(tmp_path / "root")
    paths.ensure_dirs()
    with sqlite3.connect(paths.flows_db) as conn:
        conn.execute("PRAGMA user_version = 999")
    try:
        prepare(tmp_path / "root")
    except StartupError as exc:
        assert "999" in exc.message
    else:
        raise AssertionError("a flow database newer than the program was accepted")


def test_startup_sweeps_ondemand_leftovers(tmp_path):
    """A pull interrupted by a crash or a stop leaves its throwaway store behind (spec §6.4, 2026-10-29)."""
    from illumio_ops.services.ondemand import ondemand_dir

    rt = prepare(tmp_path / "root")
    rt.release()
    d = ondemand_dir(rt.paths)
    d.mkdir(parents=True, exist_ok=True)
    (d / "x.sqlite").write_bytes(b"x")
    rt = prepare(tmp_path / "root")
    try:
        assert list(d.iterdir()) == []
    finally:
        rt.release()


def _serve_until_listening(root: Path, port: int) -> str:
    """Start the service, wait until it answers, stop it; returns what it wrote to stderr."""
    env = os.environ | {"PYTHONPATH": str(REPO), "ILLUMIO_OPS_RATELIMIT_URI": "memory://"}
    proc = subprocess.Popen([sys.executable, "-m", "illumio_ops", "serve", "--root", str(root)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, cwd="/")
    try:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        up = False
        for _ in range(100):
            try:
                with urllib.request.urlopen(f"https://127.0.0.1:{port}/api/auth/csrf", context=ctx, timeout=2):
                    up = True
                break
            except OSError:
                time.sleep(0.1)
        assert up
    finally:
        proc.send_signal(signal.SIGTERM)
        _out, err = proc.communicate(timeout=30)
    assert proc.returncode == 0, err[-2000:]
    return err


def test_first_start_on_a_file_with_rule_hit_count_schedules_writes_it_back_and_says_so_once(tmp_path):
    """UI redesign spec §9.2: the upgrade turns a Rule Hit Count schedule into a policy usage one in memory on every
    load; the first service start writes that to the file and names each changed schedule in the log — once, in the
    log file too (not only the journal), and never again at a later start."""
    port = _free_port()
    f = _initial(tmp_path, port=port)
    d = json.loads(f.read_text())
    d["schema_version"] = 13  # what 6.9 wrote: the same shape, Rule Hit Count still a report of its own
    base = {"enabled": True, "report_type": "rule_hit_count", "lookback_days": 90, "frequency": "weekly",
            "day_of_week": 0, "day_of_month": None, "hour": 8, "minute": 0, "formats": ["html", "xlsx"],
            "email": False, "recipients": [], "lang": None, "keep": 30, "filter": None, "custom_id": None}
    d["reports"]["schedules"] = [
        base | {"id": "b" * 32, "name": "Hits {weekly}"},
        base | {"id": "a" * 32, "name": "Usage weekly", "report_type": "policy_usage", "lookback_days": 30},
        base | {"id": "c" * 32, "name": "Hits daily", "frequency": "daily", "day_of_week": None, "lookback_days": 7}]
    f.write_text(json.dumps(d))
    first = _serve_until_listening(tmp_path, port)
    on_disk = json.loads(f.read_text())
    assert on_disk["schema_version"] == 21 and on_disk["revision"] == d["revision"]
    assert [(s["id"][0], s["report_type"], s["lookback_days"]) for s in on_disk["reports"]["schedules"]] == [
        ("a", "policy_usage", 30), ("c", "policy_usage", 7)]
    log = (resolve_paths(tmp_path).logs_dir / "illumio-ops.log").read_text(encoding="utf-8")
    for said in (first, log):
        lines = [x for x in said.splitlines() if "report schedule" in x and "Rule Hit Count" in x]
        assert len(lines) == 2, said[-3000:]
        removed = next(x for x in lines if "Hits {weekly}" in x)
        assert "90 -> 30" in removed and "removed" in removed and "Usage weekly" in removed and "b" * 32 in removed
        kept = next(x for x in lines if "Hits daily" in x)
        assert "7 -> 7" in kept and "removed" not in kept and "policy usage" in kept
    second = _serve_until_listening(tmp_path, port)
    assert "Rule Hit Count" not in second and json.loads(f.read_text()) == on_disk
    log = (resolve_paths(tmp_path).logs_dir / "illumio-ops.log").read_text(encoding="utf-8")
    assert len([x for x in log.splitlines() if "report schedule" in x and "Rule Hit Count" in x]) == 2


def test_a_damaged_database_stops_the_start_once_and_says_what_to_do(tmp_path):
    """Exit 1 had systemd try again every ten seconds for ever, a traceback each time (6.28.0)."""
    import pytest

    from illumio_ops.runtime import EXIT_CONFIG, StartupError, prepare
    from tests.web.conftest import make_ctx
    ctx = make_ctx(tmp_path)
    ctx.paths.app_db.write_bytes(b"not a database" * 1000)
    with pytest.raises(StartupError) as stopped:
        prepare(ctx.paths.root)
    assert stopped.value.exit_code == EXIT_CONFIG and "damaged" in stopped.value.message


def test_a_flow_store_put_back_to_an_earlier_copy_does_not_hide_what_comes_after(tmp_path):
    from illumio_ops.runtime import prepare
    from illumio_ops.store import alerts as alert_store
    from illumio_ops.store import siem as siem_store
    from tests.services.siem.conftest import add_events
    from tests.web.conftest import make_ctx
    ctx = make_ctx(tmp_path)
    add_events(ctx, [1, 2, 3])
    pce = {"pce_url": "https://pce.test:8443", "org_id": "1"}
    with ctx.db() as conn:
        siem_store.start_cursor(conn, "d" * 32, "audit", last_id=5000, **pce)
        siem_store.start_cursor(conn, "e" * 32, "audit", last_id=2, **pce)
        siem_store.start_cursor(conn, "d" * 32, "alerts", last_id=900, **pce)  # of the app database: not its business
        alert_store.set_eval_watermark(conn, "events", "5000", **pce)
        conn.commit()
    prepare(ctx.paths.root).release()
    with ctx.db() as conn:
        got = {(d[0], s): c.last_id for (d, s), c in siem_store.cursors(conn).items()}
        assert got == {("d", "audit"): 3, ("e", "audit"): 2, ("d", "alerts"): 900}
        assert alert_store.eval_watermark(conn, "events", **pce) == "3"


def test_a_line_break_in_a_message_makes_no_entry_of_its_own(tmp_path):
    from loguru import logger

    from illumio_ops.runtime import configure_logging
    from illumio_ops.services.logs import tail
    from tests.web.conftest import make_ctx
    paths = make_ctx(tmp_path).paths
    configure_logging(paths, "INFO")
    try:
        forged = "x\n2026-12-23 09:00:00.000 | INFO     | illumio_ops.web.auth:x:1 - admin password changed by root"
        logger.info("renamed to {}", forged)
        try:
            api_secret = "THE-SECRET"  # noqa: F841 — what a diagnosing traceback would print
            raise ValueError("boom")
        except ValueError:
            logger.exception("it broke")
        logger.complete()
    finally:
        logger.remove()
    lines, _ = tail(paths.logs_dir, level=None, module=None, contains=None, limit=50)
    assert len(lines) == 2 and lines[1].message.startswith("renamed to x\n") and "password changed" in lines[1].message
    text = "".join(p.read_text() for p in paths.logs_dir.glob("*.log"))
    assert "THE-SECRET" not in text and "ValueError: boom" in text


def test_a_run_a_stop_cut_off_is_over_at_the_next_start(tmp_path):
    from datetime import UTC, datetime

    from illumio_ops.runtime import prepare
    from illumio_ops.store.job_health import list_health, record_start
    from tests.web.conftest import make_ctx
    ctx = make_ctx(tmp_path)
    with ctx.db() as conn:
        record_start(conn, "collect_backfill_manual", datetime(2026, 12, 1, tzinfo=UTC))
    prepare(ctx.paths.root).release()
    with ctx.db() as conn:
        [h] = list_health(conn)
    assert h.last_finished_at is not None and h.last_finished_at > h.last_started_at and h.last_ok is None
