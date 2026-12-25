"""The support file must still work on an installation that will not start."""

import io
import json
import shutil
import subprocess
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

import pytest

from illumio_ops.paths import InstallPaths
from illumio_ops.services import diagnostics, operator_log
from illumio_ops.services.diagnostic_mask import Mask
from tests.web.conftest import make_ctx

NOW = datetime(2026, 12, 25, tzinfo=UTC)
SECRET = 'never"send/this+key'
REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def ctx(tmp_path):
    ctx = make_ctx(tmp_path)
    ctx.settings.update(1, lambda d: d["pce"].update(url="https://control.example:8443", api_secret=SECRET))
    with ctx.flows().connect() as conn:
        conn.execute(
            "INSERT INTO workloads(href,hostname,managed,fetched_at) VALUES ('/1','east.example',1,?)",
            (NOW.isoformat(),),
        )
    return ctx


def unpack(blob):
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        return {name: archive.read(name).decode() for name in archive.namelist()}


def test_mask():
    mask = Mask([], {"control.example", "host-1"}, {"db", "a", "east", "eastern", "east coast"}, False)
    assert mask.text("db a database a1 eastern east coast east") == "db a database a1 name-1 name-2 name-3"
    assert mask.data(["db", "a", "db"]) == ["name-4", "name-5", "name-4"]
    assert mask.text("https://me:pw@CONTROL.example:8443/path?a=x control.example host-1") == (
        "https://host-1:8443/path host-1 host-2"
    )
    assert mask.text("10.0.0.1:443 10.0.0.1/24 8.8.8.8 [fd00::1]:80 fd00::1/64 ::1 127.0.0.1") == (
        "ip-1.private:443 ip-1.private/24 ip-2.public [ip-3.private]:80 ip-3.private/64 ::1 127.0.0.1"
    )
    assert mask.text("a@control.example a@control.example") == "mail-1 mail-1"
    # a host nothing here knows: the PCE from before a switch, still in the log
    assert mask.text("GET https://old-pce.example:8443/api failed; http://localhost:5001/ http://10.0.0.1/x") == (
        "GET https://host-3:8443/api failed; http://localhost:5001/ http://ip-1.private/x"
    )


@pytest.mark.parametrize("keep", [True, False])
def test_contents(ctx, keep):
    operator_log.record(ctx, "auth.login", actor="privateuser")
    with ctx.db() as conn:
        conn.execute(
            "INSERT INTO channel_state(channel,consecutive_failures,last_error) VALUES ('smtp',1,?)", (SECRET,)
        )
    line = "CONTROL.example privateuser east.example 10.0.0.1 https://me:pw@control.example/path?token=hide"
    (ctx.paths.logs_dir / "illumio-ops.log").write_text(line + " " + SECRET)
    files = unpack(diagnostics.build(ctx.paths, keep_names=keep, now=NOW, extra={"journal.txt": line.encode()}))
    for name, content in files.items():
        if name.endswith(".json"):
            assert "error" not in json.loads(content), (name, content)
        assert SECRET not in content and json.dumps(SECRET)[1:-1] not in content
    log = files["logs/illumio-ops.log"]
    assert log.startswith(files["journal.txt"])
    assert "me:pw" not in log and "hide" not in log
    for value in ("east.example", "10.0.0.1", "privateuser", "control.example"):
        assert (value in log.lower()) == keep
    assert json.loads(files["operator-log.json"])[0]["actor"] in log
    assert json.loads(files["settings.json"])["pce"]["url"].split(":8443")[0][8:] in log
    assert json.loads(files["alerts.json"])["channels"][0]["last_error"] == "********"
    assert json.loads(files["system.json"])["flow"]["max_rowid"]["workloads"] == 1


@pytest.mark.parametrize("secret", [SECRET, quote(SECRET, safe=""), json.dumps(SECRET)[1:-1]])
def test_final_check(ctx, monkeypatch, secret):
    monkeypatch.setattr(Mask, "text", lambda self, value: value)
    with pytest.raises(ValueError) as problem:
        diagnostics.build(ctx, keep_names=True, now=NOW, extra={"journal.txt": secret.encode()})
    assert str(problem.value) == "journal.txt"


