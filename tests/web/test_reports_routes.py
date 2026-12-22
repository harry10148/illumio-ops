"""Reports API (P5a Task 8): catalog, generate, list, one report, delete, and the file download."""
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

from illumio_ops.domain.values import ReportStatus, ReportType
from illumio_ops.services.reports import generate, views
from illumio_ops.services.reports.registry import ReportParams, specs
from illumio_ops.store import reports as store

from .conftest import LOCAL, csrf, login, post


def get(client, url):
    return client.get(url, environ_overrides=LOCAL)


def delete(client, url):
    return client.delete(url, environ_overrides=LOCAL, headers={"X-CSRFToken": csrf(client)})


def _done_report(ctx):
    rid = post_report(ctx)
    generate.run_queued(ctx)
    return rid


def post_report(ctx):
    return generate.enqueue(ctx, ReportParams(report_type=ReportType.NEW_CONNECTIONS), trigger="manual",
                            schedule_id=None, now=datetime.now(UTC))


def _configure(ctx):
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["pce"].update(
        url="https://pce.example.com:8443", org_id="1", api_key="k", api_secret="s"))


def test_requires_login(client):
    assert get(client, "/api/reports").status_code == 401
    assert get(client, "/api/reports/catalog").status_code == 401
    assert get(client, "/reports/files/1/x.html").status_code == 401


def test_generate_requires_csrf(client):
    login(client)
    r = client.post("/api/reports", json={"report_type": "lateral_posture"}, environ_overrides=LOCAL)
    assert r.status_code in (400, 403)


def test_catalog_lists_built_types(client, ctx):
    login(client)
    data = get(client, "/api/reports/catalog").get_json()["data"]
    types = {e["report_type"]: e for e in data["entries"]}
    # Retired report types remain readable but are absent from the generated catalog.
    assert set(types) == {report_type.value for report_type in specs()}
    assert all(e["available"] for e in types.values()) and data["smtp_enabled"] is False
    retired = {item["report_type"]: item["merged_into"] for item in data["retired"]}
    assert retired["policy_resolver"] is None and retired["network_inventory"] == "traffic"


def test_catalog_lightweight_available(client, ctx):
    """Lightweight mode pulls a flow report's period from the PCE (spec §6.4, 2026-10-29): nothing is greyed."""
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["collection"].update(mode="lightweight"))
    login(client)
    entries = get(client, "/api/reports/catalog").get_json()["data"]["entries"]
    assert all(e["available"] and e["reason_key"] is None for e in entries)


def test_generate_then_list_and_get(client, ctx):
    _configure(ctx)
    login(client)
    r = post(client, "/api/reports", {"report_type": "new_connections", "lookback_days": 3, "lang": "zh_TW"})
    item = r.get_json()["data"]
    assert r.status_code == 200 and item["status"] == "queued" and item["trigger"] == "manual"
    assert item["lookback_days"] == 3 and item["lang"] == "zh_TW"
    listed = get(client, "/api/reports").get_json()["data"]
    assert listed["total"] == 1 and listed["items"][0]["id"] == item["id"]
    assert get(client, f"/api/reports/{item['id']}").get_json()["data"]["id"] == item["id"]
    assert get(client, "/api/reports/999").status_code == 404


def test_generate_validates_input(client):
    login(client)
    r = post(client, "/api/reports", {"report_type": "lateral_posture", "lookback_days": 0})
    assert r.status_code == 400 and r.get_json()["error"]["field"] == "lookback_days"
    assert post(client, "/api/reports", {"report_type": "nope"}).status_code == 400


def test_download_only_own_files(client, ctx):
    _configure(ctx)
    login(client)
    rid = _done_report(ctx)
    with ctx.db() as conn:
        row = store.get(conn, rid)
    assert row.status is ReportStatus.DONE
    html = next(f for f in row.files if f.endswith(".html"))
    r = get(client, f"/reports/files/{rid}/{html}")
    assert r.status_code == 200 and "attachment" in r.headers["Content-Disposition"]
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    escape = get(client, f"/reports/files/{rid}/..%2F..%2Fconfig%2Fsettings.json")
    # not the download route (a name has no slash): the single-page app answers, never the file
    assert "attachment" not in escape.headers.get("Content-Disposition", "") and b"api_secret" not in escape.data
    assert get(client, f"/reports/files/{rid + 1}/{html}").status_code == 404
    (ctx.paths.reports_dir / str(rid) / "other.html").write_text("x")
    assert get(client, f"/reports/files/{rid}/other.html").status_code == 404


