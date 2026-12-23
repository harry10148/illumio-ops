"""A backup holds what cannot be collected again, reads back whole, and a restore changes everything or nothing (6.29.0)."""
import io
import json
import os
import shlex
import shutil
import site
import sqlite3
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from illumio_ops import backup
from illumio_ops.runtime import acquire_service_lock
from illumio_ops.services import operator_log
from illumio_ops.store import alerts as alert_store
from illumio_ops.store import operator_log as store
from illumio_ops.store import siem as siem_store
from tests.web.conftest import make_ctx

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def ctx(tmp_path):
    c = make_ctx(tmp_path)
    with c.flows().connect():
        pass
    (c.paths.reports_dir / "7").mkdir()
    (c.paths.reports_dir / "7" / "report.html").write_text("seven")
    (c.paths.tls_dir / "self_signed.pem").write_text("cert")
    (c.paths.archive_dir / "2026-12-01.jsonl.gz").write_bytes(b"day")
    operator_log.record(c, "auth.login", actor="before")
    return c


def make(ctx, **kw):
    out = io.BytesIO()
    backup.create(ctx.paths, out, **{"with_flows": False, **kw})
    return out.getvalue()


def actors(ctx):
    with ctx.db() as conn:
        return [r["actor"] for r in store.after(conn, 0, 100)]


def tree(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*"))
            if p.is_file() and not p.name.endswith(("-shm", "-wal", ".lock"))}


def names(data):
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        return tar.getnames()


def test_what_is_in_it(ctx):
    assert names(make(ctx)) == ["manifest.json", "config/settings.json", "data/app.sqlite", "config/tls/self_signed.pem",
                                "reports/7/report.html", "SHA256SUMS"]
    assert set(names(make(ctx, with_flows=True))) >= {"data/flows.sqlite", "data/archive/2026-12-01.jsonl.gz"}
    assert not list(ctx.paths.data_dir.glob(".backup-*"))


def test_there_and_back(ctx):
    data = make(ctx)
    settings = ctx.paths.settings_file.read_bytes()
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["web"].update(username="other"))
    operator_log.record(ctx, "auth.login", actor="after")
    (ctx.paths.reports_dir / "8").mkdir()
    (ctx.paths.reports_dir / "8" / "report.html").write_text("eight")
    flows = ctx.paths.flows_db.stat().st_ino
    backup.restore(ctx.paths, io.BytesIO(data), "S")
    assert ctx.paths.settings_file.read_bytes() == settings
    assert actors(ctx) == ["before"]
    assert sorted(p.name for p in ctx.paths.reports_dir.iterdir()) == [".before-restore-S", "7"]
    assert (ctx.paths.reports_dir / ".before-restore-S" / "8" / "report.html").read_text() == "eight"
    assert ctx.paths.flows_db.stat().st_ino == flows  # not in the backup: left as it is
    assert json.loads((ctx.paths.config_dir / "settings.json.before-restore-S").read_text())["web"]["username"] == "other"
    assert not [p for p in ctx.paths.root.rglob(".restore-*")]
    assert oct(ctx.paths.settings_file.stat().st_mode)[-3:] == "600"


def _progress(ctx, cursor, mark, alert_id):
    s = ctx.settings.current().pce
    with ctx.db() as conn:
        siem_store.start_cursor(conn, "d" * 32, "audit", pce_url=s.url, org_id=s.org_id, last_id=cursor)
        siem_store.start_cursor(conn, "d" * 32, "alerts", pce_url=s.url, org_id=s.org_id, last_id=cursor)
        alert_store.set_eval_watermark(conn, "events", mark, pce_url=s.url, org_id=s.org_id)
        alert_store.raise_id_floor(conn, alert_id)


