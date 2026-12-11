"""An answer that arrives after the user has left a page does not take them back to it.

The router moves the address first and draws the new page after; a page whose answer lands in between (or after an
await, once it is gone) rewrote the address to its own, and the click elsewhere was lost (a local full test run: a
click on System from the alerts home, back on the alerts home within the same millisecond)."""
from __future__ import annotations

from urllib.parse import urlparse

from playwright.sync_api import expect

from tests.e2e.conftest import sign_in


def _path_is(path):
    return lambda url: urlparse(url).path == path


def _wait_held(page, held):
    for _ in range(200):  # the route handler runs while the page is driven
        if held:
            return
        page.wait_for_timeout(50)
    raise AssertionError("the request was never made")


def test_the_alerts_home_does_not_take_back_a_user_who_left(context, live_app):
    from tests.e2e.test_alerts_e2e import seed

    seed(live_app.ctx)  # an alert to select: with none the page wrote an empty selection, a different write
    page = context.new_page()
    held = []
    page.route(_path_is("/api/alerts"), lambda route: held.append(route))
    sign_in(page, live_app.url)
    _wait_held(page, held)
    # the race's state: the browser's address has moved, the router has not drawn the new page yet
    page.evaluate("history.pushState(null, '', '/system/collection')")
    with page.expect_response(lambda r: urlparse(r.url).path == "/api/alerts"):
        held[0].continue_()
    expect(page.locator("[data-role=alerts-home] [data-role=page-conclusion]")).to_be_visible()  # the answer is drawn
    page.wait_for_timeout(300)  # and its effects have run
    assert urlparse(page.url).path == "/system/collection"


def test_run_now_does_not_take_back_a_user_who_left(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(live_app.url + "/reports?tab=schedules")
    page.get_by_role("button", name="Add a schedule").click()
    editor = page.locator("[data-role=schedule-editor]")
    editor.locator("input[name=name]").fill("Left before the answer")
    editor.locator("select[name=frequency]").select_option("daily")
    editor.get_by_role("button", name="Save").click()
    row = page.locator("[data-role=schedule-list] tbody tr").first
    expect(row).to_contain_text("Left before the answer")
    held = []
    run = lambda url: urlparse(url).path.startswith("/api/report-schedules/") and url.endswith("/run")
    page.route(run, lambda route: held.append(route))
    row.get_by_role("button", name="Run now").click()
    _wait_held(page, held)
    page.click(".sidenav .nav-item[data-nav='/fleet']")
    expect(page.locator("[data-role=fleet-find]")).to_be_visible()
    with page.expect_response(lambda r: run(r.url)):
        held[0].continue_()
    page.wait_for_timeout(300)
    assert urlparse(page.url).path == "/fleet"
    expect(page.locator("[data-role=fleet-find]")).to_be_visible()


def test_an_old_rule_address_does_not_take_back_a_user_who_left(context, live_app):
    """An old /alerts/rules/<id> address of an event or traffic rule moves to the rule's new form once the rule list
    answers (test_rule_form_e2e: when the user stays); the answer landing after they left must not move them."""
    from illumio_ops.domain.alertpack import pack_rule_id

    rid = pack_rule_id("rule_agent_tampering")  # an event rule: the address moves to its new form
    page = context.new_page()
    sign_in(page, live_app.url)
    held = []
    page.route(_path_is("/api/alert-rules"), lambda route: held.append(route))
    page.goto(f"{live_app.url}/alerts/rules/{rid}")
    _wait_held(page, held)
    page.evaluate("history.pushState(null, '', '/system/collection')")
    with page.expect_response(lambda r: urlparse(r.url).path == "/api/alert-rules"):
        for route in held:
            route.continue_()
    page.wait_for_timeout(500)  # the answer is drawn and its effects have run
    assert urlparse(page.url).path == "/system/collection"