def test_hosts_of_an_earlier_time_are_masked_in_the_log(ctx):
    """A SIEM destination since removed, a PCE from before a switch: nothing in the settings names them any more."""
    operator_log.record(ctx, "siem.settings", actor="admin", changes=[
        operator_log.Change(field="siem.destinations.a", before={"name": "Acme-SOC", "host": "oldsiem", "port": 514}),
        operator_log.Change(field="pce.url", before="https://oldpce:8443", after="https://control.example:8443")])
    lines = [
        "WARNING  | illumio_ops.services.siem.dispatch:_run_source:377 - SIEM destination Acme-SOC (audit): send failed: oldsiem refused, oldpce too",
        "HTTPSConnectionPool(host='hec.corp.example', port=8088): Max retries exceeded (Caused by NewConnectionError)",
        "syslog.corp.example:6514 timed out; Syslog.Corp.example again; see /opt/illumio-ops/logs/illumio-ops.log",
        ("urllib3.exceptions.MaxRetryError requests.exceptions.ConnectionError settings.json user.login agent.tampering 6.30.0 "
         "request.authentication_failed alerts.channels.smtp.host collection.retention.flow_days illumio_ops.x.not_loaded"),
    ]
    (ctx.paths.logs_dir / "illumio-ops.log").write_text("\n".join(lines))
    first, second, third, fourth = unpack(diagnostics.build(ctx, keep_names=False, now=NOW))["logs/illumio-ops.log"].splitlines()
    assert "oldsiem" not in first and "oldpce" not in first and "Acme" not in first and "illumio_ops.services.siem.dispatch:_run_source:377" in first
    assert "corp" not in (second + third).lower() and "port=8088" in second
    token = third.split(":6514")[0]
    assert token.startswith("host-") and f"{token} again" in third and third.endswith("/opt/illumio-ops/logs/illumio-ops.log")
    assert fourth == lines[3]  # the product's own dotted words stay readable


@pytest.mark.parametrize("host", ["email.corp.example", "email.local", "user.example", "backup.zip", "node.py", "requests.lan",
                                  "db_1.corp.example", "shop.xn--p1ai", "alerts.corp.example"])
@pytest.mark.parametrize("line", ["no answer from {}.", "asked {} (twice)", "{}(2) and {}: refused", "{}. is the root"])
def test_a_host_is_masked_whatever_word_it_begins_with_and_whatever_follows(host, line):
    said = Mask([], set(), set(), False).text(line.replace("{}", host))
    assert host.split(".")[0] not in said and "host-1" in said


def test_a_name_beside_a_hyphen_is_still_that_name():
    mask = Mask([], {"web01"}, {"alice"}, False)
    assert mask.text("see web01.log and app.sqlite") == "see host-1.log and app.sqlite"
    assert mask.text("web01-backup of alice-admin; illumio-ops in /opt/illumio-ops") == (
        "host-1-backup of name-1-admin; illumio-ops in /opt/illumio-ops")


@pytest.mark.parametrize(("text", "said"), [
    ("acme-dc01.corp.example down", "host-1 down"),                      # a name known by its first part only
    ("illumio-ops.corp.example", "host-1"), ("https://illumio-ops.corp.example:5001/x", "https://host-1:5001/x"),
    ("illumio-ops-prod.corp.example", "host-1"), ("host='illumio-ops-prod'", "host='host-1'"),
    ("/var/log/remote/web01.corp.example/syslog", "/var/log/remote/host-1/syslog"),
    ('File "/opt/illumio-ops/illumio_ops/services/siem/dispatch.py", line 3', 'File "/opt/illumio-ops/illumio_ops/services/siem/dispatch.py", line 3'),
    ("illumio-ops.service and illumio-ops.log of illumio", "illumio-ops.service and illumio-ops.log of name-1"),
    ("acme alone, acme.", "name-1 alone, name-1."),
    ("rule acme.example Taipei payroll fired", "rule name-1 fired"),     # a typed name that begins like a host
])
def test_the_longest_name_is_replaced_whole(text, said):
    assert Mask([], set(), {"acme", "illumio", "acme.example Taipei payroll"}, False).text(text) == said


def test_one_entry_that_cannot_be_read_does_not_hide_the_hosts_of_the_others(ctx):
    for before in ("https://[broken", "https://oldpce:8443"):
        operator_log.record(ctx, "pce.update", actor="admin", changes=[operator_log.Change(field="pce.url", before=before)])
    with ctx.db() as conn:
        conn.execute("INSERT INTO operator_log (at, actor, channel, action, outcome, changes_json) VALUES ('2026', 'a', 'web', 'x', 'done', 'not json')")
    (ctx.paths.logs_dir / "illumio-ops.log").write_text("oldpce again\n")
    assert "oldpce" not in unpack(diagnostics.build(ctx, keep_names=False, now=NOW))["logs/illumio-ops.log"]


def test_the_readme_says_when_the_names_could_not_be_known(ctx):
    whole = unpack(diagnostics.build(ctx.paths, keep_names=False, now=NOW))["README.txt"]
    ctx.flowdb.close()
    for suffix in ("-wal", "-shm"):  # it could still be read from its log
        Path(f"{ctx.paths.flows_db}{suffix}").unlink(missing_ok=True)
    ctx.paths.flows_db.write_bytes(b"broken")
    broken = unpack(diagnostics.build(ctx.paths, keep_names=False, now=NOW))["README.txt"]
    assert "look through them" in broken and "look through them" not in whole


