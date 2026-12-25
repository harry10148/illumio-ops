"""What the frame does around every page (6.31.0): a session that ends, signing out, going back, a server that is gone or
newer than the page."""
import re
import time

from tests.e2e.conftest import sign_in
from tests.web.conftest import ADMIN_PASSWORD

NAME = "input[name=smtp_host]"
SIGN_IN = ".card.auth-card"  # the frame's own question for the password is another card


def _until(page, js):
    """The console's CSP takes no wait_for_function."""
    end = time.monotonic() + 10
    while not page.evaluate(js):
        assert time.monotonic() < end, js
        page.wait_for_timeout(50)


def _channels(page, live_app):
    page.goto(live_app.url + "/alert-rules?tab=channels")
    page.wait_for_selector("[data-channel=smtp]")
    page.click("[data-channel=smtp] summary")
    page.wait_for_selector(NAME)


def _session_ends(page):
    page.context.clear_cookies()
    page.evaluate("window.dispatchEvent(new Event('shell-status-changed'))")  # the frame's minute is up
    page.wait_for_selector(SIGN_IN)


def _sign_in_again(page):
    page.fill(f"{SIGN_IN} input[autocomplete=username]", "illumio")
    page.fill(f"{SIGN_IN} input[autocomplete=current-password]", ADMIN_PASSWORD)
    page.click(f"{SIGN_IN} button[type=submit]")
    page.wait_for_selector(SIGN_IN, state="detached")


def test_what_was_not_saved_waits_behind_the_sign_in(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    _channels(page, live_app)
    page.fill(NAME, "mail.example.com")
    _session_ends(page)
    assert page.locator("[data-role=session-kept]").is_visible()
    assert not page.locator(NAME).is_visible(), "nobody is signed in: the page is not to be seen"
    _sign_in_again(page)
    assert page.locator(NAME).input_value() == "mail.example.com" and page.locator(NAME).is_visible()
    page.locator("[data-role=channels] button[type=submit]").click()
    page.wait_for_selector("[data-role=channels] .form-ok")
    assert live_app.ctx.settings.current().alerts.channels.smtp.host == "mail.example.com"


def test_with_nothing_unsaved_the_page_is_gone_with_the_session(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    _channels(page, live_app)
    _session_ends(page)
    assert page.locator(".shell").count() == 0 and page.locator("[data-role=session-kept]").count() == 0
    _sign_in_again(page)
    page.wait_for_selector("[data-channel=smtp]")  # and it comes back to the same address


def test_signing_out_asks_first_and_says_when_it_did_not_work(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    _channels(page, live_app)
    page.fill(NAME, "mail.example.com")
    asked = []
    page.on("dialog", lambda d: (asked.append(d.message), d.dismiss() if len(asked) == 1 else d.accept()))
    page.click(".nav-user .btn-text")
    assert len(asked) == 1 and page.locator(NAME).input_value() == "mail.example.com"
    page.route("**/api/auth/logout", lambda r: r.abort())
    page.click(".nav-user .btn-text")
    page.wait_for_selector("[data-role=sign-out-error]")
    assert "still signed in" in page.inner_text("[data-role=sign-out-error]")
    page.unroute("**/api/auth/logout")
    page.click(".nav-user .btn-text")
    page.wait_for_selector(SIGN_IN)


def test_a_failed_read_of_who_is_signed_in_does_not_sign_out(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    _channels(page, live_app)
    page.fill(NAME, "mail.example.com")
    page.route("**/api/auth/me", lambda r: r.abort())
    page.evaluate("window.dispatchEvent(new Event('illumio-ops:me-changed'))")
    page.wait_for_timeout(500)
    assert page.locator(NAME).input_value() == "mail.example.com" and page.locator(SIGN_IN).count() == 0


def _scroll(page) -> int:
    return page.evaluate("document.getElementById('main-content').scrollTop")


def test_back_returns_to_where_the_page_was_left_and_a_new_page_starts_at_its_top(browser, live_app):
    context = browser.new_context(locale="en-US", viewport={"width": 1280, "height": 500})
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(live_app.url + "/system/lateral")
    page.wait_for_selector("h1")
    _until(page, "document.getElementById('main-content').scrollHeight > 1500")
    page.evaluate("document.getElementById('main-content').scrollTo(0, 900)")
    page.wait_for_timeout(100)
    page.click(".sidenav .nav-item[data-nav='/reports']")
    _until(page, "document.title.startsWith('Reports')")
    assert _scroll(page) == 0
    _until(page, "document.activeElement.tagName === 'H1'")  # what a screen reader hears of the new page
    page.go_back()
    _until(page, "Math.abs(document.getElementById('main-content').scrollTop - 900) < 5")
    context.close()


def test_the_focus_a_page_or_its_reader_placed_is_left_alone(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    # placed the moment the page is drawn, before its heading is given the focus: later proves nothing, and before (a slow
    # machine) it is where the focus was when the page changed
    page.evaluate("""() => new Promise((done) => {
      const drawn = new MutationObserver(() => {
        if (location.pathname !== "/reports") return;
        drawn.disconnect();
        document.querySelector(".nav-user .btn-text").focus();
        done();
      });
      drawn.observe(document.getElementById("main-content"), {childList: true, subtree: true});
      document.querySelector(".sidenav .nav-item[data-nav='/reports']").click();
    })""")
    page.wait_for_timeout(600)
    assert page.evaluate("document.activeElement.closest('.nav-user') !== null")


def _status(page, **change):
    def answer(route):
        r = route.fetch()
        body = r.json()
        body["data"].update(change)
        route.fulfill(response=r, json=body)
    page.route("**/api/shell/status", answer)
    page.evaluate("window.dispatchEvent(new Event('shell-status-changed'))")


def test_a_page_older_than_the_server_says_so(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.wait_for_selector("[data-role=product-version]")
    assert page.locator("[data-role=new-version]").count() == 0
    _status(page, version="99.0.0")
    page.wait_for_selector("[data-role=new-version]")
    assert "99.0.0" in page.inner_text("[data-role=new-version]")
    with page.expect_navigation():
        page.click("[data-role=new-version] button")


def test_a_server_that_does_not_answer_is_not_shown_as_well(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.wait_for_selector(".nav-status-mode")
    page.route("**/api/shell/status", lambda r: r.abort())
    page.evaluate("window.dispatchEvent(new Event('shell-status-changed'))")
    page.wait_for_selector("[data-role=shell-status] [data-tone=crit]")
    assert re.search(r"since \d\d:\d\d", page.inner_text("[data-role=shell-status]"))
    page.unroute("**/api/shell/status")
    page.evaluate("window.dispatchEvent(new Event('shell-status-changed'))")
    page.wait_for_selector(".nav-status-mode")


def test_a_bookmark_of_the_sign_in_page_leads_home(context, live_app):
    page = context.new_page()
    page.goto(live_app.url + "/login")
    page.fill("input[autocomplete=username]", "illumio")
    assert page.get_attribute("input[autocomplete=username]", "autocapitalize") == "none"
    page.fill("input[autocomplete=current-password]", ADMIN_PASSWORD)
    page.click("button[type=submit]")
    page.wait_for_selector("[data-role=alerts-home]")
    assert page.locator("[data-role=not-found]").count() == 0


def test_the_menu_marks_where_a_detail_belongs(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(live_app.url + "/siem/dlq")
    page.wait_for_selector("h1")
    assert page.locator(".sidenav [aria-current=page]").get_attribute("data-nav") == "/siem"
