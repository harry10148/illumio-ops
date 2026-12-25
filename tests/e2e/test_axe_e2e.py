"""axe-core over every page, at a desk and on a phone: names, roles, contrast, sizes, what a keyboard can reach. It finds
only what a program can find; what each page is like to operate is in the test_hci_* tests."""
from pathlib import Path

import pytest

from tests.e2e.conftest import sign_in
from tests.e2e.test_ui_rules_e2e import seed_everything

AXE = Path(__file__).resolve().parents[2] / "web" / "node_modules" / "axe-core" / "axe.min.js"
RULES = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"]
PAGES = ["/", "/?view=host", "/alert-rules", "/alert-rules?rule=new", "/alert-rules?tab=channels", "/detect", "/investigate",
         "/investigate?mode=events", "/fleet", "/quarantine", "/reports", "/reports?tab=produced", "/reports?tab=schedules",
         "/reports?tab=settings", "/rule-schedules", "/siem", "/siem/dlq", "/system/pce", "/system/collection", "/system/lateral",
         "/system/tls", "/system/security", "/system/display", "/system/jobs", "/system/operations", "/system/logs",
         "/system/diagnostics"]
SCREENS = {"desk": {"viewport": {"width": 1440, "height": 900}},
           "phone": {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True}}


def found(page) -> list[str]:
    page.evaluate(AXE.read_text(encoding="utf-8"))
    result = page.evaluate("(tags) => axe.run(document, {runOnly: tags, resultTypes: ['violations']})", RULES)
    return [f"{v['id']}: {v['help']}: {n['html'][:200]}" for v in result["violations"] for n in v["nodes"][:3]]


@pytest.mark.parametrize("screen", SCREENS)
def test_no_page_has_what_axe_finds(browser, live_app, fake_pce, screen):
    ctx = browser.new_context(locale="en-US", bypass_csp=True, **SCREENS[screen])
    page = ctx.new_page()
    page.goto(live_app.url + "/")
    page.wait_for_selector("input[type=password]")
    wrong = {"sign-in": found(page)}
    seed_everything(live_app, fake_pce)
    sign_in(page, live_app.url)
    for path in PAGES:
        page.goto(live_app.url + path)
        page.wait_for_selector("h1")
        page.wait_for_load_state("networkidle")
        wrong[path] = found(page)
    assert {k: v for k, v in wrong.items() if v} == {}
    ctx.close()


def test_axe_finds_what_is_wrong(browser, live_app):
    """The check itself: a field without a name is found."""
    ctx = browser.new_context(bypass_csp=True)
    page = ctx.new_page()
    page.goto(live_app.url + "/")
    page.wait_for_selector("input[type=password]")
    page.evaluate("document.querySelector('form').insertAdjacentHTML('beforeend', '<input type=text>')")
    assert any(line.startswith("label:") for line in found(page))
    ctx.close()
