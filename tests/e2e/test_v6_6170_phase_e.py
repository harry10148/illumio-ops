"""Regression coverage for phase E request and unsaved-form guards."""
from __future__ import annotations

import re

from playwright.sync_api import expect

from tests.e2e.conftest import sign_in


def test_second_siem_save_click_does_not_send_another_request(live_app, context):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(live_app.url + "/siem")
    save = page.locator('[data-role="siem-settings"] button[type="submit"]')
    expect(save).to_be_enabled()
    page.locator('input[name="siem_enabled"]').click()
    held = []
    requests = []
    page.on("request", lambda request: requests.append(request) if request.url.endswith("/api/siem/settings") else None)
    page.route("**/api/siem/settings", lambda route: held.append(route))
    save.dblclick()
    page.wait_for_timeout(100)
    expect(save).to_be_disabled()
    assert len(requests) == 1
    held[0].continue_()
    expect(save).to_be_enabled()
    assert len(requests) == 1


def test_dirty_siem_navigation_can_be_declined(live_app, context):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(live_app.url + "/siem")
    page.locator('[data-role="siem-settings"] details summary').click()
    page.locator('input[name="siem_tick_seconds"]').fill("31")
    page.once("dialog", lambda dialog: dialog.dismiss())
    page.locator('.sidenav .nav-item[data-nav="/fleet"]').click()
    expect(page.locator("[data-role=siem-settings]")).to_have_count(1)
    assert page.url.endswith("/siem")


def _changed_siem_form(page, base_url):
    """The host list, then the SIEM page with a changed field: one step back leaves the form."""
    sign_in(page, base_url)
    page.locator('.sidenav .nav-item[data-nav="/fleet"]').click()
    expect(page.locator("[data-role=fleet-list]")).to_be_visible()
    page.locator('.sidenav .nav-item[data-nav="/siem"]').click()
    page.locator('[data-role="siem-settings"] details summary').click()
    page.locator('input[name="siem_tick_seconds"]').fill("31")


def test_back_from_a_changed_form_asks_and_no_keeps_it(live_app, context):
    page = context.new_page()
    _changed_siem_form(page, live_app.url)
    asked = []
    page.on("dialog", lambda dialog: (asked.append(dialog.message), dialog.dismiss()))
    for times in (1, 2):  # the second one too: the first "no" must leave the history as it was
        page.evaluate("history.back()")
        page.wait_for_timeout(300)
        assert len(asked) == times
        expect(page).to_have_url(live_app.url + "/siem")
        expect(page.locator('input[name="siem_tick_seconds"]')).to_have_value("31")


def test_back_from_a_changed_form_leaves_on_yes_and_forward_works(live_app, context):
    page = context.new_page()
    _changed_siem_form(page, live_app.url)
    asked = []
    page.on("dialog", lambda dialog: (asked.append(dialog.message), dialog.accept()))
    page.evaluate("history.back()")
    expect(page.locator("[data-role=fleet-list]")).to_be_visible()
    page.evaluate("history.forward()")
    expect(page.locator("[data-role=siem-settings]")).to_be_visible()
    assert len(asked) == 1  # nothing is unsaved any more


def test_forward_and_a_jump_of_two_are_undone_in_full(live_app, context):
    page = context.new_page()
    sign_in(page, live_app.url)
    for path in ("/fleet", "/siem", "/fleet"):
        page.locator(f'.sidenav .nav-item[data-nav="{path}"]').click()
        expect(page).to_have_url(live_app.url + path)
    page.evaluate("history.back()")
    page.locator('[data-role="siem-settings"] details summary').click()
    page.locator('input[name="siem_tick_seconds"]').fill("31")
    asked = []
    page.on("dialog", lambda dialog: (asked.append(dialog.message), dialog.dismiss()))
    for step in (1, -2):
        page.evaluate(f"history.go({step})")
        page.wait_for_timeout(300)
        expect(page).to_have_url(live_app.url + "/siem")
        expect(page.locator('input[name="siem_tick_seconds"]')).to_have_value("31")
    assert len(asked) == 2


