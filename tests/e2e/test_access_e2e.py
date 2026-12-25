"""A phone, a finger, a high-contrast theme (web/src/styles/access.css)."""
import pytest

from tests.e2e.conftest import no_horizontal_overflow, set_pce, sign_in

PAGES = ["/", "/alert-rules?tab=channels", "/investigate", "/fleet", "/reports?tab=schedules", "/system/lateral", "/system/pce", "/siem"]


@pytest.fixture
def phone(browser):
    ctx = browser.new_context(locale="en-US", viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, device_scale_factor=2)
    yield ctx
    ctx.close()


@pytest.mark.parametrize("path", PAGES)
def test_a_box_does_not_make_a_phone_zoom_and_a_button_is_as_tall_as_a_finger(phone, live_app, path):
    set_pce(live_app.ctx)
    page = phone.new_page()
    sign_in(page, live_app.url)
    page.goto(live_app.url + path)
    page.wait_for_selector("h1")
    page.wait_for_timeout(300)
    small = page.evaluate("""() => {
      const shown = (e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== 'hidden'; };
      const out = [];
      for (const e of document.querySelectorAll('main input:not([type=checkbox]):not([type=radio]), main select, main textarea'))
        if (shown(e) && parseFloat(getComputedStyle(e).fontSize) < 16) out.push(`${e.tagName} ${e.name}: ${getComputedStyle(e).fontSize}`);
      for (const e of document.querySelectorAll('main .btn-primary, main .btn-quiet, main .btn-danger, main .chip-btn, main .seg > button'))
        if (shown(e) && e.getBoundingClientRect().height < 43.5) out.push(`${e.className} "${e.innerText}": ${e.getBoundingClientRect().height}px`);
      return out;
    }""")
    assert small == [] and no_horizontal_overflow(page)


def test_what_is_chosen_shows_in_a_high_contrast_theme(browser, live_app):
    ctx = browser.new_context(locale="en-US", viewport={"width": 1280, "height": 900}, forced_colors="active")
    page = ctx.new_page()
    sign_in(page, live_app.url)
    page.goto(live_app.url + "/reports")
    page.wait_for_selector("[role=tab]")
    fills = page.evaluate("[...document.querySelectorAll('[role=tab]')].map(e => [e.getAttribute('aria-selected'), getComputedStyle(e).backgroundColor])")
    chosen, others = {c for s, c in fills if s == "true"}, {c for s, c in fills if s != "true"}
    assert len(chosen) == 1 and not chosen & others
    border = page.evaluate("getComputedStyle(document.querySelector('.btn-primary') ?? document.querySelector('.btn-quiet')).borderTopStyle")
    assert border == "solid"
    ctx.close()
