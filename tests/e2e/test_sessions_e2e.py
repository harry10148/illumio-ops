"""A sign-in nobody uses ends in front of the reader, and what matters most asks for the password again (6.29.0)."""
import pytest
from playwright.sync_api import expect

from illumio_ops.web import sessions
from tests.e2e.conftest import open_system, sign_in


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        at = 1000.0

        def __call__(self):
            return self.at
    c = Clock()
    monkeypatch.setattr(sessions, "clock", c)
    return c


def test_the_password_is_asked_for_and_the_change_goes_on(context, live_app, clock):
    page = context.new_page()
    sign_in(page, live_app.url)
    open_system(page, "Security")
    clock.at += sessions.CONFIRMED_FOR
    page.fill("textarea[name=allowed_ips]", "127.0.0.1")
    page.get_by_role("button", name="Save addresses").click()
    asked = page.locator("dialog[data-role=confirm-password]")
    expect(asked).to_be_visible()
    expect(asked.locator("input[type=password]")).to_be_focused()
    assert live_app.ctx.settings.current().web.allowed_ips == ()
    page.keyboard.press("Escape")
    expect(asked).to_be_hidden()
    expect(page.locator("main [role=alert]")).to_contain_text("takes your password again")
    page.get_by_role("button", name="Save addresses").click()
    asked.locator("input[type=password]").fill("wrong")
    asked.get_by_role("button", name="Confirm").click()
    expect(asked.locator("[role=alert]")).to_be_visible()
    asked.locator("input[type=password]").fill("illumio")
    page.keyboard.press("Enter")
    expect(asked).to_be_hidden()
    expect(page.locator(".form-ok", has_text="Saved.")).to_be_visible()
    assert live_app.ctx.settings.current().web.allowed_ips == ("127.0.0.1",)


def _wait(page):
    """Nobody at the page for two rounds of the frame's own status, which then say so."""
    for _ in range(2):
        with page.expect_response("**/api/shell/status"):
            page.clock.run_for(60_000)


def test_nobody_there_is_told_then_signed_out(context, live_app, clock):
    page = context.new_page()
    page.clock.install()
    sign_in(page, live_app.url)
    open_system(page, "Security")
    _wait(page)
    clock.at += 28 * 60
    _wait(page)
    banner = page.locator("[data-role=session-banner]")
    expect(banner).to_contain_text("signed out soon")
    page.mouse.move(300, 300)
    page.mouse.move(320, 320)
    expect(banner).to_be_hidden()
    _wait(page)
    clock.at += 31 * 60
    page.clock.run_for(60_000)
    expect(page.locator("[data-role=session-ended]")).to_contain_text("nobody used the page")
    page.fill("input[autocomplete=username]", "illumio")
    page.fill("input[autocomplete=current-password]", "illumio")
    page.click("button[type=submit]")
    expect(page.locator("h1")).to_contain_text("Security")  # back where it was


def test_the_times_are_saved(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    open_system(page, "Security")
    form = page.locator("[data-role=session-limits]")
    form.locator("input[name=idle_timeout_minutes]").fill("15")
    form.get_by_role("button", name="Save sign-out times").click()
    expect(form.locator(".form-ok")).to_be_visible()
    assert live_app.ctx.settings.current().web.idle_timeout_minutes == 15