def test_old_policy_resolver_json_and_csv_reports_stay_listed_and_downloadable(client, ctx):
    """Retiring a generator does not change the allow list for files already recorded on a report row."""
    now = datetime.now(UTC)
    names = ["policy_resolver-20261201-1.json", "policy_resolver-20261201-1.csv"]
    with ctx.db() as conn:
        rid = store.insert(conn, report_type="policy_resolver", params_json='{"report_type":"policy_resolver"}',
                           status=ReportStatus.QUEUED, trigger="manual", schedule_id=None, pce_label="pce",
                           period_start=now - timedelta(days=1), period_end=now, created_at=now)
        names = [name.replace("-1.", f"-{rid}.") for name in names]
        store.finish(conn, rid, status=ReportStatus.DONE, at=now, files=names, kpis=[], conclusion="Old report.")
    out = ctx.paths.reports_dir / str(rid)
    out.mkdir(parents=True)
    for name in names:
        (out / name).write_text("old stored file", encoding="utf-8")
    login(client)

    listing = get(client, "/api/reports").get_json()["data"]
    item = next(row for row in listing["items"] if row["id"] == rid)
    assert item["report_type"] == "policy_resolver" and item["files"] == names
    for name in names:
        downloaded = get(client, f"/reports/files/{rid}/{name}")
        assert downloaded.status_code == 200 and downloaded.data == b"old stored file"


def test_delete(client, ctx):
    _configure(ctx)
    login(client)
    rid = _done_report(ctx)
    running = post_report(ctx)
    with ctx.db() as conn:
        store.claim_next(conn, at=datetime.now(UTC))
    assert delete(client, f"/api/reports/{running}").status_code == 409
    assert delete(client, f"/api/reports/{rid}").status_code == 200
    assert not (ctx.paths.reports_dir / str(rid)).exists()
    assert delete(client, f"/api/reports/{rid}").status_code == 404


APP_FILTER = {"dst": {"labels": [{"key": "app", "values": ["Finance"]}]}}


def test_catalog_says_what_each_type_takes(client, ctx):
    from illumio_ops.store.flowdb import labels, workloads
    with ctx.flows().connect() as conn:  # the picker offers the inventory's labels
        workloads.replace_inventory(conn, [workloads.WorkloadRow(
            href="/orgs/1/workloads/f1", hostname="f1", name=None, managed=1, enforcement_mode="full",
            visibility_level=None, os_id=None, ven_version=None, ven_href=None,
            label_set=labels.label_set_id(conn, (("app", "Finance"), ("env", "Prod"))), online=1, risk_exposure=None,
            risk_percent=None, risk_updated_at=None, fetched_at="x")])
        conn.commit()
    login(client)
    data = get(client, "/api/reports/catalog").get_json()["data"]
    types = {e["report_type"]: e for e in data["entries"]}
    assert types["app_summary"]["requires_app"] and types["app_summary"]["accepts_filter"]
    assert types["traffic"]["accepts_filter"] and not types["traffic"]["requires_app"]
    assert not types["lateral_posture"]["accepts_filter"] and types["lateral_posture"]["max_lookback"] is None
    assert types["traffic"]["max_lookback"] == 90  # beyond the kept flow_days the period is pulled on demand
    assert "label_choices" not in data  # the filter reads the condition editor's choices (one source)
    picked = get(client, "/api/alert-rules/condition-choices").get_json()["data"]
    choices = {c["key"]: c["values"] for c in picked["labels"]}
    assert choices["app"] == ["Finance"] and choices["env"] == ["Prod"]


def test_generate_refusals_name_the_field(client, ctx):
    _configure(ctx)
    login(client)
    r = post(client, "/api/reports", {"report_type": "app_summary"})
    assert r.status_code == 400 and r.get_json()["error"]["field"] == "report.filter"
    assert r.get_json()["error"]["message_key"] == "rpt_err_app_required"
    r = post(client, "/api/reports", {"report_type": "traffic", "lookback_days": 90})
    assert r.status_code == 200  # past the kept 35 days: pulled from the PCE on demand (spec §6.4)
    r = post(client, "/api/reports", {"report_type": "lateral_posture", "filter": APP_FILTER})
    assert r.status_code == 400 and r.get_json()["error"]["message_key"] == "rpt_err_filter_not_supported"
    r = post(client, "/api/reports", {"report_type": "app_summary", "filter": APP_FILTER})
    assert r.status_code == 200 and r.get_json()["data"]["status"] == "queued"


