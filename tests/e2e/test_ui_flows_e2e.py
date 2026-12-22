"""The places a task got stuck or lost what was typed (interface review of 2026-12-22, 6.22.1)."""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect

from tests.e2e.conftest import set_pce, sign_in


def _set(ctx, mutate):
    ctx.settings.update(ctx.settings.current().revision, mutate)


def _dialogs(page, *, accept):
    asked = []
    page.on("dialog", lambda d: (asked.append(d.message), d.accept() if accept else d.dismiss()))
    return asked


def test_a_new_installation_is_told_to_set_the_pce(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    setup = page.locator("[data-role=setup]")
    expect(setup).to_be_visible()  # not "no alerts in the last 7 days"
    expect(page.locator("[data-role=page-conclusion]")).to_have_count(0)
    page.goto(live_app.url + "/detect")
    expect(page.locator("[data-role=setup-banner] a")).to_have_attribute("href", "/system/pce")
    page.goto(live_app.url + "/system/pce")
    expect(page.locator("main input[name=url]")).to_be_visible()
    expect(page.locator("[data-role=setup-banner]")).to_have_count(0)  # the page it points at
    set_pce(live_app.ctx)
    page.goto(live_app.url + "/")
    expect(page.locator("[data-role=page-conclusion]")).to_be_visible()
    expect(setup).to_have_count(0)
    expect(page.locator("[data-role=no-channel] a")).to_have_attribute("href", "/alert-rules?tab=channels")
    _set(live_app.ctx, lambda d: d["alerts"]["channels"]["webhook"].update(enabled=True, url="https://hook.example"))
    page.reload()
    expect(page.locator("[data-role=page-conclusion]")).to_be_visible()
    expect(page.locator("[data-role=no-channel]")).to_have_count(0)


def test_its_own_alerts_are_shown_before_the_pce_is_set(context, live_app):
    from tests.e2e.test_alerts_e2e import seed

    seed(live_app.ctx)
    page = context.new_page()
    sign_in(page, live_app.url)
    expect(page.locator("[data-role=alert-list] tbody tr[data-row]")).to_have_count(1)
    page.click("[data-category=lateral]")  # none of these: the page and its filters stay
    expect(page.locator("[data-role=alert-list] tbody tr[data-row]")).to_have_count(0)
    expect(page.locator("[data-role=setup]")).to_have_count(0)
    expect(page.locator("[data-category=lateral]")).to_be_visible()


def test_every_way_off_a_changed_form_asks_once(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    asked = _dialogs(page, accept=False)
    page.goto(live_app.url + "/system/pce")
    page.fill("main input[name=org_id]", "77")
    page.click(".subnav a[href='/system/display']")
    page.click("main .shell-banner a")
    page.click(".sidenav .nav-item[data-nav='/reports']")
    assert len(asked) == 3 and urlparse(page.url).path == "/system/pce"
    assert page.input_value("main input[name=org_id]") == "77"
    page.fill("main input[name=org_id]", "")  # as it was loaded: nothing to lose, nothing asked
    page.click(".subnav a[href='/system/display']")
    expect(page.locator("main select[name=language]")).to_be_visible()
    assert len(asked) == 3


def test_the_tabs_of_a_page_ask_too(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    asked = _dialogs(page, accept=False)
    page.goto(live_app.url + "/alert-rules?tab=channels")
    page.locator("main input[type=checkbox]").first.check()
    page.click("[data-tab=rules]")
    assert len(asked) == 1 and parse_qs(urlparse(page.url).query)["tab"] == ["channels"]
    page.locator("main input[type=checkbox]").first.uncheck()
    page.click("[data-tab=rules]")
    page.click("a[href='/alert-rules?rule=new']")
    page.fill("[data-role=rule-form] input[name=name]", "Half written")
    page.click("[data-tab=channels]")
    page.locator("[data-role=notify-channels] a").click()
    page.locator(".rules-edit-cell a").first.click()
    assert len(asked) == 4  # once each: the links do not ask a second time on their own
    assert page.input_value("[data-role=rule-form] input[name=name]") == "Half written"


def test_a_report_card_opens_its_own_schedule(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(live_app.url + "/reports")
    page.locator("a[href='/reports?tab=schedules&new=audit']").click()
    editor = page.locator("[data-role=schedule-editor]")
    expect(editor.locator("select[name=report_type]")).to_have_value("audit")
    expect(editor.locator("input[name=name]")).not_to_have_value("")
    expect(editor.locator("input[name=email]")).not_to_be_checked()  # no mail server is set
    expect(page).to_have_url(live_app.url + "/reports?tab=schedules")
    editor.get_by_role("button", name="Cancel").click()
    page.reload()
    expect(page.get_by_role("button", name="Add a schedule")).to_be_visible()
    expect(editor).to_have_count(0)


def test_an_alert_leads_to_its_rule(context, live_app):
    from tests.e2e.test_alerts_e2e import seed

    seed(live_app.ctx)
    page = context.new_page()
    sign_in(page, live_app.url)
    link = page.locator("[data-role=alert-detail-pane] [data-role=open-rule]")
    expect(link).to_be_visible()
    rule_id = parse_qs(urlparse(link.get_attribute("href")).query)["rule"][0]
    link.click()
    form, gone = page.locator("[data-role=rule-form]"), page.locator("[data-role=rule-gone]")
    expect(form.or_(gone).first).to_be_visible()
    known = {r.id for r in live_app.ctx.settings.current().alerts.rules}
    assert (form.count() == 1) == (rule_id in known) and (gone.count() == 1) == (rule_id not in known)