def test_the_readme_says_so_for_every_place_that_holds_names(ctx):
    with ctx.db() as conn:
        conn.execute("DROP TABLE custom_reports")
    assert "look through them" in unpack(diagnostics.build(ctx.paths, keep_names=False, now=NOW))["README.txt"]
    assert "look through them" not in unpack(diagnostics.build(ctx.paths, keep_names=True, now=NOW))["README.txt"]


@pytest.mark.parametrize("password", ["admin", "collection", "last_error"])
def test_a_password_that_is_a_word_of_the_files_own_does_not_stop_them(ctx, password):
    """It is taken out of every value; the names of the fields are the product's. Checked with them, a customer whose
    password was one of those words could never have exported anything."""
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["pce"].update(api_secret=password))
    (ctx.paths.logs_dir / "illumio-ops.log").write_text(f"signed in with {password}\n")
    files = unpack(diagnostics.build(ctx, keep_names=False, now=NOW))
    assert files["logs/illumio-ops.log"] == "signed in with ********\n"


@pytest.mark.parametrize("damaged", [False, True])
def test_broken_installation(tmp_path, damaged):
    paths = InstallPaths(tmp_path)
    paths.ensure_dirs()
    paths.settings_file.write_text('{"api_secret": "hide-me",')
    if damaged:
        for path in (paths.app_db, paths.flows_db):
            path.write_bytes(b"broken database")
    files = unpack(diagnostics.build(paths, keep_names=False, now=NOW, extra={"journal.txt": b"hide-me"}))
    for name in ("settings", "jobs", "operator-log", "alerts", "siem", "collection", "reports"):
        assert json.loads(files[name + ".json"])["error"]
    assert "version" in json.loads(files["system.json"])
    assert "look through them" in files["README.txt"]  # of settings cut short only a part can be known
    assert files["journal.txt"] == "********"
    assert paths.app_db.exists() == paths.flows_db.exists() == damaged


def test_log_limit(ctx, monkeypatch):
    monkeypatch.setattr(diagnostics, "LOG_LIMIT", 15)
    (ctx.paths.logs_dir / "illumio-ops.log").write_text("latest\n")
    (ctx.paths.logs_dir / "illumio-ops.1.log").write_text("too old\nolder\n")
    files = unpack(diagnostics.build(ctx, keep_names=False, now=NOW))
    assert files["logs/illumio-ops.1.log"] == "older\n"
    assert "5 MB" in files["README.txt"]


def test_cli_and_wrapper(ctx, tmp_path):
    root = ctx.paths.root
    run = subprocess.run(
        [sys.executable, "-m", "illumio_ops.services.diagnostics", "--root", root, "--systemd"],
        input=b"ActiveState=active\0private@east.example",
        capture_output=True,
        check=True,
    )
    assert unpack(run.stdout)["journal.txt"] == "mail-1"
    (root / "python/bin").mkdir(parents=True)
    (root / "python/bin/python3").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    (root / "python/bin/python3").chmod(0o755)
    (root / "illumio_ops").symlink_to(REPO / "illumio_ops")
    shutil.copy(REPO / "scripts/diagnostics.sh", root)
    run = subprocess.run(
        ["bash", root / "diagnostics.sh", "--to", tmp_path, "--keep-names"], capture_output=True, check=True
    )
    [out] = tmp_path.glob("illumio-ops-diagnostics-*.zip")
    assert out.stat().st_mode & 0o777 == 0o600
    assert str(out).encode() in run.stdout
    assert "control.example" in unpack(out.read_bytes())["settings.json"]


@pytest.mark.parametrize(("reader", "section"), [
    ("_system", "system"), ("collection_status", "collection"), ("_jobs", "jobs"), ("_alerts", "alerts"),
    ("_siem", "siem"), ("redact", "settings"), ("_logs", "logs/error"),
])
def test_one_failure(ctx, monkeypatch, reader, section):
    def broken(*args, **kwargs):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(diagnostics, reader, broken)
    files = unpack(diagnostics.build(ctx, keep_names=False, now=NOW))
    assert json.loads(files[section + ".json"]) == {"error": "RuntimeError"}
    assert json.loads(files["reports.json"]) == []
    assert json.loads(files["operator-log.json"]) == []
    assert SECRET not in "".join(files.values())


@pytest.mark.parametrize("table", ["reports", "operator_log"])
def test_one_missing_table(ctx, table):
    with ctx.db() as conn:
        conn.execute(f"DROP TABLE {table}")
    files = unpack(diagnostics.build(ctx, keep_names=False, now=NOW))
    assert json.loads(files[table.replace("_", "-") + ".json"])["error"]
    assert "rules" in json.loads(files["alerts.json"])


@pytest.mark.parametrize("keep", [True, False])
def test_list_and_webhook_secrets(keep):
    mask = Mask({"webhook": {"url": "https://notify.example/hook-secret"},
                 "destinations": [{"hec_token": "hec-secret"}]}, set(), set(), keep)
    assert mask.text("https://notify.example/hook-secret hec-secret") == "******** ********"
    assert ("notify.example" in mask.text("notify.example")) == keep
