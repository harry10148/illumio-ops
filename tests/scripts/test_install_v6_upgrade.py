"""install.sh over a prefix that already holds v6: the installed version is replaced in place, settings and data stay,
the previous version is kept for restore-previous.sh, and an older bundle never goes over a newer installation.
Without systemd, against a bundle whose interpreter is this test run's (pip is skipped)."""
import os
import re
import shlex
import shutil
import site
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from illumio_ops import __version__
from illumio_ops.store.db import _migrations
from illumio_ops.store.flowdb.db import MIGRATIONS_PACKAGE as FLOW_MIGRATIONS

REPO = Path(__file__).resolve().parents[2]
FLOW_LATEST = len(_migrations(FLOW_MIGRATIONS))


@pytest.fixture(scope="module")
def bundle(tmp_path_factory):
    b = tmp_path_factory.mktemp("bundle")
    for f in ("install.sh", "rollback.sh", "restore-previous.sh", "uninstall.sh", "backup.sh", "diagnostics.sh", "preflight.sh", "illumio-ops.service.in"):
        shutil.copy(REPO / "scripts" / f, b / f)
    (b / "requirements.lock").write_text("")
    (b / "wheels").mkdir()
    (b / "python" / "bin").mkdir(parents=True)
    py = b / "python" / "bin" / "python3"
    py.write_text(f'#!/bin/sh\nfor a in "$@"; do if [ "$a" = pip ]; then [ ! -e "$(dirname "$0")/../../FAIL_PIP" ]; exit $?; fi; done\n'
                  f'PYTHONPATH={shlex.quote(site.getusersitepackages())}:$PYTHONPATH exec {sys.executable} "$@"\n')
    py.chmod(0o755)
    shutil.copytree(REPO / "illumio_ops", b / "illumio_ops", ignore=shutil.ignore_patterns("__pycache__"))
    return b


