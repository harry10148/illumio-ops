"""The settings pages behave alike: a change not saved is said wherever the page is scrolled, a save is answered, and
what is folded opens when it needs the reader."""
from playwright.sync_api import expect

from tests.e2e.conftest import sign_in

BAR = "[data-role=unsaved-bar]"


def test_a_change_far_from_the_save_button_can_be_saved_from_the_bar(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/system/lateral")
    field = page.locator("input[name=environment_label_key]")
    expect(field).to_have_value("env")
    expect(page.locator(BAR)).to_have_count(0)
    field.fill("stage")
    page.locator("main").evaluate("m => { m.scrollTop = 0; }")
    expect(page.locator(BAR)).to_be_in_viewport()
    page.locator(BAR).get_by_role("button", name="Save changes").click()
    expect(page.locator("[data-role=lateral-settings] .form-ok")).to_be_in_viewport()  # the answer is brought into view
    expect(page.locator(BAR)).to_have_count(0)
    assert live_app.ctx.settings.current().lateral.environment_label_key == "stage"


def test_the_bar_has_no_second_button_beside_the_form_s_own(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/system/display")
    page.locator("input[name=timezone]").fill("Asia/Tokyo")
    expect(page.locator(BAR)).to_be_visible()
    expect(page.locator(f"{BAR} button")).to_have_count(0)
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator(".subnav a[href='/system/logs']").click()
    expect(page.locator(BAR)).to_have_count(0)  # left with the form


def test_certificate_settings_say_they_were_saved(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/system/tls")
    days = page.locator("input[name=validity_days]")
    days.fill("300")
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.locator("form .form-ok")).to_have_text("Saved.")
    expect(days).to_have_value("300")
    days.fill("301")
    expect(page.locator("form .form-ok")).to_have_count(0)  # no longer what is saved
    expect(page.locator("[data-role=tls-ca] input[name=cn]")).to_be_hidden()


def test_a_channel_that_is_off_is_folded_and_opens_when_turned_on_or_refused(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/alert-rules?tab=channels")
    card = page.locator("[data-channel=teams]")
    url = card.locator("input[name=teams_webhook_url]")
    expect(url).to_be_hidden()
    card.locator("input[name=teams_enabled]").check()
    expect(url).to_be_visible()
    url.fill("https://example.com/hook")
    card.locator("input[name=teams_enabled]").uncheck()
    page.locator("[data-role=channels] button[type=submit]").click()
    expect(page.locator("[data-role=channels] .form-ok")).to_be_visible()
    page.reload()
    expect(url).to_be_hidden()
    expect(card.locator("summary")).to_contain_text("filled in, turned off")
    line = page.locator("[data-channel=line]")
    line.locator("summary").click()
    line.locator("input[name=line_target_id]").fill("U1")  # half of what it needs
    page.locator("[data-role=channels] button[type=submit]").click()
    expect(page.locator("[data-role=channels] .form-ok")).to_be_visible()
    page.reload()
    expect(line.locator("summary")).to_have_text("Settings and test")


def test_a_test_answers_outside_what_is_folded(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.route("**/api/system/channels/test-all", lambda route: route.fulfill(json={
        "ok": True, "error": None, "data": {"results": [{"channel": "teams", "ok": False, "error": "refused"}]}}))
    page.goto(f"{live_app.url}/alert-rules?tab=channels")
    page.locator("[data-role=test-all]").click()
    expect(page.locator("[data-channel=teams] input[name=teams_webhook_url]")).to_be_hidden()
    expect(page.locator("[data-channel=teams] [data-role=test-result]")).to_be_visible()


def test_a_field_refused_in_a_folded_part_is_shown(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/system/pce")
    more = page.locator("[data-role=pce-more]")
    timeout = more.locator("input[name=events_timeout]")
    expect(timeout).to_be_hidden()
    more.locator("summary").click()
    timeout.fill("2")  # less than the field takes: the browser refuses it before anything is sent
    more.locator("summary").click()
    expect(timeout).to_be_hidden()
    page.get_by_role("button", name="Save", exact=True).click()
    expect(timeout).to_be_visible()
    expect(timeout).to_be_focused()


def test_a_second_refusal_opens_the_folded_part_again(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/system/pce")
    page.locator("input[name=url]").fill("https://pce.example.com:8443")
    page.locator("input[name=org_id]").fill("1")
    more = page.locator("[data-role=pce-more]")
    console = more.locator("input[name=console_url]")
    more.locator("summary").click()
    console.fill("https://console.example")
    page.route("**/api/system/pce", lambda route: route.fulfill(status=400, json={
        "ok": False, "data": None, "error": {"code": "invalid_input", "message_key": "err_invalid_input", "params": {},
                                             "field": "pce.console_url"}})
               if route.request.method == "PUT" else route.continue_())
    for _ in range(2):
        more.locator("summary").click()
        expect(console).to_be_hidden()
        page.get_by_role("button", name="Save", exact=True).click()
        expect(more.locator(".field-error")).to_be_visible()


def test_the_bar_does_not_save_while_the_form_cannot(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/system/lateral")
    page.locator("input[name=environment_label_key]").fill("stage")
    page.locator("main").evaluate("m => { m.scrollTop = 0; }")
    sent = []
    held = []
    page.route("**/api/system/lateral", lambda route: (sent.append(route.request.method), held.append(route))
               if route.request.method == "PUT" else route.continue_())
    save = page.locator(BAR).get_by_role("button", name="Save changes")
    save.click()
    page.wait_for_timeout(200)
    page.locator("main").evaluate("m => { m.scrollTop = 0; }")
    save.click()
    page.wait_for_timeout(200)
    assert sent == ["PUT"]
    held[0].continue_()
