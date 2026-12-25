"""6.31.0 (interaction review): marks, notes and lists the alerts pages could make twice, or show from another
query than the one on the page."""
from datetime import timedelta

from illumio_ops.domain.values import Severity
from illumio_ops.store import detection_annotations

from .conftest import LOCAL, csrf, login, post
from .test_alerts_routes import NOW, _lateral, get, seed


def _known(client):
    return get(client, "/api/system/lateral/known").get_json()["data"]["items"]


def _delete(client, mark_id):
    return client.delete(f"/api/system/lateral/known/{mark_id}", environ_overrides=LOCAL,
                         headers={"X-CSRFToken": csrf(client)})


def test_marking_the_same_known_twice_is_one_mark_with_the_new_reason(client, ctx):
    login(client)
    a = _lateral(ctx)
    assert post(client, f"/api/alerts/{a}/known", {"scope": "subject", "reason": "first"}).status_code == 200
    r = post(client, f"/api/alerts/{a}/known", {"scope": "subject", "reason": "second"})
    [mark] = r.get_json()["data"]["items"]
    assert mark["reason"] == "second"
    with ctx.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM detection_annotations").fetchone()[0] == 1
    # the other scope is another mark
    post(client, f"/api/alerts/{a}/known", {"scope": "detection", "reason": "this one"})
    assert len(_known(client)) == 2


def test_removing_a_mark_takes_its_twins_made_before_the_upgrade(client, ctx):
    login(client)
    _lateral(ctx)
    pce = ctx.settings.current().pce
    with ctx.db() as conn:
        for reason in ("one", "two"):  # as 6.30.0 stored a second press
            conn.execute("INSERT INTO detection_annotations (pce_url, org_id, detector, subject_key, fingerprint, "
                         "reason, created_at, created_by) VALUES (?, ?, 'volume_surge', '/orgs/1/workloads/w1', NULL, "
                         "?, ?, 'illumio')", (pce.url, pce.org_id, reason, NOW.isoformat()))
    [mark] = _known(client)  # shown once, with the latest reason
    assert mark["reason"] == "two"
    assert _delete(client, mark["id"]).status_code == 200
    with ctx.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM detection_annotations").fetchone()[0] == 0


def test_a_mark_says_its_host_and_detection_in_words_and_where_it_came_from(client, ctx):
    login(client)
    a = _lateral(ctx)
    post(client, f"/api/alerts/{a}/known", {"scope": "detection", "reason": "backup"})
    [mark] = _known(client)
    assert not mark["subject_name"].startswith("/orgs/") and not (mark["what"] or "").startswith("/orgs/")
    assert mark["what"] and mark["alert_id"] == a and mark["detector_name"] != "volume_surge"


def test_a_mark_made_after_one_taken_back_links_its_own_alert(client, ctx):
    """A mark's id is used again once the newest is taken back: the old alert keeps that id, and is not the new one's."""
    from illumio_ops.domain.alerting import Confidence, Trigger
    from illumio_ops.domain.values import AlertRuleType
    from illumio_ops.store import alerts as store
    login(client)
    a = _lateral(ctx)
    post(client, f"/api/alerts/{a}/known", {"scope": "subject", "reason": "first"})
    [first] = _known(client)
    _delete(client, first["id"])
    t = Trigger(rule_id="b" * 32, rule_type=AlertRuleType.LATERAL, subject_key="volume|/orgs/1/workloads/w2",
                severity=Severity.MEDIUM, first_seen=NOW, last_seen=NOW, late=False, message_key="focus_title_volume_surge",
                params={"detector": "volume_surge", "account": "/orgs/1/workloads/w2", "host": "w2"}, facts={},
                evidence=None, confidence=Confidence())
    pce = ctx.settings.current().pce
    with ctx.db() as conn:
        b = store.insert_alert(conn, pce_url=pce.url, org_id=pce.org_id, rule_name="", pack_key=None, trigger=t, at=NOW,
                               channels=[], hold=None)
    post(client, f"/api/alerts/{b}/known", {"scope": "subject", "reason": "second"})
    [second] = _known(client)
    assert second["id"] == first["id"]  # the id came back, as SQLite gives it
    assert second["alert_id"] == b


def test_the_alert_says_what_covers_it_now_and_that_it_was_not_sent_then(client, ctx):
    login(client)
    a = _lateral(ctx)
    d = get(client, f"/api/alerts/{a}").get_json()["data"]
    assert d["known"]["marks"] == [] and d["known"]["grouped_then"] is False
    assert d["known"]["scope_detection"] and d["known"]["scope_subject"] != d["known"]["scope_detection"]
    post(client, f"/api/alerts/{a}/known", {"scope": "subject", "reason": "backup"})
    d = get(client, f"/api/alerts/{a}").get_json()["data"]
    [mark] = d["known"]["marks"]
    assert (mark["reason"], mark["created_by"], mark["fingerprint"]) == ("backup", "illumio", None)
    assert d["known"]["grouped_then"] is True
    _delete(client, mark["id"])
    d = get(client, f"/api/alerts/{a}").get_json()["data"]
    assert d["known"]["marks"] == [] and d["known"]["grouped_then"] is True  # not sent then; notified again now
    assert get(client, f"/api/alerts/{seed(ctx)}").get_json()["data"]["known"] is None


def test_a_note_sent_twice_is_one_note(client, ctx):
    login(client)
    a = seed(ctx)
    for _ in range(2):
        assert post(client, f"/api/alerts/{a}/notes", {"body": "looked at it"}).status_code == 200
    notes = get(client, f"/api/alerts/{a}").get_json()["data"]["notes"]
    assert [n["body"] for n in notes] == ["looked at it"]
    post(client, f"/api/alerts/{a}/notes", {"body": "another"})
    assert len(get(client, f"/api/alerts/{a}").get_json()["data"]["notes"]) == 2


def test_severity_takes_several_levels(client, ctx):
    login(client)
    crit, high, low = (seed(ctx, severity=s) for s in (Severity.CRITICAL, Severity.HIGH, Severity.LOW))
    for path in ("/api/alerts", "/api/alerts?group=true"):
        data = get(client, f"{path}{'&' if '?' in path else '?'}severity=critical,high").get_json()["data"]
        assert sorted(i["id"] for i in data["items"]) == sorted([crit, high])
    hosts = get(client, "/api/alerts/by-host?severity=critical,high").get_json()["data"]
    assert hosts["alerts_total"] == 2
    assert get(client, "/api/alerts?severity=low").get_json()["data"]["items"][0]["id"] == low
    assert get(client, "/api/alerts?severity=critical,nope").status_code == 400


def test_a_page_past_the_end_is_the_last_page(client, ctx):
    login(client)
    seed(ctx)
    for path in ("/api/alerts?page=3", "/api/alerts?page=3&group=true", "/api/alerts/by-host?page=3"):
        data = get(client, path).get_json()["data"]
        assert data["page"] == 1 and len(data["items"]) == 1, path


def test_store_add_is_one_row_per_mark(ctx):
    with ctx.db() as conn:
        ids = {detection_annotations.add(conn, pce_url="u", org_id="1", detector="d", subject_key="s", fingerprint=None,
                                         reason=r, created_by="x", at=NOW + timedelta(seconds=i))
               for i, r in enumerate(("a", "b"))}
        assert len(ids) == 1
        assert [r["reason"] for r in detection_annotations.for_pce(conn, "u", "1")] == ["b"]
