"""A settings form and whoever else saves meanwhile (web/src/shell/savedForm.tsx), on the display and report settings."""
import pytest

from tests.e2e.conftest import sign_in

ZONE = "input[name=timezone]"


def _display(page, live_app):
    sign_in(page, live_app.url)
    page.goto(live_app.url + "/system/display")
    page.wait_for_selector(ZONE)


def _elsewhere(live_app, change):
    """Somebody else's save, from another browser."""
    s = live_app.ctx.settings
    s.update(s.current().revision, change)


def _save(page):
    page.click("form.card button[type=submit]")


def test_a_save_goes_on_over_somebody_elses_save_of_something_else(context, live_app):
    page = context.new_page()
    _display(page, live_app)
    page.fill(ZONE, "Asia/Tokyo")
    _elsewhere(live_app, lambda d: d["siem"].update(backlog_warn_rows=7777))  # the settings file has one revision
    _save(page)
    page.wait_for_selector("form.card .form-ok")
    s = live_app.ctx.settings.current()
    assert s.display.timezone == "Asia/Tokyo" and s.siem.backlog_warn_rows == 7777
    assert page.locator("[data-role=conflict]").count() == 0


def test_what_only_the_other_changed_on_this_page_is_kept(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(live_app.url + "/reports?tab=settings")
    page.fill("input[name=gui_external_url]", "https://ops.example.com")
    _elsewhere(live_app, lambda d: d["reports"].update(retention_days=41))
    page.click("[data-role=report-settings] form button[type=submit]")
    page.wait_for_selector("[data-role=report-settings] .form-ok")
    r = live_app.ctx.settings.current().reports
    assert (r.gui_external_url, r.retention_days) == ("https://ops.example.com", 41)
    assert "41" in page.inner_text("[data-role=report-retention]")


def _both(page, live_app):
    _display(page, live_app)
    page.fill(ZONE, "Asia/Tokyo")
    _elsewhere(live_app, lambda d: d["display"].update(timezone="Asia/Seoul"))
    _save(page)
    page.wait_for_selector("[data-role=conflict]")
    assert "Asia/Seoul" in page.inner_text("[data-role=conflict]")
    assert page.locator(ZONE).input_value() == "Asia/Tokyo"  # nothing typed is lost before it is asked
    assert live_app.ctx.settings.current().display.timezone == "Asia/Seoul"


def test_a_value_both_changed_is_asked_about_mine(context, live_app):
    page = context.new_page()
    _both(page, live_app)
    page.click("[data-role=conflict-mine]")
    page.wait_for_selector("form.card .form-ok")
    assert live_app.ctx.settings.current().display.timezone == "Asia/Tokyo"


def test_keeping_mine_is_followed_by_what_follows_a_save(context, live_app):
    """The times on the page went on in the zone before."""
    page = context.new_page()
    _both(page, live_app)
    with page.expect_response("**/api/auth/me"):
        page.click("[data-role=conflict-mine]")
    page.wait_for_selector("form.card .form-ok")
    page.goto(live_app.url + "/investigate")
    page.wait_for_selector("[data-role=wb-range]")
    assert "Asia/Tokyo" in page.inner_text("[data-role=wb-range]")


def test_a_value_both_changed_is_asked_about_theirs(context, live_app):
    page = context.new_page()
    _both(page, live_app)
    page.click("[data-role=conflict-theirs]")
    assert page.locator(ZONE).input_value() == "Asia/Seoul" and page.locator("[data-role=conflict]").count() == 0
    assert page.locator("[data-role=unsaved-bar]").count() == 0
    page.fill(ZONE, "Asia/Tokyo")
    _save(page)
    page.wait_for_selector("form.card .form-ok")
    assert live_app.ctx.settings.current().display.timezone == "Asia/Tokyo"


LANGUAGE = "form.card select[name=language]"


def test_keeping_mine_keeps_what_only_the_other_changed(context, live_app):
    page = context.new_page()
    _display(page, live_app)
    page.fill(ZONE, "Asia/Tokyo")
    _elsewhere(live_app, lambda d: d["display"].update(timezone="Asia/Seoul", language="zh_TW"))
    _save(page)
    page.wait_for_selector("[data-role=conflict]")
    assert page.locator(LANGUAGE).input_value() == "zh_TW"  # shown before anything is chosen
    assert page.locator("form.card button[type=submit]").is_disabled()  # saving again is no answer
    with page.expect_response(lambda r: r.url.endswith("/api/system/display") and r.request.method == "PUT"):
        page.click("[data-role=conflict-mine]")
    d = live_app.ctx.settings.current().display
    assert (d.timezone, d.language.value) == ("Asia/Tokyo", "zh_TW")
    page.wait_for_selector("[data-role=conflict]", state="detached")
    assert page.locator(LANGUAGE).input_value() == "zh_TW" and page.locator("[data-role=unsaved-bar]").count() == 0


@pytest.mark.parametrize(("answer", "zone"), [("mine", "Asia/Tokyo"), ("theirs", "Asia/Seoul")])
def test_what_is_changed_before_the_question_is_answered_stays(context, live_app, answer, zone):
    page = context.new_page()
    _both(page, live_app)
    page.select_option(LANGUAGE, "zh_TW")
    with page.expect_response(lambda r: r.url.endswith("/api/system/display") and r.request.method == "PUT"):
        page.click(f"[data-role=conflict-{answer}]")
        if answer == "theirs":
            assert page.locator(ZONE).input_value() == zone
            _save(page)
    d = live_app.ctx.settings.current().display
    assert (d.timezone, d.language.value) == (zone, "zh_TW")


def test_what_is_typed_while_a_save_is_under_way_stays_and_is_not_saved_yet(context, live_app):
    page = context.new_page()
    _display(page, live_app)
    held = []
    page.route("**/api/system/display", lambda r: held.append(r) if r.request.method != "GET" else r.continue_())
    page.fill(ZONE, "Asia/Tokyo")
    _save(page)
    while not held:
        page.wait_for_timeout(20)
    page.locator("form.card").evaluate("f => f.requestSubmit()")  # pressed again: one save at a time
    page.fill(ZONE, "Asia/Seoul")
    held[0].continue_()
    page.wait_for_selector("form.card button[type=submit]:not([disabled])")
    assert page.locator(ZONE).input_value() == "Asia/Seoul"
    assert page.locator("[data-role=unsaved-bar]").is_visible() and page.locator("form.card .form-ok").count() == 0
    assert live_app.ctx.settings.current().display.timezone == "Asia/Tokyo" and len(held) == 1


def test_a_refused_value_is_tied_to_its_field(context, live_app):
    page = context.new_page()
    _display(page, live_app)
    page.fill(ZONE, "Mars/Base")
    _save(page)
    page.wait_for_selector(".field-error")
    box = page.locator(ZONE)
    assert box.get_attribute("aria-invalid") == "true"
    assert page.locator(f"#{box.get_attribute('aria-describedby')}").inner_text() == page.inner_text(".field-error")