@pytest.mark.parametrize("with_flows", [False, True])
def test_what_was_sent_since_is_not_sent_again(ctx, with_flows, monkeypatch, capsys):
    _progress(ctx, 10, "10", 5)
    data = make(ctx, with_flows=with_flows)
    _progress(ctx, 90, "90", 50)

    class Stdin:
        buffer = io.BytesIO(data)
    monkeypatch.setattr(sys, "stdin", Stdin)
    assert backup.main(["restore", "--root", str(ctx.paths.root)]) == 0
    assert "may be sent again" not in capsys.readouterr().err
    with ctx.db() as conn:
        at = {source: c.last_id for (_, source), c in siem_store.cursors(conn).items()}
        s = ctx.settings.current().pce
        mark = alert_store.eval_watermark(conn, "events", pce_url=s.url, org_id=s.org_id)
        floor = alert_store.last_id_given(conn)
    # the flow store stayed: on from there. It was put back too: from its own place then. The alerts are the backup's.
    assert (at, mark, floor) == (({"audit": 10, "alerts": 10}, "10", 50) if with_flows else ({"audit": 90, "alerts": 10}, "90", 50))


def test_a_restore_over_a_damaged_database_is_a_restore(ctx, monkeypatch, capsys):
    data = make(ctx)
    for p in ctx.paths.data_dir.glob("app.sqlite*"):
        p.unlink()
    ctx.paths.app_db.write_bytes(b"not a database, long enough to be read as one" * 100)

    class Stdin:
        buffer = io.BytesIO(data)
    monkeypatch.setattr(sys, "stdin", Stdin)
    assert backup.main(["restore", "--root", str(ctx.paths.root)]) == 0
    assert "may be sent again" in capsys.readouterr().err
    assert actors(ctx)[0] == "before"


def test_onto_an_empty_installation(ctx, tmp_path):
    data = make(ctx, with_flows=True)
    fresh = make_ctx(tmp_path / "new")
    backup.restore(fresh.paths, io.BytesIO(data), "S")
    assert actors(fresh) == ["before"] and (fresh.paths.archive_dir / "2026-12-01.jsonl.gz").read_bytes() == b"day"


def _rebuilt(data, change):
    """The backup with its members as change({name: bytes}) leaves them."""
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        members = {m.name: tar.extractfile(m).read() for m in tar}
    members = change(members) or members
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, content in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return out.getvalue()


def _other_settings(m):
    m["config/settings.json"] = m["config/settings.json"].replace(b"illumio", b"mallory")


def _newer(m):
    d = json.loads(m["manifest.json"])
    d["schemas"]["data/app.sqlite"] += 100
    m["manifest.json"] = json.dumps(d).encode()


