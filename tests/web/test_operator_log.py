"""The operator log: every state-changing operation leaves an entry, none holds a secret, none can be removed (6.28.0)."""
import json
from datetime import UTC, datetime, timedelta

import pytest

from illumio_ops.domain.values import Language
from illumio_ops.i18n import dictionary
from illumio_ops.services import operator_log
from illumio_ops.store import operator_log as store
from illumio_ops.web.contract import REGISTRY
from tests.web.conftest import ADMIN_PASSWORD, LOCAL, login


@pytest.fixture(autouse=True)
def _fresh_budget(monkeypatch):
    monkeypatch.setattr(operator_log, "_strangers", operator_log._Strangers())


def entries(ctx, action=None):
    with ctx.db() as conn:
        rows = store.after(conn, 0, 1000)
    return [e for e in map(operator_log.entry_of, rows) if action in (None, e.action)]


def put(client, path, body, token, method="put"):
    return getattr(client, method)(path, json=body, headers={"X-CSRFToken": token}, environ_overrides=LOCAL)


def token_of(resp):
    return resp.get_json()["data"]["csrf_token"]


# ── nothing is left out ──

def test_every_operation_that_changes_something_is_classified():
    """A new operation has to be put in one of the three lists: recorded with what of its request, recorded with the
    settings it changed, or only a read."""
    known = {*operator_log.READS, *operator_log.DETAILS, *operator_log.SETTINGS_OPS}
    changing = {o.op_id for o in REGISTRY.values() if o.method != "GET"}
    assert changing - known == set() and known - changing == set()
    assert not operator_log.READS & {*operator_log.DETAILS, *operator_log.SETTINGS_OPS}


def test_every_action_has_a_name_in_both_languages_and_a_group():
    recorded = {*operator_log.DETAILS, *operator_log.SETTINGS_OPS, *operator_log.SHELL_ACTIONS, *operator_log.SERVICE_ACTIONS,
                *operator_log.DOWNLOADS.values()}
    assert set(operator_log.actions()) == recorded
    for lang in Language:
        assert [a for a in operator_log.actions() if operator_log.action_key(a) not in dictionary(lang)] == []
    grouped = {p for parts in operator_log.GROUPS.values() for p in parts}
    assert {a.split(".", 1)[0] for a in operator_log.actions()} == grouped


def test_nothing_but_the_retention_deletes_an_entry():
    ops = [o for o in REGISTRY.values() if "operations" in o.path]
    assert [(o.op_id, o.method) for o in ops] == [("system.operations.list", "GET")]


# ── signing in and out ──

def test_sign_ins_and_their_failures_are_recorded(client, ctx):
    client.post("/api/auth/login", json={"username": "illumio", "password": "wrong"}, environ_overrides=LOCAL)
    client.post("/api/auth/login", json={"username": "My-Pa55word", "password": "x"}, environ_overrides=LOCAL)
    r = client.post("/api/auth/login", json={"username": "illumio", "password": ADMIN_PASSWORD}, environ_overrides=LOCAL)
    put(client, "/api/auth/logout", {}, token_of(r), "post")
    got = [(e.action, e.actor, e.outcome, e.reason, e.source_ip) for e in entries(ctx)]
    assert got == [("auth.login", "illumio", "refused", "invalid_credentials", "127.0.0.1"),
                   ("auth.login", "?", "refused", "invalid_credentials", "127.0.0.1"),  # a password typed as the name
                   ("auth.login", "illumio", "done", None, "127.0.0.1"),
                   ("auth.logout", "illumio", "done", None, "127.0.0.1")]
    assert "My-Pa55word" not in json.dumps([e.model_dump(mode="json") for e in entries(ctx)])


def test_a_sign_in_refused_for_too_many_tries_is_recorded(client, ctx):
    for _ in range(7):
        client.post("/api/auth/login", json={"username": "illumio", "password": "wrong"}, environ_overrides=LOCAL)
    assert [e.reason for e in entries(ctx)][-1] == "rate_limited"


def test_strangers_cannot_fill_the_log_nor_hide_one_another(ctx):
    """One address that hammers the sign-in must not use up what another one's attempts are recorded with."""
    for i in range(500):  # an IPv6 user changing address within its own network
        operator_log.record(ctx, "auth.login", actor="?", source_ip=f"2001:db8:1:2::{i:x}", outcome="refused", stranger=True)
    operator_log.record(ctx, "auth.login", actor="?", source_ip="10.0.0.9", outcome="refused", stranger=True)
    for i in range(20):  # IPv4 clients of a listener on both families: one by one, not all as one network
        operator_log.record(ctx, "auth.login", actor="?", source_ip=f"::ffff:10.9.0.{i}", outcome="refused", stranger=True)
    assert sum((e.source_ip or "").startswith("::ffff:") for e in entries(ctx)) == 20
    assert len(entries(ctx)) == operator_log.STRANGERS_PER_ADDRESS + 21
    operator_log.say_suppressed(ctx)
    operator_log.say_suppressed(ctx)  # once
    [e] = entries(ctx, "auth.flood")
    assert {c.field: c.after for c in e.changes} == {"attempts": 494, "addresses": 1, "most_from": ["2001:db8:1:2::/64 (494)"]}


