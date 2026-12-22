"""Home focus list in a browser (P6b): items with their reason and where they lead; not computed is said."""
from datetime import UTC, datetime

from playwright.sync_api import expect

from illumio_ops.store.flowdb import analysis
from tests.e2e.conftest import sign_in
from tests.e2e.test_alerts_e2e import seed


def test_focus_not_computed_then_items(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/detect")
    expect(page.locator("[data-role=focus-not-computed]")).to_have_count(1)

    now = datetime.now(UTC)
    item = {"kind": "tamper", "fingerprint": "tamper|/orgs/1/workloads/w1", "severity": "high", "critical_asset": False,
            "confidence": "high", "title_key": "focus_title_tamper", "why_key": "focus_why_tamper",
            "params": {"host": "web01", "count": 4, "pattern": "burst"},
            "action": {"target": "host", "segment": None, "host_key": "/orgs/1/workloads/w1"}, "score": 3.0,
            "first_seen": now.isoformat(), "new_this_week": True, "weeks_persisting": 0}
    with live_app.ctx.flows().connect() as conn:
        analysis.write_result(conn, "focus", params={}, result={
            "computed_at": now.isoformat(), "items": [item], "sources_status": {"exposure": "error: Boom", "tamper": "ok"},
            "detections": {"total": 0, "considered": 0}, "traffic_computed_at": None}, at=now)
        conn.commit()
    page.reload()
    entry = page.locator(".focus-item[data-kind=tamper]")
    expect(entry).to_have_count(1)
    assert "web01" in entry.inner_text() and "(burst)" not in entry.inner_text()  # the pattern is words
    assert entry.locator("[data-role=focus-link]").get_attribute("href").startswith("/hosts?key=")
    expect(page.locator("[data-role=focus-sources] li")).to_have_count(1)  # the failed exposure source is said


def test_long_list_shows_the_top_first(context, live_app):
    """Lab acceptance 2026-10-30: 117 items (102 detections) listed at once; the top 10 come first, the rest on
    request, and the page says how many there are."""
    now = datetime.now(UTC)
    items = [{"kind": "pivot_host", "fingerprint": f"pivot|{i}", "severity": "medium", "critical_asset": False,
              "confidence": "high", "title_key": "focus_title_pivot_host", "why_key": "focus_why_pivot",
              "params": {"host": f"h{i}", "reach": 5, "assets": 2},
              "action": {"target": "alerts", "segment": None, "host_key": None}, "score": 1.0,
              "first_seen": now.isoformat(), "new_this_week": True, "weeks_persisting": 0} for i in range(12)]
    with live_app.ctx.flows().connect() as conn:
        analysis.write_result(conn, "focus", params={}, result={
            "computed_at": now.isoformat(), "items": items, "sources_status": {},
            "detections": {"total": 12, "considered": 12}, "traffic_computed_at": None}, at=now)
        conn.commit()
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/detect")
    expect(page.locator("[data-role=focus] .focus-item")).to_have_count(10)
    page.click("[data-role=focus-more]")
    expect(page.locator("[data-role=focus] .focus-item")).to_have_count(12)


def _write(live_app, *, at, items=(), detections=None):
    with live_app.ctx.flows().connect() as conn:
        analysis.write_result(conn, "focus", params={}, result={
            "computed_at": at.isoformat(), "items": list(items), "sources_status": {},
            "detections": detections or {"total": 0, "considered": 0}, "traffic_computed_at": None}, at=at)
        conn.commit()


def test_stale_empty_list_is_not_all_clear(context, live_app):
    """Final review #6: an empty list the hourly run stopped updating is not "nothing to look at"."""
    from datetime import timedelta
    _write(live_app, at=datetime.now(UTC) - timedelta(hours=3), detections={"total": 600, "considered": 500})
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/detect")
    expect(page.locator("[data-role=focus-detections-capped]")).to_have_count(1)  # final review #7
    expect(page.locator("[data-role=focus] p.muted")).to_have_count(0)


def test_page_mounted_once_when_languages_differ(context, live_app):
    """Lab acceptance 2026-10-30 (P6c): with the browser in English and the display language Chinese, the shell drew
    the page in English and mounted it again once the Chinese words arrived — every first query ran twice, and an
    action started on the first mount (the lateral page's compute) lost its answer."""
    live_app.ctx.settings.update(live_app.ctx.settings.current().revision,
                                 lambda d: d["display"].update(language="zh_TW"))
    page = context.new_page()
    sign_in(page, live_app.url)
    asked = []
    page.on("request", lambda r: asked.append(r.url) if r.url.endswith("/api/lateral") else None)
    page.goto(f"{live_app.url}/lateral")
    expect(page.locator("h1")).to_have_text("偵測")
    page.wait_for_timeout(1000)
    assert len(asked) == 1


def test_late_browser_dictionary_does_not_stick_on_loading(context, live_app):
    """Final review #1: the browser-language dictionary answering after the display language's left the page on
    the loading screen for good."""
    live_app.ctx.settings.update(live_app.ctx.settings.current().revision,
                                 lambda d: d["display"].update(language="zh_TW"))
    page = context.new_page()
    sign_in(page, live_app.url)
    page.add_init_script("try { localStorage.clear() } catch (e) {}")
    held = []
    page.route("**/api/i18n/en", lambda route: held.append(route))
    page.goto(f"{live_app.url}/lateral")
    expect(page.locator("h1")).to_have_text("偵測")
    assert held
    for r in held:
        r.continue_()
    page.wait_for_timeout(1000)
    expect(page.locator("h1")).to_have_text("偵測")


def test_severe_risks_are_pointed_at_from_the_alerts_page(context, live_app):
    """.106, 2026-12-22: the alerts page said "critical 0" while six critical risks stood at the foot of this one."""
    now = datetime.now(UTC)
    seed(live_app.ctx)  # with no alert and no PCE set, the page is the setup steps
    _write(live_app, at=now, items=[{
        "kind": "foothold", "fingerprint": "f|1", "severity": "critical", "critical_asset": False, "confidence": "high",
        "title_key": "focus_title_tamper", "why_key": "focus_why_tamper",
        "params": {"host": "web01", "count": 4, "pattern": "burst"},
        "action": {"target": "host", "segment": None, "host_key": "/orgs/1/workloads/w1"}, "score": 3.0,
        "first_seen": now.isoformat(), "new_this_week": True, "weeks_persisting": 0}])
    page = context.new_page()
    sign_in(page, live_app.url)
    said = page.locator("[data-role=attention-counts]")
    expect(said).to_contain_text("1 Critical")
    said.locator("a").click()
    expect(page.locator("[data-role=focus] .focus-item")).to_have_count(1)
    expect(page.locator("[data-role=page-toc] a[href$='#attention']")).to_have_count(1)
    order = page.locator("[data-role=lateral] > .card").evaluate_all("els => els.map(e => e.id)")
    assert order.index("attention") == order.index("lat-detections") + 1