def test_lightweight_types_available(client, ctx):
    """VEN status and audit read no traffic: they stay available in lightweight mode; the others pull theirs."""
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["collection"].update(mode="lightweight"))
    login(client)
    entries = {e["report_type"]: e for e in get(client, "/api/reports/catalog").get_json()["data"]["entries"]}
    assert all(entries[t]["available"] for t in ("ven_status", "audit"))
    # pulled on demand; security risk holds ransomware protection since 6.20.0
    assert all(entries[t]["available"] for t in ("readiness", "traffic", "security_risk"))


# ── the reports page (UI redesign spec §4.7) ────────────────────────────────

def test_report_items_carry_conclusion(client, ctx):
    _configure(ctx)
    login(client)
    rid = _done_report(ctx)
    item = get(client, f"/api/reports/{rid}").get_json()["data"]
    assert item["status"] == "done" and item["conclusion"] and "{" not in item["conclusion"]


def test_old_reports_without_conclusion_ok(client, ctx):
    _configure(ctx)
    login(client)
    rid = _done_report(ctx)
    with ctx.db() as conn:
        conn.execute("UPDATE reports SET conclusion = '' WHERE id = ?", (rid,))
        conn.commit()
    assert get(client, f"/api/reports/{rid}").get_json()["data"]["conclusion"] == ""


def _lightweight(ctx):
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["collection"].update(mode="lightweight"))


def test_a_report_says_it_asks_the_pce_only_where_no_traffic_is_kept(client, ctx, monkeypatch):
    """.106, full mode: every traffic report's card said "Queries the PCE when made; slower"; it reads the store."""
    login(client)

    def said():
        return {e["report_type"]: (e["mode"], e["local_from"])
                for e in get(client, "/api/reports/catalog").get_json()["data"]["entries"]}
    keeps = said()
    assert {m for m, _ in keeps.values()} == {"basic"} and keeps["audit"][1] is None
    # a period from before the traffic kept is still pulled: the form says so from this day on
    days = ctx.settings.current().collection.retention.flow_days
    first = date.fromisoformat(keeps["traffic"][1])

    def day(at):  # days are the display zone's: compared as UTC days this failed for the hours the two differ
        return at.astimezone(ctx.settings.current().display.zone()).date()
    assert timedelta(days=days - 2) <= day(datetime.now(UTC)) - first <= timedelta(days=days)
    # an archive reaching further back serves the reports whose traffic the generator fetches, less the baseline before
    # the period; the weekly overview and lateral posture fetch their own, and pull
    far = datetime.now(UTC) - timedelta(days=days + 60)
    monkeypatch.setattr(views, "reach", lambda *_: {"flows": far})
    archived = said()
    assert date.fromisoformat(archived["traffic"][1]) - day(far) <= timedelta(days=1)
    lead = timedelta(days=ctx.settings.current().collection.retention.baseline_days)
    assert archived["new_connections"][1] == min(keeps["traffic"][1], day(far + lead + timedelta(days=1)).isoformat())
    assert archived["weekly_overview"][1] == archived["lateral_posture"][1] == keeps["traffic"][1]
    _lightweight(ctx)
    assert said()["traffic"] == ("on_demand", None) and said()["audit"] == ("basic", None)


def test_type_groups_and_modes(client, ctx):
    _lightweight(ctx)
    login(client)
    entries = {e["report_type"]: e for e in get(client, "/api/reports/catalog").get_json()["data"]["entries"]}
    assert entries["traffic"]["ui_group"] == "traffic" and entries["traffic"]["mode"] == "on_demand"
    assert entries["lateral_posture"]["ui_group"] == "assessment" and entries["lateral_posture"]["mode"] == "on_demand"
    assert entries["policy_diff"]["ui_group"] == "policy" and entries["policy_diff"]["mode"] == "basic"
    assert entries["audit"]["ui_group"] == "operations"
    assert all(isinstance(e["copies"], int) and isinstance(e["schedules"], int) for e in entries.values())


def test_copies_count_done_reports(client, ctx):
    _configure(ctx)
    login(client)
    _done_report(ctx)
    entries = {e["report_type"]: e for e in get(client, "/api/reports/catalog").get_json()["data"]["entries"]}
    assert entries["new_connections"]["copies"] == 1


