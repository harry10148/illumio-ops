"""Maintenance windows over the API: set, changed, ended; a stale edit and an overlap say so; the operator log has them."""
from datetime import UTC, datetime, timedelta

from tests.web.conftest import csrf, login

H = timedelta(hours=1)


def _at(delta):
    return (datetime.now(UTC) + delta).isoformat()


def _body(end=2 * H, start=None, **kw):
    return {"starts_at": _at(start) if start else None, "ends_at": _at(end), "note": "", "keep_critical": True, **kw}


def _send(client, method, path, body):
    return client.open(path, method=method, json=body, headers={"X-CSRFToken": csrf(client)})


def test_a_window_is_set_changed_and_ended(client, ctx):
    login(client)
    r = _send(client, "POST", "/api/alert-pauses", _body(note="storage"))
    assert r.status_code == 200
    p = r.get_json()["data"]["running"]
    assert p["note"] == "storage" and p["created_by"] and p["held"] == 0
    assert client.get("/api/shell/status").get_json()["data"]["paused_until"] == p["ends_at"]
    r = _send(client, "PUT", f"/api/alert-pauses/{p['id']}", {**_body(end=5 * H), "version": p["version"]})
    assert r.status_code == 200 and r.get_json()["data"]["running"]["ends_at"] > p["ends_at"]
    r = _send(client, "PUT", f"/api/alert-pauses/{p['id']}", {**_body(end=6 * H), "version": p["version"]})
    assert r.status_code == 409 and r.get_json()["error"]["message_key"] == "pause_err_changed"
    r = _send(client, "POST", f"/api/alert-pauses/{p['id']}/end", {})
    data = r.get_json()["data"]
    assert r.status_code == 200 and data["running"] is None and data["past"][0]["ended_by"]
    assert client.get("/api/shell/status").get_json()["data"]["paused_until"] is None
    r = _send(client, "POST", f"/api/alert-pauses/{p['id']}/end", {})
    assert r.status_code == 409 and r.get_json()["error"]["message_key"] == "pause_err_ended"
    log = client.get("/api/system/operations").get_json()["data"]["items"]
    assert {"alert_pauses.create", "alert_pauses.update", "alert_pauses.end"} <= {e["action"] for e in log}
    assert any(c["field"] == "note" and c["after"] == "storage" for e in log if e["action"] == "alert_pauses.create" for c in e["changes"])


def test_what_is_refused_names_the_field(client):
    login(client)
    r = _send(client, "POST", "/api/alert-pauses", _body(end=-H))
    assert r.status_code == 400 and r.get_json()["error"]["field"] == "ends_at"
    assert _send(client, "POST", "/api/alert-pauses", _body(end=2 * H)).status_code == 200
    r = _send(client, "POST", "/api/alert-pauses", _body(start=H, end=3 * H))
    assert r.status_code == 409 and r.get_json()["error"]["message_key"] == "pause_err_overlaps"
    assert _send(client, "POST", "/api/alert-pauses/99/end", {}).status_code == 404
    # a time without its zone is nobody's: refused, not taken for the server's
    r = _send(client, "POST", "/api/alert-pauses", {**_body(), "ends_at": "2099-01-01T00:00:00"})
    assert r.status_code == 400


def test_pausing_needs_a_recent_password_and_ending_does_not():
    from illumio_ops.web.stepup import ASK_AGAIN, NOT_ASKED
    assert {"alert_pauses.create", "alert_pauses.update"} <= ASK_AGAIN and "alert_pauses.end" in NOT_ASKED