def _run(*cmd, stdin=subprocess.DEVNULL):
    return subprocess.run([*map(str, cmd)], capture_output=True, text=True, timeout=300, check=False, stdin=stdin,
                          env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"})


def _install(bundle, *args):
    return _run("bash", bundle / "install.sh", "--no-systemd", *args)


def _set_version(prefix: Path, version: str) -> None:
    init = prefix / "illumio_ops" / "__init__.py"
    init.write_text(re.sub(r'__version__ = "[^"]+"', f'__version__ = "{version}"', init.read_text()))


def _version(prefix: Path) -> str:
    return re.search(r'__version__ = "([^"]+)"', (prefix / "illumio_ops" / "__init__.py").read_text())[1]


def _db(path: Path, version: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS marker (v TEXT)")
        conn.execute("INSERT INTO marker VALUES ('kept')")
        conn.execute(f"PRAGMA user_version = {version}")


def _tree(p: Path) -> list[tuple[str, bytes]]:
    return sorted((str(x.relative_to(p)), x.read_bytes() if x.is_file() else b"") for x in p.rglob("*")
                  if "__pycache__" not in x.parts)


@pytest.fixture
def v6(bundle, tmp_path):
    """A v6 installation one version behind the bundle, with flows already at this program's schema."""
    prefix = tmp_path / "opt" / "illumio-ops"
    r = _install(bundle, "--prefix", prefix)
    assert r.returncode == 0, r.stderr
    _set_version(prefix, "6.0.0")
    _db(prefix / "data" / "flows.sqlite", FLOW_LATEST)
    (prefix / "reports" / "kept.html").write_text("report")
    return prefix


def test_a_v6_prefix_is_upgraded_in_place(bundle, v6):
    settings = (v6 / "config" / "settings.json").read_bytes()
    r = _install(bundle, "--prefix", v6, "--accept-report")
    assert r.returncode == 0, r.stderr
    assert f"from 6.0.0 to {__version__}" in r.stdout
    assert _version(v6) == __version__
    assert _version(v6 / "previous") == "6.0.0" and (v6 / "previous" / "python" / "bin" / "python3").exists()
    assert (v6 / "config" / "settings.json").read_bytes() == settings
    assert (v6 / "reports" / "kept.html").read_text() == "report"
    assert (v6 / "restore-previous.sh").exists()
    assert not (v6 / "previous" / "data" / "flows.sqlite").exists()  # no schema change: nothing to go back to


def test_the_same_version_again_keeps_the_one_before_it(bundle, v6):
    """Installed again to put its files right, it became its own "previous": nothing was left to go back to (6.28.0)."""
    assert _install(bundle, "--prefix", v6, "--accept-report").returncode == 0
    (v6 / "illumio_ops" / "__main__.py").unlink()
    r = _install(bundle, "--prefix", v6, "--accept-report")
    assert r.returncode == 0, r.stderr
    assert (v6 / "illumio_ops" / "__main__.py").exists() and not (v6 / ".replaced").exists()
    assert _version(v6 / "previous") == "6.0.0"
    assert _run("bash", v6 / "restore-previous.sh").returncode == 0 and _version(v6) == "6.0.0"


def test_restore_previous_brings_the_old_version_and_settings_back(bundle, v6):
    settings = (v6 / "config" / "settings.json").read_bytes()
    _db(v6 / "data" / "flows.sqlite", FLOW_LATEST - 1)  # the bundle migrates flows at its first start
    assert _install(bundle, "--prefix", v6, "--accept-report").returncode == 0
    assert (v6 / "previous" / "data" / "flows.sqlite").exists()
    _db(v6 / "data" / "flows.sqlite", FLOW_LATEST)  # what the new version's first start does
    (v6 / "config" / "settings.json").write_text("{}")
    r = _run("bash", v6 / "restore-previous.sh")
    assert r.returncode == 0, r.stderr
    assert _version(v6) == "6.0.0"
    assert (v6 / "config" / "settings.json").read_bytes() == settings
    with sqlite3.connect(v6 / "data" / "flows.sqlite") as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == FLOW_LATEST - 1
    assert not (v6 / "previous").exists()
    assert _run("bash", v6 / "restore-previous.sh").returncode != 0  # once only


def test_an_older_bundle_is_not_installed_over_a_newer_installation(bundle, v6):
    _set_version(v6, "99.0.0")
    before = _tree(v6)
    r = _install(bundle, "--prefix", v6, "--accept-report")
    assert r.returncode != 0 and "newer than this bundle" in r.stderr
    assert _tree(v6) == before


def test_a_database_newer_than_the_bundle_is_refused(bundle, v6):
    _db(v6 / "data" / "flows.sqlite", FLOW_LATEST + 1)
    before = _tree(v6)
    r = _install(bundle, "--prefix", v6, "--accept-report")
    assert r.returncode != 0 and "newer than this program" in r.stderr
    assert _tree(v6) == before


def test_report_only_and_no_terminal_change_nothing(bundle, v6):
    before = _tree(v6)
    r = _install(bundle, "--prefix", v6, "--report-only")
    assert r.returncode == 0, r.stderr
    assert f"from 6.0.0 to {__version__}" in r.stdout
    r = _install(bundle, "--prefix", v6)
    assert r.returncode != 0 and "--accept-report" in r.stderr
    assert _tree(v6) == before


def test_the_program_without_settings_is_not_an_installation(bundle, tmp_path):
    (tmp_path / "illumio_ops").mkdir()
    r = _install(bundle, "--prefix", tmp_path, "--accept-report")
    assert r.returncode != 0 and "not a complete" in r.stderr


def _uninstall(prefix, *args):
    return _run("bash", prefix / "uninstall.sh", "--no-systemd", *args)


def test_uninstall_keeps_settings_and_data_and_a_reinstall_uses_them(bundle, v6):
    """Parity audit 2026-11-06 A5: 5.x shipped uninstall.sh (spec §6.2 keeps it); v6 had none."""
    settings = (v6 / "config" / "settings.json").read_bytes()
    r = _uninstall(v6)
    assert r.returncode != 0 and "--yes" in r.stderr  # asks first; no terminal here
    r = _uninstall(v6, "--yes")
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in v6.iterdir()) == ["config", "data", "reports"]
    r = _run("bash", bundle / "preflight.sh", "--prefix", v6)  # .135 2026-11-08: it called the kept state partial
    prefix_line = r.stdout.splitlines()[1]  # the test bundle has no wheels: only what install.sh would do is checked
    assert prefix_line.startswith("  PASS") and "settings and data uninstall.sh kept" in prefix_line, r.stdout
    r = _install(bundle, "--prefix", v6)
    assert r.returncode == 0, r.stderr
    assert "kept" in r.stdout and _version(v6) == __version__
    assert (v6 / "config" / "settings.json").read_bytes() == settings  # not a new default sign-in
    assert (v6 / "reports" / "kept.html").exists() and (v6 / "uninstall.sh").exists()


def test_uninstall_purge_removes_everything(v6):
    assert _uninstall(v6, "--purge", "--yes").returncode == 0
    assert not v6.exists()


def test_uninstall_refuses_a_directory_that_is_not_v6(bundle, tmp_path):
    (tmp_path / "keep.txt").write_text("x")
    r = _run("bash", bundle / "uninstall.sh", "backup.sh", "--no-systemd", "--yes", "--prefix", tmp_path)
    assert r.returncode != 0 and (tmp_path / "keep.txt").exists()


def test_a_reinstall_refuses_settings_from_a_newer_version(bundle, v6):
    _uninstall(v6, "--yes")
    _db(v6 / "data" / "flows.sqlite", FLOW_LATEST + 1)
    r = _install(bundle, "--prefix", v6)
    assert r.returncode != 0 and "newer than this program" in r.stderr
    assert not (v6 / "illumio_ops").exists()


def test_preflight_says_what_install_would_do(bundle, v6, tmp_path):
    r = _run("bash", bundle / "preflight.sh", "--prefix", tmp_path / "free")
    assert "fresh installation" in r.stdout
    r = _run("bash", bundle / "preflight.sh", "--prefix", v6)
    assert f"holds v6 6.0.0: install.sh upgrades it to {__version__}" in r.stdout
    _set_version(v6, "99.0.0")
    r = _run("bash", bundle / "preflight.sh", "--prefix", v6)
    assert r.returncode == 1 and "FAIL" in r.stdout and "newer than this bundle" in r.stdout


def test_a_repair_that_fails_puts_the_program_files_back(bundle, v6):
    assert _install(bundle, "--prefix", v6, "--accept-report").returncode == 0
    before = _tree(v6 / "illumio_ops")
    (v6 / "FAIL_PIP").touch()
    r = _install(bundle, "--prefix", v6, "--accept-report")
    assert r.returncode != 0 and "as they were" in r.stderr
    assert _tree(v6 / "illumio_ops") == before and (v6 / "python" / "bin" / "python3").exists()
    assert not (v6 / ".replaced").exists() and _version(v6 / "previous") == "6.0.0"
