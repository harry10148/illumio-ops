"""Custom reports API (P6e): signed in, CSRF on writes, a section saved from a workbench request, not deleted while a
schedule makes it, a schedule refused for a custom report that does not exist."""
from datetime import UTC, datetime, timedelta

from .conftest import LOCAL, csrf, login, post


def _req():
    end = datetime.now(UTC)
    return {"mode": "flows", "view": "ranking", "start": (end - timedelta(days=1)).isoformat(), "end": end.isoformat(),
            "group_by": [{"dimension": "src_host"}]}


def test_save_list_rename_remove_delete(client):
    assert client.get("/api/custom-reports", environ_overrides=LOCAL).status_code == 401
    login(client)
    r = post(client, "/api/custom-reports/sections", {"name": "DB", "title": "Who", "request": _req()})
    assert r.status_code == 200
    rid = r.get_json()["data"]["id"]
    post(client, "/api/custom-reports/sections", {"report_id": rid, "title": "Who 2", "request": _req()})
    assert post(client, f"/api/custom-reports/{rid}/rename", {"name": "DB2"}).get_json()["data"]["name"] == "DB2"
    version = client.get("/api/custom-reports", environ_overrides=LOCAL).get_json()["data"]["reports"][0]["version"]
    r = post(client, f"/api/custom-reports/{rid}/sections/0/remove", {"version": version})
    assert [s["title"] for s in r.get_json()["data"]["sections"]] == ["Who 2"]
    reports = client.get("/api/custom-reports", environ_overrides=LOCAL).get_json()["data"]["reports"]
    assert [x["name"] for x in reports] == ["DB2"]
    assert client.delete(f"/api/custom-reports/{rid}", headers={"X-CSRFToken": csrf(client)},
                         environ_overrides=LOCAL).status_code == 200
    assert post(client, "/api/custom-reports/sections", {"report_id": rid, "title": "x", "request": _req()}).status_code == 404


def test_name_needed_for_a_new_report(client):
    login(client)
    assert post(client, "/api/custom-reports/sections", {"title": "Who", "request": _req()}).status_code == 400


def test_schedule_for_a_missing_custom_report_refused(client):
    login(client)
    rev = client.get("/api/report-schedules", environ_overrides=LOCAL).get_json()["data"]["revision"]
    sched = {"name": "n", "enabled": True, "report_type": "custom", "custom_id": 777, "lookback_days": 7,
             "frequency": "daily", "day_of_week": None, "day_of_month": None, "hour": 1, "minute": 0,
             "formats": ["html"], "email": False, "recipients": [], "lang": None, "keep": 5}
    r = post(client, "/api/report-schedules", {"revision": rev, "schedule": sched})
    assert r.status_code == 400 and r.get_json()["error"]["field"] == "schedule.custom_id"


def test_section_reopened_as_a_workbench_request(client):
    """5.x saved queries could be reopened: a saved section comes back as the workbench's request on its default
    period (the section keeps no period of its own), conditions, view, grouping and limit as saved."""
    login(client)
    req = {**_req(), "condition": {"dst": {"labels": [{"key": "app", "values": ["DB"]}]}}, "metric": "connections"}
    rid = post(client, "/api/custom-reports/sections", {"name": "DB", "title": "Who", "request": req}).get_json()["data"]["id"]
    r = client.get(f"/api/custom-reports/{rid}/sections/0/request", environ_overrides=LOCAL)
    assert r.status_code == 200
    got = r.get_json()["data"]["request"]
    assert (got["mode"], got["view"], got["metric"], got["group_by"][0]["dimension"]) == (
        "flows", "ranking", "connections", "src_host")
    assert got["condition"]["dst"]["labels"] == [{"key": "app", "values": ["DB"]}]
    span = datetime.fromisoformat(got["end"]) - datetime.fromisoformat(got["start"])
    assert span == timedelta(days=1) and datetime.fromisoformat(got["end"]) > datetime.now(UTC) - timedelta(minutes=5)
    assert client.get(f"/api/custom-reports/{rid}/sections/5/request", environ_overrides=LOCAL).status_code == 404
    assert client.get(f"/api/custom-reports/{rid + 9}/sections/0/request", environ_overrides=LOCAL).status_code == 404


def test_section_acted_on_only_as_shown(client):
    """A second Remove sent for the same view, or a reopen of a report changed since, is refused and said (A03, A04);
    the same section saved twice is refused (A35)."""
    login(client)
    rid = post(client, "/api/custom-reports/sections", {"name": "R", "title": "A", "request": _req()}).get_json()["data"]["id"]
    for title in ("B", "C"):
        post(client, "/api/custom-reports/sections", {"report_id": rid, "title": title, "request": _req()})
    again = post(client, "/api/custom-reports/sections", {"report_id": rid, "title": "C", "request": _req()})
    assert again.status_code == 409 and again.get_json()["error"]["message_key"] == "cust_err_duplicate"
    version = client.get("/api/custom-reports", environ_overrides=LOCAL).get_json()["data"]["reports"][0]["version"]
    assert post(client, f"/api/custom-reports/{rid}/sections/0/remove", {"version": version}).status_code == 200
    r = post(client, f"/api/custom-reports/{rid}/sections/0/remove", {"version": version})
    assert r.status_code == 409 and r.get_json()["error"]["message_key"] == "cust_err_changed"
    assert r.get_json()["error"]["params"]["name"] == "R"
    assert post(client, f"/api/custom-reports/{rid}/sections/0/remove", {}).status_code == 400  # no version: refused
    r = client.get(f"/api/custom-reports/{rid}/sections/0/request?version={version}", environ_overrides=LOCAL)
    assert r.status_code == 409
    titles = [s["title"] for s in client.get("/api/custom-reports", environ_overrides=LOCAL).get_json()["data"]["reports"][0]["sections"]]
    assert titles == ["B", "C"]
