import json
from datetime import UTC, datetime, timedelta

from illumio_ops.services.collect import backfill

from .conftest import LOCAL, csrf, login


def _send(client, method, path, body):
    return client.open(path, method=method, json=body, environ_overrides=LOCAL, headers={"X-CSRFToken": csrf(client)})


def test_get_and_update_collection(client, ctx):
    login(client)
    data = client.get("/api/system/collection", environ_overrides=LOCAL).get_json()["data"]
    assert data["settings"]["traffic_interval_seconds"] == 600
    data["settings"]["traffic_interval_seconds"] = 900
    data["settings"]["rate_limit_per_minute"] = 120
    r = _send(client, "PUT", "/api/system/collection", data)
    assert r.status_code == 200 and ctx.settings.current().collection.traffic_interval_seconds == 900


def test_how_long_alerts_and_reports_are_kept_is_saved_with_the_collection(client, ctx):
    """One page and one save: refused together too, so nothing is half saved."""
    login(client)
    data = client.get("/api/system/collection", environ_overrides=LOCAL).get_json()["data"]
    assert (data["alert_retention_days"], data["report_retention_days"]) == (90, 90)
    bad = {**data, "alert_retention_days": 30, "report_retention_days": 0}
    assert _send(client, "PUT", "/api/system/collection", bad).status_code == 400
    assert ctx.settings.current().alerts.retention_days == 90
    r = _send(client, "PUT", "/api/system/collection", {**data, "alert_retention_days": 30, "report_retention_days": 60})
    assert r.status_code == 200
    s = ctx.settings.current()
    assert (s.alerts.retention_days, s.reports.retention_days) == (30, 60)


def test_collection_update_reschedules_and_sets_rate(client, ctx):
    from illumio_ops.jobs.scheduler import build_scheduler
    login(client)
    ctx.scheduler = build_scheduler(ctx)
    data = client.get("/api/system/collection", environ_overrides=LOCAL).get_json()["data"]
    data["settings"]["events_interval_seconds"] = 120
    data["settings"]["rate_limit_per_minute"] = 60
    assert _send(client, "PUT", "/api/system/collection", data).status_code == 200
    assert ctx.scheduler.get_job("collect_events").trigger.interval.total_seconds() == 120
    assert ctx.rate_limiter.rate_per_minute == 60


def test_invalid_retention_is_a_field_error(client, ctx):
    login(client)
    data = client.get("/api/system/collection", environ_overrides=LOCAL).get_json()["data"]
    data["settings"]["retention"]["flow_days"] = 10  # below baseline_days
    r = _send(client, "PUT", "/api/system/collection", data)
    err = r.get_json()["error"]
    assert r.status_code == 400 and err["field"] == "settings.retention" and err["code"] == "invalid_input"


def test_status_endpoint(client):
    login(client)
    data = client.get("/api/system/collection/status", environ_overrides=LOCAL).get_json()["data"]
    assert {s["source"] for s in data["sources"]} == {"traffic", "events", "inventory", "ransomware", "backfill"}
    assert data["pce_configured"] is False


def test_backfill_conflict_returns_409(client):
    login(client)
    backfill.BACKFILL_LOCK.acquire()
    try:
        # days the retention keeps whenever the test runs (fixed October days were refused from 2026-11-25)
        today = datetime.now(UTC).date()
        r = _send(client, "POST", "/api/system/collection/backfill",
                  {"start": (today - timedelta(days=3)).isoformat(), "end": (today - timedelta(days=2)).isoformat()})
    finally:
        backfill.BACKFILL_LOCK.release()
    assert r.status_code == 409 and r.get_json()["error"]["code"] == "backfill_running"


def test_backfill_range_checks(client):
    login(client)
    r = _send(client, "POST", "/api/system/collection/backfill", {"start": "2026-10-22", "end": "2026-10-21"})
    assert r.status_code == 400 and r.get_json()["error"]["code"] == "backfill_range_invalid"
    r = _send(client, "POST", "/api/system/collection/backfill", {"start": "2020-01-01", "end": "2020-01-02"})
    assert r.status_code == 400 and r.get_json()["error"]["code"] == "backfill_beyond_retention"