@pytest.mark.parametrize("body", ["[1, 2]", '"x"', "7", "{", ""])
def test_a_sign_in_that_makes_no_sense_is_recorded_and_answered(client, ctx, body):
    r = client.post("/api/auth/login", data=body, content_type="application/json", environ_overrides=LOCAL)
    assert r.status_code == 400
    [e] = entries(ctx)
    assert (e.action, e.actor, e.outcome) == ("auth.login", "?", "refused")


def test_an_entry_that_cannot_be_made_does_not_lose_the_answer(client, ctx, monkeypatch):
    def boom(*a, **kw):
        raise ValueError("x")
    monkeypatch.setattr(operator_log, "record", boom)
    assert login(client).status_code == 200


def test_every_way_a_file_leaves_is_recorded(app):
    """An endpoint outside the API answers with a file or with the console itself."""
    from illumio_ops.web.contract import op_id_for_endpoint
    files = {r.endpoint for r in app.url_map.iter_rules() if op_id_for_endpoint(r.endpoint) is None} - {"spa", "static"}
    assert files == set(operator_log.DOWNLOADS)


def test_a_request_without_a_session_leaves_nothing(client, ctx):
    client.post("/api/siem/dlq/purge", json={}, environ_overrides=LOCAL)
    assert entries(ctx) == []


# ── what changed ──

def test_a_settings_change_says_what_it_was_and_what_it_is(client, ctx):
    token = token_of(login(client))
    rev = ctx.settings.current().revision
    view = client.get("/api/system/channels", environ_overrides=LOCAL).get_json()["data"]
    ch = view["channels"]
    ch["smtp"].update(enabled=True, host="mail.example", sender="ops@example.com", recipients=["a@example.com"], username="u",
                      password="SMTP-SECRET")
    ch["webhook"].update(enabled=True, url="https://hook.example/PATH-SECRET")
    assert put(client, "/api/system/channels", {"revision": rev, "channels": ch}, token).status_code == 200
    [e] = entries(ctx, "system.channels.update")
    said = {c.field: (c.before, c.after) for c in e.changes}
    assert said["alerts.channels.smtp.host"] == ("", "mail.example")
    assert said["alerts.channels.smtp.recipients"] == ([], ["a@example.com"])
    assert said["alerts.channels.smtp.password"] == (None, "******** (changed)")
    with ctx.db() as conn:
        raw = json.dumps([dict(r) for r in store.after(conn, 0, 100)])
    assert "SMTP-SECRET" not in raw and "PATH-SECRET" not in raw


def test_a_rule_turned_off_and_one_deleted_are_named(client, ctx):
    token = token_of(login(client))
    rules = {r.pack_key: r for r in ctx.settings.current().alerts.rules}
    off = rules["rule_agent_tampering"]
    r = put(client, f"/api/alert-rules/{off.id}", {"revision": ctx.settings.current().revision,
                                                   "rule": {**off.model_dump(mode="json"), "enabled": False}}, token)
    assert r.status_code == 200
    gone = rules["rule_login_failed"]
    r = put(client, f"/api/alert-rules/{gone.id}", {"revision": ctx.settings.current().revision}, token, "delete")
    assert r.status_code == 200
    [e] = entries(ctx, "alert_rules.update")
    assert [(c.field, c.before, c.after) for c in e.changes] == [("alerts.rules[rule_agent_tampering].enabled", True, False)]
    [d] = entries(ctx, "alert_rules.delete")
    [c] = d.changes
    assert c.field == "alerts.rules[rule_login_failed]" and c.before["threshold_count"] == 5 and c.after is None


def test_a_siem_token_is_never_in_a_destination_added_or_removed(client, ctx):
    from tests.services.siem.conftest import destination
    ctx.settings.update(ctx.settings.current().revision, lambda d: None)
    before = ctx.settings.current()
    after = ctx.settings.update(before.revision, lambda d: d["siem"].update(
        destinations=[destination(transport="hec", hec_token="HEC-SECRET")]))
    again = ctx.settings.update(after.revision, lambda d: d["siem"]["destinations"][0].update(hec_token="OTHER-SECRET"))
    for a, b in ((before, after), (after, before), (after, again)):
        said = json.dumps([c.model_dump(mode="json") for c in operator_log.settings_changes(a, b)])
        assert "SECRET" not in said and "****" in said


