"""Reports whose file is gone, and a list page past the last (6.31.0, phone B10, review C06)."""
from datetime import UTC, datetime

from illumio_ops.domain.values import ReportType
from illumio_ops.services.reports import generate, views
from illumio_ops.services.reports.registry import ReportParams
from illumio_ops.store import reports as store

from .conftest import LOCAL, login


def _configure(ctx):
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["pce"].update(
        url="https://pce.example.com:8443", org_id="1", api_key="k", api_secret="s"))


def _done(ctx):
    rid = generate.enqueue(ctx, ReportParams(report_type=ReportType.NEW_CONNECTIONS), trigger="manual",
                           schedule_id=None, now=datetime.now(UTC))
    generate.run_queued(ctx)
    return rid


def test_a_gone_file_is_said_in_the_list_and_on_a_page_of_its_own(client, ctx):
    _configure(ctx)
    login(client)
    rid = _done(ctx)
    with ctx.db() as conn:
        html = next(f for f in store.get(conn, rid).files if f.endswith(".html"))
    assert views.get_report(ctx, rid).missing_files == []
    (ctx.paths.reports_dir / str(rid) / html).unlink()
    item = client.get(f"/api/reports/{rid}", environ_overrides=LOCAL).get_json()["data"]
    assert item["status"] == "done" and item["missing_files"] == [html]
    for route in ("files", "view"):
        r = client.get(f"/reports/{route}/{rid}/{html}", environ_overrides=LOCAL)
        assert r.status_code == 404 and r.mimetype == "text/html"
        body = r.get_data(as_text=True)
        assert "not there" in body and f'href="/reports?tab=produced&amp;id={rid}"' in body
        assert html not in body  # the name from the address is not repeated
        assert "style-src 'unsafe-inline'" in r.headers["Content-Security-Policy"]
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["display"].update(language="zh_TW"))
    r = client.get(f"/reports/files/{rid}/{html}", environ_overrides=LOCAL)
    assert "找不到這份報表的檔案" in r.get_data(as_text=True) and 'lang="zh-Hant"' in r.get_data(as_text=True)


def test_a_page_past_the_last_is_the_last(client, ctx):
    login(client)
    _done(ctx)
    page = client.get("/api/reports?page=5", environ_overrides=LOCAL).get_json()["data"]
    assert page["page"] == 1 and len(page["items"]) == 1