def test_logs_tail_filters_and_truncation_flag(client, ctx):
    login(client)
    lines = [f"2026-10-24 10:00:0{i}.000 | {lvl:<8} | illumio_ops.{mod}:f:1 - message {i}"
             for i, (lvl, mod) in enumerate([("INFO", "pce.client"), ("WARNING", "services.collect.traffic"),
                                             ("ERROR", "services.collect.traffic"), ("INFO", "web.app")])]
    lines.insert(3, "Traceback (most recent call last):")
    (ctx.paths.logs_dir / "illumio-ops.log").write_text("\n".join(lines) + "\n")
    q = lambda body: _send(client, "POST", "/api/system/logs/query", body).get_json()["data"]
    assert [x["message"].split("\n")[0] for x in q({})["lines"]] == ["message 3", "message 2", "message 1", "message 0"]
    assert [x["level"] for x in q({"level": "WARNING"})["lines"]] == ["ERROR", "WARNING"]
    assert q({"module": "illumio_ops.web"})["lines"][0]["message"] == "message 3"
    assert "Traceback" in q({"contains": "traceback"})["lines"][0]["message"]
    page = q({"limit": 2})
    assert len(page["lines"]) == 2 and page["truncated"] is True
    assert json.dumps(page)  # serialisable


def test_archive_retention_shorter_than_raw_is_a_field_error(client, ctx):
    login(client)
    data = client.get("/api/system/collection", environ_overrides=LOCAL).get_json()["data"]
    data["settings"]["archive"] = {"enabled": True, "retention_days": 7}
    err = _send(client, "PUT", "/api/system/collection", data).get_json()["error"]
    assert err["field"] == "settings.archive" and err["code"] == "invalid_input"


def _capture_backfill(monkeypatch):
    import threading
    seen: dict = {}
    done = threading.Event()

    def fake(ctx, *, start, end, sources=None, **kw):
        seen.update(start=start, end=end, sources=sources)
        done.set()
    monkeypatch.setattr(backfill, "run_backfill", fake)
    return seen, done


def _days_ago(n):
    """In the display zone, the server's own here: at 00:20 in Taipei the UTC day is the one before."""
    from datetime import datetime, timedelta
    return (datetime.now().astimezone().date() - timedelta(days=n)).isoformat()


def test_backfill_reads_only_what_was_asked(client, ctx, monkeypatch):
    """5.x backfilled events or traffic per request (parity 2026-11-06); v6 decided by the mode alone."""
    from illumio_ops.domain.values import IngestSource
    login(client)
    seen, done = _capture_backfill(monkeypatch)
    r = _send(client, "POST", "/api/system/collection/backfill",
              {"start": _days_ago(3), "end": _days_ago(2), "sources": "events"})
    assert r.status_code == 200 and done.wait(5)
    assert seen["sources"] == (IngestSource.EVENTS,)
    done.clear()
    r = _send(client, "POST", "/api/system/collection/backfill",
              {"start": _days_ago(3), "end": _days_ago(2), "sources": "traffic"})
    assert r.status_code == 200 and done.wait(5) and seen["sources"] == (IngestSource.TRAFFIC,)
    done.clear()
    r = _send(client, "POST", "/api/system/collection/backfill", {"start": _days_ago(3), "end": _days_ago(2)})
    assert r.status_code == 200 and done.wait(5)
    assert seen["sources"] == (IngestSource.TRAFFIC, IngestSource.EVENTS)  # both, in full mode


def test_backfill_of_traffic_the_mode_does_not_collect_is_refused(client, ctx):
    login(client)
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["collection"].update(mode="lightweight"))
    r = _send(client, "POST", "/api/system/collection/backfill",
              {"start": _days_ago(3), "end": _days_ago(2), "sources": "traffic"})
    assert r.status_code == 400 and r.get_json()["error"]["code"] == "backfill_source_not_collected"