@pytest.mark.parametrize("spoil,said", [
    (lambda b: b[:len(b) // 2], "cannot be read to its end"),
    (lambda b: b"not a backup", "cannot be read to its end"),
    (lambda b: _rebuilt(b, _other_settings), "config/settings.json is not what was saved"),
    (lambda b: _rebuilt(b, lambda m: {k: v for k, v in m.items() if k != "SHA256SUMS"}), "list of files is missing"),
    (lambda b: _rebuilt(b, lambda m: {"manifest.json": m["manifest.json"], "reports/../../evil": b"x", **m}), "evil"),
    (lambda b: _rebuilt(b, lambda m: {"manifest.json": m["manifest.json"], "/etc/evil": b"x", **m}), "evil"),
    (lambda b: _rebuilt(b, lambda m: {"manifest.json": m["manifest.json"], "illumio_ops/web/app.py": b"x", **m}), "app.py"),
    (lambda b: _rebuilt(b, _newer), "newer than this one"),
    (lambda b: _rebuilt(b, lambda m: {**m, "manifest.json": b'{"product": "illumio-ops", "format": 1}'}), "can read"),
])
def test_what_is_not_whole_or_not_ours_changes_nothing(ctx, spoil, said):
    data = spoil(make(ctx))
    was = tree(ctx.paths.root)
    with pytest.raises(backup.BackupError, match=said):
        backup.check(io.BytesIO(data))
    with pytest.raises(backup.BackupError, match=said):
        backup.restore(ctx.paths, io.BytesIO(data), "S")
    assert tree(ctx.paths.root) == was


def test_a_link_is_refused(ctx):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        info = tarfile.TarInfo("config/tls/x")
        info.type, info.linkname = tarfile.SYMTYPE, "/etc/shadow"
        tar.addfile(info)
    with pytest.raises(backup.BackupError):
        backup.restore(ctx.paths, io.BytesIO(out.getvalue()), "S")


def test_a_failure_half_way_puts_everything_back(ctx, monkeypatch):
    data = make(ctx)
    was = tree(ctx.paths.root)
    real, n = Path.rename, []

    def rename(self, to):
        n.append(to)
        if len(n) == 6:
            raise OSError(28, "No space left on device")
        return real(self, to)
    monkeypatch.setattr(Path, "rename", rename)
    with pytest.raises(backup.BackupError, match="everything is as it was"):
        backup.restore(ctx.paths, io.BytesIO(data), "S")
    monkeypatch.undo()
    left = tree(ctx.paths.root)
    assert left == was


def test_a_damaged_database_makes_no_backup(ctx):
    with sqlite3.connect(ctx.paths.app_db) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        size = conn.execute("PRAGMA page_size").fetchone()[0]
    raw = bytearray(ctx.paths.app_db.read_bytes())
    raw[size * 3:size * 12] = b"\xff" * (size * 9)
    ctx.paths.app_db.write_bytes(raw)
    with pytest.raises((backup.BackupError, sqlite3.DatabaseError)):
        make(ctx)


# ── the script ──

@pytest.fixture
def script(ctx):
    root = ctx.paths.root
    shutil.copy(REPO / "scripts" / "backup.sh", root / "backup.sh")
    (root / "illumio_ops").symlink_to(REPO / "illumio_ops")
    (root / "python" / "bin").mkdir(parents=True)
    py = root / "python" / "bin" / "python3"
    py.write_text(f'#!/bin/sh\nPYTHONPATH={shlex.quote(site.getusersitepackages())}:$PYTHONPATH exec {sys.executable} "$@"\n')
    py.chmod(0o755)

    def run(*args):
        return subprocess.run(["bash", str(root / "backup.sh"), *map(str, args)], capture_output=True, text=True, timeout=120,
                              check=False, stdin=subprocess.DEVNULL, cwd=root.parent,
                              env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"})
    return run


def test_the_script_from_end_to_end(ctx, script, tmp_path):
    to = tmp_path / "kept"
    to.mkdir()
    for old in ("20250101T000000Z", "20250102T000000Z"):
        (to / f"illumio-ops-{os.uname().nodename.split('.')[0]}-{old}.tar.gz").write_text("old")
    (to / "somebody-else.tar.gz").write_text("x")
    r = script("create", "--to", "kept", "--keep", 2)  # a path from where it is run
    assert r.returncode == 0, r.stderr
    kept = sorted(p.name for p in to.iterdir())
    assert len(kept) == 3 and "somebody-else.tar.gz" in kept and not any("20250101" in k for k in kept)
    made = to / next(k for k in reversed(kept) if k.startswith("illumio-ops"))
    assert oct(made.stat().st_mode)[-3:] == "600"
    assert script("check", made).returncode == 0
    r = script("restore", made)
    assert r.returncode != 0 and "--yes" in r.stderr
    lock = acquire_service_lock(ctx.paths)
    r = script("restore", made, "--yes")
    assert r.returncode != 0 and "already running" in r.stderr
    os.close(lock)
    r = script("restore", made, "--yes")
    assert r.returncode == 0, r.stderr
    with ctx.db() as conn:
        assert [r["action"] for r in store.after(conn, 0, 100)] == ["auth.login", "backup.restore"]


def test_a_backup_that_fails_leaves_no_file(ctx, script, tmp_path):
    ctx.paths.settings_file.write_text("{")
    r = script("create", "--to", tmp_path / "kept")
    assert r.returncode != 0 and list((tmp_path / "kept").iterdir()) == []
