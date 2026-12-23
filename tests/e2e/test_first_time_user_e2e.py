"""What a first-time user ran into on 2026-12-23 (6.30.0), in a browser: the language of a new install, a frame that
says no PCE is set, finding an alert by a name, a wrong webhook address, when a job last failed, why an operation did
not go through."""
from datetime import UTC, datetime, timedelta

import pytest
from playwright.sync_api import expect

from illumio_ops.services import operator_log
from illumio_ops.store.job_health import record_finish, record_start
from tests.e2e.conftest import no_horizontal_overflow, set_pce, sign_in
from tests.e2e.test_alerts_e2e import _about, seed


@pytest.mark.parametrize(("locale", "language", "title"), [("zh-TW", "zh_TW", "告警"), ("en-US", "en", "Alerts")])
def test_a_new_install_stays_in_the_language_of_its_sign_in_page(browser, live_app, locale, language, title):
    context = browser.new_context(locale=locale)
    try:
        page = context.new_page()
        sign_in(page, live_app.url)
        expect(page.locator("h1")).to_have_text(title)
        expect(page.locator("[data-role=setup-language] a")).to_have_attribute("href", "/system/display")
        assert live_app.ctx.settings.current().display.language.value == language
    finally:
        context.close()


def test_the_frame_says_that_no_pce_is_set(context, live_app):
    for job in ("collect_traffic", "collect_events", "collect_inventory"):
        with live_app.ctx.db() as conn:
            record_start(conn, job, datetime.now(UTC))
            record_finish(conn, job, datetime.now(UTC), None)  # what the jobs of an install without a PCE do
    page = context.new_page()
    sign_in(page, live_app.url)
    state = page.locator(".nav-status-collection")
    expect(state).to_have_text("PCE not set up yet")
    expect(state).to_have_attribute("data-tone", "muted")


def test_an_alert_is_found_by_a_name_in_it(context, narrow_context, live_app):
    set_pce(live_app.ctx)
    seed(live_app.ctx)
    _about(live_app.ctx, [("ip:10.0.0.9", "source"), ("ip:10.0.0.7", "destination")])
    page = context.new_page()
    sign_in(page, live_app.url)
    rows = page.locator("[data-role=alert-list] [data-alert-id]")
    expect(rows).to_have_count(2)
    box = page.locator("[data-role=alert-filters] input[name=text]")
    box.fill("10.0.0.7")
    box.press("Enter")
    expect(rows).to_have_count(1)
    assert "text=10.0.0.7" in page.url
    page.locator("[data-role=alert-view]").get_by_text("By host").click()
    expect(page.locator("[data-role=alert-host-list] tbody tr")).to_have_count(1)
    page.go_back()
    expect(rows).to_have_count(1)
    box.fill("nobody")
    box.press("Enter")
    expect(page.locator("[data-role=alert-list]")).to_contain_text("No alert in this period and these filters says “nobody”.")
    box.fill("")  # emptied: everything again, without a click
    expect(rows).to_have_count(2)
    page.go_back()  # the box says what the list was searched for
    expect(page.locator("[data-role=alert-list]")).to_contain_text("“nobody”")
    expect(box).to_have_value("nobody")
    page.goto(f"{live_app.url}/?text=10.0.0.7")
    expect(box).to_have_value("10.0.0.7")
    expect(rows).to_have_count(1)
    small = narrow_context.new_page()
    sign_in(small, live_app.url)
    expect(small.locator("[data-role=alert-filters] input[name=text]")).to_be_visible()
    assert no_horizontal_overflow(small)


def test_a_webhook_address_that_cannot_be_used_says_why_beside_its_channel(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/alert-rules?tab=channels")
    expect(page.locator("[data-role=no-gui-link]")).to_contain_text("Alert messages carry no link back")
    card = page.locator("[data-channel=webhook]")
    card.locator("input[name=webhook_enabled]").check()
    card.locator("input[name=webhook_url]").fill("http://plain.example/x")
    card.get_by_role("button", name="Send a test").click()
    said = "URL: Enter a full address starting with https://."
    expect(card.locator("[data-role=test-result]")).to_have_text(f"Not sent. {said}")
    page.locator("[data-role=channels] button[type=submit]").click()
    expect(card.locator("[role=alert]")).to_have_text(said)


def test_the_jobs_page_says_when_a_job_last_failed(context, live_app):
    at = datetime(2026, 12, 20, 3, 11, tzinfo=UTC)
    live_app.ctx.settings.update(live_app.ctx.settings.current().revision, lambda d: d["display"].update(timezone="UTC"))
    with live_app.ctx.db() as conn:
        for t, error in ((at, "PceTransportError: dns"), (at + timedelta(minutes=5), None)):
            record_start(conn, "collect_events", t)
            record_finish(conn, "collect_events", t, error)
        record_start(conn, "collect_traffic", at)
        record_finish(conn, "collect_traffic", at, None)
        record_start(conn, "collect_inventory", at)
        record_finish(conn, "collect_inventory", at, None)
        conn.execute("UPDATE job_health SET failures = 3 WHERE job_id = 'collect_inventory'")  # from before 6.30.0
        conn.commit()
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/system/jobs")
    cell = page.locator("tr[data-job=collect_events] [data-role=job-failures]")
    expect(cell).to_contain_text("2026-12-20 03:11:00")
    expect(cell).to_contain_text("PceTransportError: dns")
    expect(cell).to_contain_text("1 of 2 runs since the install")
    expect(page.locator("tr[data-job=collect_traffic] [data-role=job-failures]")).to_contain_text("None")
    expect(page.locator("tr[data-job=collect_inventory] [data-role=job-failures]")).to_contain_text("Before the time was recorded")


def test_the_operator_log_says_why_something_did_not_go_through(context, live_app):
    ctx = live_app.ctx
    operator_log.record(ctx, "system.channels.update", actor="ann", outcome="refused", reason="invalid_settings",
                        said=operator_log.Said(message_key="err_v_max", params={"max": "300"}, field="x"))
    operator_log.record(ctx, "system.channels.test", actor="ann", outcome="failed", reason="HTTP 500")
    operator_log.record(ctx, "reports.generate", actor="ann")
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/system/operations")
    why = page.locator("[data-role=ops-why]")
    expect(why).to_have_count(2)
    expect(why.nth(0)).to_have_text("HTTP 500")
    expect(why.nth(1)).to_contain_text("300")
    expect(page.locator("[data-action='reports.generate']")).to_have_text("Report requested")