def test_events_backfill_goes_back_as_far_as_events_are_kept(client, ctx, monkeypatch):
    login(client)
    _seen, done = _capture_backfill(monkeypatch)
    keep = ctx.settings.current().collection.retention
    assert keep.event_days > keep.flow_days
    old = _days_ago(keep.flow_days + 5)
    r = _send(client, "POST", "/api/system/collection/backfill", {"start": old, "end": old, "sources": "both"})
    err = r.get_json()["error"]
    assert r.status_code == 400 and err["code"] == "backfill_beyond_retention"
    assert err["params"] == {"days": str(keep.flow_days), "earliest": _days_ago(keep.flow_days)}
    r = _send(client, "POST", "/api/system/collection/backfill", {"start": old, "end": old, "sources": "events"})
    assert r.status_code == 200 and done.wait(5)


def test_retention_runs_now_through_its_job(client, ctx):
    """5.x POST /retention/run; v6 moves the daily retention job to now, so job health records the run."""
    from datetime import UTC, datetime, timedelta

    from illumio_ops.jobs.scheduler import build_scheduler
    login(client)
    ctx.scheduler = build_scheduler(ctx)
    r = _send(client, "POST", "/api/system/collection/retention/run", {})
    assert r.status_code == 200 and r.get_json()["data"]["queued"] is True
    for job in ("collect_retention", "alerts_retention", "reports_retention"):  # all the page sets the days of
        nxt = ctx.scheduler.get_job(job).next_run_time
        assert abs(nxt - datetime.now(UTC)) < timedelta(seconds=10), job


def test_retention_runs_beside_the_request_without_a_scheduler(client, ctx, monkeypatch):
    import threading

    from illumio_ops.web.routes import system_collection
    login(client)
    ran = [threading.Event() for _ in range(3)]
    for name, done in zip(("run_retention", "run_alert_retention", "run_report_retention"), ran, strict=True):
        monkeypatch.setattr(system_collection, name, lambda c, done=done: done.set() or {})
    r = _send(client, "POST", "/api/system/collection/retention/run", {})
    assert r.status_code == 200 and all(done.wait(5) for done in ran)


def _collected(ctx):
    from datetime import UTC, datetime

    from illumio_ops.store.flowdb import binding
    with ctx.flows().connect() as conn:
        binding.bind(conn, "https://pce.example.com:8443", "1", datetime.now(UTC))
        conn.execute("INSERT INTO events (href, event_type, timestamp, raw_json, origin, ingested_at) "
                     "VALUES ('/orgs/1/events/1', 'x', '2026-10-24T00:00:00Z', '{}', 'ingest', 'x')")
        conn.commit()


def _events(ctx):
    with ctx.flows().connect() as conn:
        return conn.execute("SELECT count(*) FROM events").fetchone()[0]


def test_clearing_collected_data_needs_the_typed_word(client, ctx):
    """5.x `cache flush --confirm` (parity 2026-11-06)."""
    login(client)
    _collected(ctx)
    for word in ("", "clear it", "yes"):
        r = _send(client, "POST", "/api/system/collection/clear", {"confirm": word})
        assert r.status_code == 400 and r.get_json()["error"]["code"] == "confirm_mismatch"
    assert _events(ctx) == 1


def test_clearing_collected_data_keeps_settings_alerts_and_reports(client, ctx):
    from datetime import UTC, datetime

    from illumio_ops.services import shell
    from tests.web.test_shell_status import _alert
    login(client)
    _collected(ctx)
    _alert(ctx, at=datetime.now(UTC))
    (ctx.paths.archive_dir / "events-2026-10-01.jsonl.gz").write_bytes(b"x")
    before = ctx.settings.current().model_dump()
    r = _send(client, "POST", "/api/system/collection/clear", {"confirm": "CLEAR"})
    assert r.status_code == 200
    data = r.get_json()["data"]
    assert "flows" in data["cleared"] and data["archive_moved_to"].startswith("previous-")
    assert _events(ctx) == 0
    assert ctx.settings.current().model_dump() == before
    assert shell.status(ctx).new_alerts == 1


