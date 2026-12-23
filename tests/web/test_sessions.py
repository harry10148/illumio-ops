"""A sign-in nobody uses ends, and what matters most asks for the password again (6.29.0)."""
import pytest

from illumio_ops.services import operator_log
from illumio_ops.store import operator_log as store
from illumio_ops.web import sessions, stepup
from illumio_ops.web.contract import REGISTRY
from tests.web.conftest import ADMIN_PASSWORD, LOCAL, csrf, login, post

BACKGROUND = {sessions.BACKGROUND_HEADER: "1"}


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        at = 1000.0

        def __call__(self):
            return self.at
    c = Clock()
    monkeypatch.setattr(sessions, "clock", c)
    return c


def me(client, headers=None):
    return client.get("/api/auth/me", environ_overrides=LOCAL, headers=headers or {})


def entries(ctx):
    with ctx.db() as conn:
        return [operator_log.entry_of(r) for r in store.after(conn, 0, 1000)]


def test_a_page_left_open_does_not_keep_the_sign_in(client, ctx, clock):
    login(client)
    for _ in range(29):
        clock.at += 60
        assert me(client, BACKGROUND).status_code == 200
    clock.at += 60
    r = me(client, BACKGROUND)
    assert r.status_code == 401 and r.get_json()["error"]["message_key"] == "err_session_idle"
    assert me(client).get_json()["error"]["message_key"] == "err_session_idle"  # every request on the way says why
    [e] = [e for e in entries(ctx) if e.action == "auth.timeout"]
    assert (e.actor, e.reason) == ("illumio", "idle")


@pytest.mark.parametrize("path", ["/reports/files/1/x.html", "/reports/view/1/x.html", "/siem/dlq/export"])
def test_files_are_not_handed_over_past_the_end(client, clock, path):
    """These are not under /api/: asked alone, they went on answering for ever."""
    login(client)
    assert client.get(path, environ_overrides=LOCAL).status_code in (200, 404)
    clock.at += 1800
    assert client.get(path, environ_overrides=LOCAL).status_code == 401


def test_use_keeps_it_until_the_longest_time(client, clock):
    login(client)
    for _ in range(15):
        clock.at += 29 * 60
        assert me(client).status_code == 200
    clock.at = 1000 + 28800
    r = me(client)
    assert r.status_code == 401 and r.get_json()["error"]["message_key"] == "err_session_lifetime"


def test_an_ended_session_does_not_come_back_with_a_longer_time(client, ctx, clock):
    login(client)
    clock.at += 1800
    assert me(client).status_code == 401
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["web"].update(idle_timeout_minutes=480))
    assert me(client).status_code == 401


def test_the_frame_says_how_long_is_left(client, clock):
    login(client)
    clock.at += 600

    def left(headers=None):
        d = client.get("/api/shell/status", environ_overrides=LOCAL, headers=headers or {}).get_json()["data"]
        return d["signs_out_in_seconds"], d["signs_out_for"]
    assert left(BACKGROUND) == (1200, "idle")
    assert left() == (1800, "idle")
    for _ in range(19):
        clock.at += 1400
        me(client)
    clock.at = 1000 + 28800 - 300
    me(client)
    assert left() == (300, "lifetime")


def test_old_sessions_are_forgotten(app, clock):
    login(app.test_client())
    live = app.extensions[sessions._KEY]
    assert len(live) == 1
    clock.at += 28800 + sessions.REMEMBER_ENDED + 1
    login(app.test_client())
    assert len(live) == 1


def test_the_times_are_set_on_the_security_page(client, ctx, clock):
    login(client)
    rev = ctx.settings.current().revision
    token = csrf(client)

    def save(**body):
        return client.put("/api/system/security/session", json={"revision": rev, **body}, environ_overrides=LOCAL,
                          headers={"X-CSRFToken": token})
    assert save(idle_timeout_minutes=4, lifetime_hours=8).status_code == 400
    assert save(idle_timeout_minutes=10, lifetime_hours=25).status_code == 400
    d = save(idle_timeout_minutes=10, lifetime_hours=12).get_json()["data"]
    assert (d["idle_timeout_minutes"], d["lifetime_hours"]) == (10, 12)
    assert ctx.settings.current().web.session_lifetime_seconds == 43200
    clock.at += 600
    assert me(client).status_code == 401


# ── the password again ──

def test_every_operation_that_changes_something_is_weighed():
    changing = {o.op_id for o in REGISTRY.values() if o.method != "GET"} - operator_log.READS
    assert stepup.ASK_AGAIN | stepup.NOT_ASKED == changing
    assert not stepup.ASK_AGAIN & stepup.NOT_ASKED


def test_how_long_things_are_kept_is_never_changed_without_it():
    """The reports' retention can be set by two operations; one of them did not ask."""
    writes = {o.op_id for o in REGISTRY.values() if o.method != "GET" and o.request is not None
              and "retention" in str(o.request.model_json_schema())}
    assert {"system.collection.update", "system.reports.update"} <= writes <= stepup.ASK_AGAIN


def test_ten_minutes_after_the_password_it_is_asked_again(client, ctx, clock):
    login(client)

    def save(ips):
        return client.put("/api/system/security", environ_overrides=LOCAL, headers={"X-CSRFToken": csrf(client)},
                          json={"revision": ctx.settings.current().revision, "allowed_ips": ips})
    assert save(["127.0.0.1"]).status_code == 200
    clock.at += sessions.CONFIRMED_FOR
    r = save(["127.0.0.0/8"])
    assert r.status_code == 403 and r.get_json()["error"]["code"] == "confirm_password"
    assert ctx.settings.current().web.allowed_ips == ("127.0.0.1",)
    r = post(client, "/api/auth/confirm", {"password": "wrong"})
    assert r.status_code == 400 and r.get_json()["error"]["field"] == "password"
    assert save(["127.0.0.0/8"]).status_code == 403
    assert post(client, "/api/auth/confirm", {"password": ADMIN_PASSWORD}).status_code == 200
    assert save(["127.0.0.0/8"]).status_code == 200
    said = [(e.action, e.outcome) for e in entries(ctx) if e.action != "auth.login"]
    # the question itself is not an entry: the wrong password, the right one and the change are
    assert said == [("system.security.update", "done"), ("auth.confirm", "refused"), ("auth.confirm", "done"),
                    ("system.security.update", "done")]
    assert ADMIN_PASSWORD not in str([e.changes for e in entries(ctx)])


def test_the_password_cannot_be_guessed_there(client):
    login(client)
    codes = [post(client, "/api/auth/confirm", {"password": "x"}).status_code for _ in range(6)]
    assert codes == [400] * 5 + [429]


def test_confirming_takes_a_sign_in(client):
    assert post(client, "/api/auth/confirm", {"password": ADMIN_PASSWORD}).status_code == 401


def test_a_confirmation_is_of_one_browser(app, clock):
    a, b = app.test_client(), app.test_client()
    login(a)
    login(b)
    clock.at += sessions.CONFIRMED_FOR
    post(a, "/api/auth/confirm", {"password": ADMIN_PASSWORD})
    assert post(b, "/api/system/collection/clear", {}).get_json()["error"]["code"] == "confirm_password"