def test_a_refused_change_is_recorded_as_one(client, ctx):
    token = token_of(login(client))
    r = put(client, "/api/system/channels", {"revision": 999, "channels": client.get(
        "/api/system/channels", environ_overrides=LOCAL).get_json()["data"]["channels"]}, token)
    assert r.status_code == 409
    [e] = entries(ctx, "system.channels.update")
    assert (e.outcome, e.reason, e.changes) == ("refused", "stale_revision", [])


def test_what_was_asked_is_recorded_where_no_setting_changes(client, ctx):
    token = token_of(login(client))
    put(client, "/api/siem/dlq/purge", {"older_than_days": 3}, token, "post")
    [e] = entries(ctx, "siem.dlq.purge")
    assert [(c.field, c.after) for c in e.changes] == [("older_than_days", 3)]


def test_a_handler_that_breaks_is_recorded_as_failed(client, ctx, monkeypatch):
    from illumio_ops.web.routes import siem
    token = token_of(login(client))

    def boom(*a, **kw):
        raise RuntimeError("disk")
    monkeypatch.setattr(siem.dlq, "purge", boom)
    assert put(client, "/api/siem/dlq/purge", {}, token, "post").status_code == 500
    [e] = entries(ctx, "siem.dlq.purge")
    assert (e.outcome, e.reason) == ("failed", "internal_error")


def test_a_log_that_cannot_be_written_does_not_stop_the_operation(client, ctx, monkeypatch):
    token = token_of(login(client))

    def full(*a, **kw):
        raise OSError("disk full")
    monkeypatch.setattr(store, "add", full)
    assert put(client, "/api/siem/dlq/purge", {}, token, "post").status_code == 200


# ── reading, keeping, forwarding ──

def test_the_page_filters_and_searches(client, ctx):
    login(client)
    for action, outcome, text in (("quarantine.apply", "done", "web01"), ("siem.settings.update", "refused", "graylog")):
        operator_log.record(ctx, action, actor="ann", source_ip="10.1.1.1", outcome=outcome,
                            changes=[operator_log.Change(field="x", after=text)])

    def got(**q):
        r = client.get("/api/system/operations", query_string=q, environ_overrides=LOCAL)
        return [i["action"] for i in r.get_json()["data"]["items"]]
    assert got() == ["siem.settings.update", "quarantine.apply", "auth.login"]
    assert got(group="pce_writes") == ["quarantine.apply"]
    assert got(problems="true") == ["siem.settings.update"]
    assert got(text="WEB01") == ["quarantine.apply"] and got(text="10.1.1.1") == ["siem.settings.update", "quarantine.apply"]
    assert client.get("/api/system/operations", query_string={"days": 0}, environ_overrides=LOCAL).status_code == 400


def test_entries_are_kept_over_a_year(ctx):
    now = datetime.now(UTC)
    with ctx.db() as conn:
        for days in (10, 399, 401):
            store.add(conn, store.Entry(at=now - timedelta(days=days), actor="a", channel="web", source_ip=None, action="auth.login",
                                        target=None, outcome="done", reason=None, changes_json='{"changes": [], "cut": false}'))
    assert operator_log.run_retention(ctx, now=now) == 1 and len(entries(ctx)) == 2


@pytest.mark.parametrize("mask", [False, True])
def test_the_siem_gets_them_as_operations_across_a_pce_switch(ctx, mask):
    from illumio_ops.services.siem.dispatch import run_siem
    from tests.services.siem.conftest import FakeTransport, configure, destination
    configure(ctx, destination(sources=["operations"], mask_pii=mask))
    run_siem(ctx, transport_factory=lambda d: FakeTransport())
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["pce"].update(url="https://other.test:8443"))
    operator_log.record(ctx, "system.pce.update", actor="ann@example.com", source_ip="10.1.1.1",
                        changes=[operator_log.Change(field="pce.url", before="a", after="b"),
                                 operator_log.Change(field="web.rules[Ann's [x] rule].on", before=True, after=False)])
    t = FakeTransport()
    run_siem(ctx, transport_factory=lambda d: t)  # the cursor follows the switch where it is
    run_siem(ctx, transport_factory=lambda d: t)
    [line] = map(json.loads, t.lines)
    assert (line["kind"], line["signature"], line["decision"]) == ("operation", "operation.system.pce.update", "done")
    shown = "[REDACTED]" if mask else None
    assert line["facts"]["changes"] == [{"field": "pce.url", "before": shown or "a", "after": shown or "b"},
                                        {"field": "web.rules[].on" if mask else "web.rules[Ann's [x] rule].on", "before": True, "after": False}]
    assert (line["user"], line.get("src_ip")) == (("[REDACTED]", None) if mask else ("ann@example.com", "10.1.1.1"))
    assert any(x in t.lines[0] for x in ("ann@", "Ann's")) is not mask