def test_clearing_while_a_reader_holds_the_store_says_so(client, ctx, monkeypatch):
    from illumio_ops.store.flowdb import db as flowdb
    monkeypatch.setattr(flowdb, "RESET_WAIT_SECONDS", 0.2)
    login(client)
    _collected(ctx)
    reader = ctx.flows().connect()
    r = _send(client, "POST", "/api/system/collection/clear", {"confirm": "CLEAR"})
    reader.close()
    assert r.status_code == 503 and r.get_json()["error"]["code"] == "store_busy"
    assert _events(ctx) == 1


# ── what the page showed is what is done (6.31.0 review A07, A09, A47) ─────

def test_clearing_for_the_pce_the_page_showed_and_not_another(client, ctx):
    login(client)
    _collected(ctx)
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["pce"].update(url="https://pce.example.com:8443", org_id="1"))
    shown = client.get("/api/system/collection", environ_overrides=LOCAL).get_json()["data"]["pce_target"]
    assert shown == "https://pce.example.com:8443#1"
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["pce"].update(url="https://other.example.com:8443"))
    r = _send(client, "POST", "/api/system/collection/clear", {"confirm": "CLEAR", "pce_target": shown})
    assert r.status_code == 409 and r.get_json()["error"]["code"] == "pce_switched"
    assert _events(ctx) == 1


def _kept_now(ctx, **kw):
    s = ctx.settings.current()
    r = s.collection.retention
    return {"flow_days": r.flow_days, "event_days": r.event_days, "rollup_days": r.rollup_days,
            "baseline_days": r.baseline_days, "archive_days": s.collection.archive.retention_days,
            "alert_days": s.alerts.retention_days, "report_days": s.reports.retention_days} | kw


def test_a_clean_up_with_days_not_saved_is_refused(client, ctx, monkeypatch):
    import illumio_ops.web.routes.system_collection as routes
    ran = []
    monkeypatch.setattr(routes, "run_steps", lambda *steps: ran.append(steps))
    login(client)
    shown = _kept_now(ctx, flow_days=90)  # typed on the page, not saved
    r = _send(client, "POST", "/api/system/collection/retention/run", {"expect": shown})
    assert r.status_code == 409 and r.get_json()["error"]["code"] == "retention_unsaved"
    r = _send(client, "POST", "/api/system/collection/retention/run", {"expect": _kept_now(ctx)})
    assert r.status_code == 200 and r.get_json()["data"]["queued"] is True


def test_backfill_days_are_the_display_zones(client, ctx, monkeypatch):
    seen, done = _capture_backfill(monkeypatch)
    login(client)
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["display"].update(timezone="Asia/Taipei"))
    from zoneinfo import ZoneInfo
    day = (datetime.now(ZoneInfo("Asia/Taipei")) - timedelta(days=2)).date()
    r = _send(client, "POST", "/api/system/collection/backfill", {"start": day.isoformat(), "end": day.isoformat()})
    assert r.status_code == 200
    body = r.get_json()["data"]
    start = datetime.combine(day, datetime.min.time(), tzinfo=ZoneInfo("Asia/Taipei"))
    assert datetime.fromisoformat(body["start"]) == start
    assert datetime.fromisoformat(body["end"]) == start + timedelta(days=1)
    assert done.wait(5) and seen["start"] == start


def test_today_in_the_display_zone_is_not_in_the_future(client, ctx, monkeypatch):
    _capture_backfill(monkeypatch)
    login(client)
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["display"].update(timezone="UTC+14:00"))
    from datetime import timezone
    today = datetime.now(timezone(timedelta(hours=14))).date().isoformat()
    r = _send(client, "POST", "/api/system/collection/backfill", {"start": today, "end": today})
    assert r.status_code == 200, r.get_json()