def test_forward_is_undone_after_a_jump_on_the_page(live_app, context):
    """The skip link makes a history entry the router did not number."""
    page = context.new_page()
    sign_in(page, live_app.url)
    page.locator('.sidenav .nav-item[data-nav="/siem"]').click()
    expect(page.locator("[data-role=siem-settings]")).to_be_visible()
    page.locator(".skip-link").focus()
    page.keyboard.press("Enter")
    expect(page).to_have_url(live_app.url + "/siem#main-content")
    page.locator('.sidenav .nav-item[data-nav="/fleet"]').click()
    expect(page.locator("[data-role=fleet-list]")).to_be_visible()
    page.evaluate("history.back()")
    page.locator('[data-role="siem-settings"] details summary').click()
    page.locator('input[name="siem_tick_seconds"]').fill("31")
    asked = []
    page.on("dialog", lambda dialog: (asked.append(dialog.message), dialog.dismiss()))
    for step in (1, -2):
        page.evaluate(f"history.go({step})")
        page.wait_for_timeout(300)
        expect(page).to_have_url(live_app.url + "/siem#main-content")
        expect(page.locator('input[name="siem_tick_seconds"]')).to_have_value("31")
    assert len(asked) == 2


def test_fleet_search_waits_for_typing_to_pause(live_app, context):
    page = context.new_page()
    sign_in(page, live_app.url)
    with page.expect_response("**/api/fleet/hosts*"):  # the page's own first read is not one of the search's
        page.goto(live_app.url + "/fleet")
    page.locator('[data-role="fleet-list"]').wait_for()
    requests = []
    page.on("request", lambda request: requests.append(request) if request.url.startswith(live_app.url + "/api/fleet/hosts") else None)
    search = page.locator('[data-role="fleet-find"] input[name="q"]')
    search.fill("")
    search.type("db", delay=40)
    page.wait_for_timeout(450)
    assert len(requests) == 1


def test_alert_auto_selection_replaces_history(context, live_app):
    from tests.e2e.test_alerts_e2e import seed

    seed(live_app.ctx)
    page = context.new_page()
    sign_in(page, live_app.url)
    page.click(".sidenav .nav-item[data-nav='/fleet']")
    expect(page.locator("[data-role=fleet-list]")).to_be_visible()
    page.click("nav >> text=Alerts")
    expect(page.locator("[data-role=alerts-home]")).to_be_visible()
    expect(page).to_have_url(re.compile(r"\?(.*&)?alert=\d+"))  # the alerts home is "/"; the selection is in the URL
    page.go_back()
    expect(page.locator("[data-role=fleet-list]")).to_be_visible()


def test_latest_alert_filter_response_wins(context, live_app):
    from illumio_ops.domain.values import Severity
    from tests.e2e.test_alerts_e2e import seed

    seed(live_app.ctx, severity=Severity.HIGH)
    critical_id = seed(live_app.ctx, severity=Severity.CRITICAL, subject="critical_disk")
    page = context.new_page()
    sign_in(page, live_app.url)
    page.click("nav >> text=Alerts")
    expect(page.locator("[data-role=alert-list] tbody tr[data-row]")).to_have_count(2)
    delayed = []
    # a predicate, not a glob: in a glob "?" is a wildcard, not the query's "?"
    page.route(lambda url: "/api/alerts?" in url and "severity=high" in url, lambda route: delayed.append(route))
    with page.expect_request(lambda request: request.url.startswith(live_app.url + "/api/alerts?")
                             and "severity=high" in request.url):
        page.locator('[data-kpi="high"]').click()
    for _ in range(40):  # the route handler runs when the event loop turns, after the request event
        if delayed:
            break
        page.wait_for_timeout(50)
    assert len(delayed) == 1
    page.locator('[data-kpi="high"]').click()  # 6.31.0: levels add up, so take high back and ask for critical
    page.locator('[data-kpi="critical"]').click()
    expect(page.locator('[data-kpi="critical"]')).to_have_attribute("aria-pressed", "true")
    expect(page.locator('[data-kpi="high"]')).to_have_attribute("aria-pressed", "false")
    expect(page.locator("[data-role=alert-list] tbody tr[data-row]")).to_have_count(1)
    assert page.locator("[data-role=alert-list] tbody tr[data-row]").get_attribute("data-row") == str(critical_id)
    expect(page.locator('[data-kpi="critical"] .kpi-value')).to_have_text("1")
    delayed[0].continue_()
    page.wait_for_timeout(150)
    expect(page.locator("[data-role=alert-list] tbody tr[data-row]")).to_have_count(1)
    assert page.locator("[data-role=alert-list] tbody tr[data-row]").get_attribute("data-row") == str(critical_id)
    expect(page.locator('[data-kpi="critical"] .kpi-value')).to_have_text("1")