def test_open_html_inline_sandboxed(client, ctx):
    """5.x /reports/<file> opened an HTML report in the browser. Inline here, under a sandbox CSP: the report's own
    inline style and table script run in an opaque origin that cannot reach the console's session or API."""
    assert get(client, "/reports/view/1/x.html").status_code == 401
    _configure(ctx)
    login(client)
    rid = _done_report(ctx)
    with ctx.db() as conn:
        row = store.get(conn, rid)
    html = next(f for f in row.files if f.endswith(".html"))
    r = get(client, f"/reports/view/{rid}/{html}")
    assert r.status_code == 200 and r.headers["Content-Disposition"].startswith("inline")
    assert r.mimetype == "text/html" and r.headers["X-Content-Type-Options"] == "nosniff"
    csp = r.headers["Content-Security-Policy"]
    assert "sandbox allow-scripts" in csp and "allow-same-origin" not in csp and "default-src 'none'" in csp
    assert "connect-src" not in csp or "connect-src 'none'" in csp
    assert get(client, f"/reports/view/{rid + 1}/{html}").status_code == 404
    xlsx = next((f for f in row.files if f.endswith(".xlsx")), None)
    if xlsx:
        assert get(client, f"/reports/view/{rid}/{xlsx}").status_code == 404  # only HTML opens inline
    # the console's own pages keep the app's policy
    assert "sandbox" not in get(client, "/api/reports").headers.get("Content-Security-Policy", "")


def test_open_inline_refused_until_password_changed(client, ctx):
    _configure(ctx)
    login(client)
    rid = _done_report(ctx)
    with ctx.db() as conn:
        html = next(f for f in store.get(conn, rid).files if f.endswith(".html"))
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["web"].update(must_change_password=True))
    assert get(client, f"/reports/view/{rid}/{html}").status_code == 423


def test_bulk_delete(client, ctx):
    _configure(ctx)
    login(client)
    a, b = _done_report(ctx), _done_report(ctx)
    running = post_report(ctx)
    with ctx.db() as conn:
        store.claim_next(conn, at=datetime.now(UTC))
    r = post(client, "/api/reports/bulk-delete", {"ids": [a, b, running, 999]})
    assert r.status_code == 200
    assert r.get_json()["data"] == {"removed": [a, b], "running": [running], "missing": [999]}
    assert not (ctx.paths.reports_dir / str(a)).exists() and not (ctx.paths.reports_dir / str(b)).exists()
    assert post(client, "/api/reports/bulk-delete", {"ids": []}).status_code == 400
    assert post(client, "/api/reports/bulk-delete", {"ids": list(range(1, 502))}).status_code == 400
    r = client.post("/api/reports/bulk-delete", json={"ids": [a]}, environ_overrides=LOCAL)
    assert r.status_code in (400, 403)  # CSRF


def test_delete_report_created_at_match_and_mismatch(client, ctx):
    _configure(ctx)
    login(client)
    matching, mismatch = _done_report(ctx), _done_report(ctx)
    items = {item["id"]: item["created_at"] for item in get(client, "/api/reports").get_json()["data"]["items"]}

    matched = delete(client, f"/api/reports/{matching}?{urlencode({'created_at': items[matching]})}")
    assert matched.status_code == 200
    assert get(client, f"/api/reports/{matching}").status_code == 404

    stale = (datetime.fromisoformat(items[mismatch]) + timedelta(seconds=1)).isoformat()
    missing = delete(client, f"/api/reports/{mismatch}?{urlencode({'created_at': stale})}")
    assert missing.status_code == 404
    assert missing.get_json()["error"]["message_key"] == "err_not_found"
    assert get(client, f"/api/reports/{mismatch}").status_code == 200


def test_delete_stale_report_id_does_not_delete_reused_id(client, ctx):
    _configure(ctx)
    login(client)
    old_id = _done_report(ctx)
    old_created_at = get(client, f"/api/reports/{old_id}").get_json()["data"]["created_at"]
    assert delete(client, f"/api/reports/{old_id}").status_code == 200

    new_id = _done_report(ctx)
    assert new_id == old_id  # SQLite reuses the highest deleted INTEGER PRIMARY KEY.
    missing = delete(client, f"/api/reports/{old_id}?{urlencode({'created_at': old_created_at})}")
    assert missing.status_code == 404
    assert missing.get_json()["error"]["message_key"] == "err_not_found"
    assert get(client, f"/api/reports/{new_id}").status_code == 200