# ── how it went, and why it did not (6.30.0) ─────────────────────────────────────────────────────────────────

def test_a_test_the_destination_refused_is_a_failed_one(client, ctx, monkeypatch):
    from illumio_ops.services.alerts import dispatch
    from illumio_ops.services.alerts.channels import SendResult
    token = token_of(login(client))
    monkeypatch.setattr(dispatch, "send", lambda kind, *a, **kw: SendResult(
        kind.value == "smtp", None if kind.value == "smtp" else "status=403 invalid signature SECRET123"))
    for channel in ("webhook", "smtp"):
        put(client, "/api/system/channels/test", {"channel": channel}, token, "post")
    assert [(e.outcome, e.reason) for e in entries(ctx, "system.channels.test")] in (
        [("failed", "HTTP 403"), ("done", None)], [("done", None), ("failed", "HTTP 403")])
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["alerts"]["channels"]["webhook"].update(
        enabled=True, url="https://hook.example/x"))
    put(client, "/api/system/channels/test-all", {}, token, "post")
    [e] = entries(ctx, "system.channels.test_all")
    assert (e.outcome, e.reason) == ("failed", "webhook: HTTP 403")
    with ctx.db() as conn:  # what the receiver answered may repeat the token it was sent
        assert "SECRET123" not in "".join(str(tuple(r)) for r in conn.execute("SELECT * FROM operator_log"))


@pytest.mark.parametrize(("error", "kept"), [
    ("status=500", "HTTP 500"), ("URLError: <urlopen error x.example>", "URLError"), ("[Errno 111] Connection refused", "Errno 111"),
    ("refused: ann@example.com", "refused"), ("token abc is wrong", "failed"), (None, "failed"), ("channel_disabled", "channel_disabled")])
def test_only_the_kind_of_failure_is_kept(error, kept):
    from illumio_ops.web.oplog import _kind
    assert _kind(error) == kept


@pytest.mark.parametrize(("url", "kept"), [
    ("https://ann:HUNTER2@pce.example:8443/a", "https://…@pce.example:8443/a"),
    ("https://ann@example.com:HUNTER2@pce.example", "https://…@pce.example"),
    ("https://ann:HUNTER2" + "x" * 400 + "@pce.example", "https://…@pce.example"),
    ('https://ann:HUNTER2" q@pce.example', "https://…@pce.example"),
    # characters that should have been escaped: where the password ends is not certain, so what is kept is the host at most
    ("https://ann:x#HUNTER2@pce.example", "https://…"), ("https://ann:x/HUNTER2@pce.example", "https://…"),
    ("https://ann:p@x?HUNTER2@pce.example", "https://…"), ("https://ann:123456#HUNTER2@pce.example", "https://…"),
    ("https://ann:HUNTER2@pce.example/a@b", "https://…"),
    # the address a value really leads to is never replaced by one it only mentions
    ("https://other.example:8443/?next=x@pce.example", "https://other.example:8443/…"),
    ("https://[::1]:8443/x@y", "https://[::1]:8443/…"),
    ("https://pce.example:8443/a", "https://pce.example:8443/a"), ("ann@example.com", "ann@example.com")])
def test_a_user_and_password_in_a_url_are_never_in_an_entry(ctx, url, kept):
    for text, expected in ((url, kept), (f"moved to {url} today", f"moved to {kept} today")):
        if " " in url and text != url:
            continue  # inside a sentence a URL ends at the first space
        operator_log.record(ctx, "system.pce.update", actor="a", outcome="refused",
                            changes=[operator_log.Change(field="pce.url", after=[text])],
                            said=operator_log.Said(message_key="err_not_found", params={"new": text}))
        e = entries(ctx, "system.pce.update")[-1]
        assert e.said is not None and e.said.params["new"] == expected and e.changes[0].after == [expected]
        assert "HUNTER2" not in e.model_dump_json()


def test_a_sentence_with_an_address_and_a_mail_is_kept(ctx):
    said = "see https://a.example then ask b@c.example"
    operator_log.record(ctx, "alerts.mark_known", actor="a", changes=[operator_log.Change(field="reason", after=said)])
    assert entries(ctx, "alerts.mark_known")[-1].changes[0].after == said
