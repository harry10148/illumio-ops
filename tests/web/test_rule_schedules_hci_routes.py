"""Rule schedules API, 6.31.0 review: an edit or a delete names the version it was asked on and is refused when that
is no longer the stored one (A14, C27); an expiry typed as a wall-clock time is read here in the plan's own zone, and a
time that zone skips is said to be none (A48, A49); the week chart comes in the display zone (A50)."""
import json
from datetime import UTC, datetime

from illumio_ops.services import rule_schedules as rs
from illumio_ops.store import rule_schedules as store

from .conftest import LOCAL, csrf, login, post

RS = "/orgs/1/sec_policy/active/rule_sets/5"
PLAN = {"kind": "weekly", "days": ["mon"], "start": "08:00", "end": "18:00", "timezone": "America/New_York",
        "action": "enable_in_window"}


def _add(ctx, plan=PLAN, provision=True):
    pce = ctx.settings.current().pce
    with ctx.db() as conn:
        sid = store.create(conn, pce_url=pce.url, org_id=pce.org_id, href=RS, is_ruleset=True, name="Backups",
                           ruleset_name="Backups", summary="", plan_json=rs.plan_of(json.dumps(plan))
                           .model_dump_json(), paused=False, pce_status="active", by="a", at=datetime.now(UTC),
                           provision=provision)
        conn.commit()
    return sid


def _put(client, sid, body):
    return client.put(f"/api/rule-schedules/{sid}", json=body, environ_overrides=LOCAL,
                      headers={"X-CSRFToken": csrf(client)})


def _display(ctx, zone):
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["display"].update(timezone=zone))


def test_an_edit_on_an_older_version_is_refused(client, ctx, monkeypatch):
    login(client)
    sid = _add(ctx)
    seen = {}
    monkeypatch.setattr(rs, "update", lambda c, i, plan, **kw: seen.update(kw) or rs.schedules(c)[1][0])
    assert _put(client, sid, {"plan": PLAN, "provision": True}).status_code == 400  # no version: never written blind
    revision = client.get("/api/rule-schedules", environ_overrides=LOCAL).get_json()["data"]["items"][0]["revision"]
    assert _put(client, sid, {"plan": PLAN, "provision": True, "revision": revision}).status_code == 200
    assert seen["revision"] == revision
    monkeypatch.setattr(rs, "update", lambda *a, **kw: (_ for _ in ()).throw(rs.Changed()))
    r = _put(client, sid, {"plan": PLAN, "provision": True, "revision": "0" * 16})
    assert r.status_code == 409 and r.get_json()["error"]["code"] == "changed"


def test_a_delete_names_the_version_it_was_confirmed_on(client, ctx):
    login(client)
    sid = _add(ctx)
    url = f"/api/rule-schedules/{sid}"
    headers = {"X-CSRFToken": csrf(client)}
    assert client.delete(url, environ_overrides=LOCAL, headers=headers).status_code == 400
    r = client.delete(url + "?revision=0123456789abcdef", environ_overrides=LOCAL, headers=headers)
    assert r.status_code == 409 and r.get_json()["error"]["code"] == "changed"
    assert len(client.get("/api/rule-schedules", environ_overrides=LOCAL).get_json()["data"]["items"]) == 1


def test_a_typed_expiry_is_read_in_the_plans_zone(client, ctx, monkeypatch):
    login(client)
    seen = {}
    monkeypatch.setattr(rs, "create", lambda c, **kw: seen.update(kw) or (_ for _ in ()).throw(rs.AlreadyScheduled()))
    body = {"href": RS, "name": "Backups", "ruleset_name": "Backups", "summary": "", "pce_url": "", "org_id": "",
            "provision": False,
            # the browser's own reading is not the one kept: the time typed is New York's
            "plan": {"kind": "expiry", "expire_at": "2030-03-10T03:30:00Z", "timezone": "America/New_York"},
            "expire_local": "2030-03-10T03:30"}
    post(client, "/api/rule-schedules", body)
    assert seen["plan"].expire_at == datetime(2030, 3, 10, 7, 30, tzinfo=UTC)
    r = post(client, "/api/rule-schedules", {**body, "expire_local": "2030-03-10T02:30"})  # New York skips 02:00–03:00
    err = r.get_json()["error"]
    assert r.status_code == 400 and err["code"] == "time_skipped" and err["field"] == "expire_at"
    assert err["params"] == {"at": "2030-03-10 02:30", "zone": "America/New_York"}


def test_an_edited_expiry_is_read_in_the_plans_zone(client, ctx, monkeypatch):
    login(client)
    sid = _add(ctx)
    seen = {}
    monkeypatch.setattr(rs, "update", lambda c, i, plan, **kw: seen.update(plan=plan) or rs.schedules(c)[1][0])
    plan = {"kind": "expiry", "expire_at": "2030-01-01T00:00:00Z", "timezone": "Asia/Taipei"}
    _put(client, sid, {"plan": plan, "provision": True, "revision": "x", "expire_local": "2030-01-01T08:00"})
    assert seen["plan"].expire_at == datetime(2030, 1, 1, 0, 0, tzinfo=UTC)
    r = _put(client, sid, {"plan": plan, "provision": True, "revision": "x", "expire_local": "2030-01-01 08:00"})
    assert r.status_code == 400  # not the box's YYYY-MM-DDTHH:MM


def test_the_week_comes_in_the_display_zone(client, ctx):
    login(client)
    _display(ctx, "UTC")
    sid = _add(ctx)
    data = client.get("/api/rule-schedules", environ_overrides=LOCAL).get_json()["data"]
    assert data["week_zone"] == "UTC" and data["read_at"]
    [row] = data["week"]
    assert row["schedule_id"] == sid and [b["day"] for b in row["bars"]] == ["mon"]
    # New York's 08:00 is 12:00 or 13:00 in UTC, by the time of year
    assert row["bars"][0]["start"] in ("12:00", "13:00")
    _display(ctx, "UTC+8")
    data = client.get("/api/rule-schedules", environ_overrides=LOCAL).get_json()["data"]
    assert data["week_zone"] == "UTC+08:00"
    bars = data["week"][0]["bars"]  # past the display zone's midnight: cut in two
    assert (bars[0]["day"], bars[0]["end"]) == ("mon", "24:00") and bars[1]["day"] == "tue"
    assert bars[0]["start"] in ("20:00", "21:00") and bars[1]["start"] == "00:00"


def test_a_paused_or_expiry_schedule_has_no_week(client, ctx):
    login(client)
    sid = _add(ctx)
    post(client, f"/api/rule-schedules/{sid}/pause", {})
    assert client.get("/api/rule-schedules", environ_overrides=LOCAL).get_json()["data"]["week"] == []