def test_bulk_delete_report_created_at_match_and_mismatch(client, ctx):
    _configure(ctx)
    login(client)
    matching, mismatch = _done_report(ctx), _done_report(ctx)
    items = {item["id"]: item["created_at"] for item in get(client, "/api/reports").get_json()["data"]["items"]}
    stale = (datetime.fromisoformat(items[mismatch]) + timedelta(seconds=1)).isoformat()
    out = post(client, "/api/reports/bulk-delete", {
        "ids": [matching, mismatch], "created_at": {str(matching): items[matching], str(mismatch): stale},
    }).get_json()["data"]
    assert out == {"removed": [matching], "running": [], "missing": [mismatch]}
    assert get(client, f"/api/reports/{matching}").status_code == 404
    assert get(client, f"/api/reports/{mismatch}").status_code == 200


def test_the_common_templates_are_these_five(client, ctx):
    """UI redesign spec §9.1, §9.2: the templates page leads with the common ones, the weekly overview first (it
    joined them in stage 3b); the rest are by topic."""
    _lightweight(ctx)
    login(client)
    entries = get(client, "/api/reports/catalog").get_json()["data"]["entries"]
    assert all(e.get("tier") in ("common", "topic") for e in entries)
    assert sorted(e["report_type"] for e in entries if e.get("tier") == "common") == [
        "audit", "new_connections", "security_risk", "ven_status", "weekly_overview"]
    assert entries[0]["report_type"] == "weekly_overview" and entries[0]["mode"] == "on_demand"


def test_frontend_common_order_matches_the_catalog_definition():
    from illumio_ops.services.reports.views import COMMON

    source = (Path(__file__).resolve().parents[2] / "web/src/pages/reports/Reports.tsx").read_text(encoding="utf-8")
    match = re.search(r"const COMMON_ORDER = \[(.*?)\];", source, re.DOTALL)
    assert match is not None
    frontend = re.findall(r'"([a-z_]+)"', match.group(1))
    assert frontend == [report_type.value for report_type in COMMON]


# ── Rule Hit Count joined the policy usage report (stage 3b): nothing new of the type, the old ones still read ──

def test_a_rule_hit_count_report_cannot_be_asked_for(client, ctx):
    _configure(ctx)
    login(client)
    r = post(client, "/api/reports", {"report_type": "rule_hit_count"})
    err = r.get_json()["error"]
    assert r.status_code == 400 and err["message_key"] == "rpt_err_rhc_merged" and err["field"] == "report.report_type"
    assert get(client, "/api/reports").get_json()["data"]["total"] == 0  # refused, not a failed report left behind


def _old_rule_hit_count_report(ctx):
    now = datetime.now(UTC)
    with ctx.db() as conn:
        rid = store.insert(conn, report_type="rule_hit_count", params_json='{"report_type": "rule_hit_count"}',
                           status=ReportStatus.QUEUED, trigger="manual", schedule_id=None, pce_label="pce",
                           period_start=now, period_end=now, created_at=now)
        name = f"rule_hit_count-20261101-{rid}.html"
        store.finish(conn, rid, status=ReportStatus.DONE, at=now, files=[name], kpis=[],
                     conclusion="Provisioned enabled rules: 4.")
    out = ctx.paths.reports_dir / str(rid)
    out.mkdir(parents=True)
    (out / name).write_text("<html>old</html>", encoding="utf-8")
    return rid, name


def test_an_old_rule_hit_count_report_is_listed_opened_downloaded_and_deleted(client, ctx):
    _configure(ctx)
    login(client)
    rid, name = _old_rule_hit_count_report(ctx)
    other, _ = _old_rule_hit_count_report(ctx)
    listed = get(client, "/api/reports").get_json()["data"]["items"]
    assert [(i["id"], i["report_type"], i["status"]) for i in listed] == [
        (other, "rule_hit_count", "done"), (rid, "rule_hit_count", "done")]
    item = get(client, f"/api/reports/{rid}").get_json()["data"]
    assert item["files"] == [name] and item["conclusion"] == "Provisioned enabled rules: 4."
    down = get(client, f"/reports/files/{rid}/{name}")
    assert down.status_code == 200 and down.data == b"<html>old</html>"
    shown = get(client, f"/reports/view/{rid}/{name}")
    assert shown.status_code == 200 and "attachment" not in shown.headers.get("Content-Disposition", "")
    assert get(client, "/api/reports/catalog").status_code == 200
    assert delete(client, f"/api/reports/{rid}").status_code == 200
    gone = post(client, "/api/reports/bulk-delete", {"ids": [rid, other]}).get_json()["data"]
    assert gone == {"removed": [other], "running": [], "missing": [rid]}
    assert not (ctx.paths.reports_dir / str(other)).exists()
