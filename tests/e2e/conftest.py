"""Browser tests against a real v6 server (werkzeug, HTTP) and a fake PCE."""
from __future__ import annotations

import threading
from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from werkzeug.serving import make_server

from illumio_ops.services.context import AppContext
from illumio_ops.web.app import DEFAULT_STATIC_DIR, create_app
from tests.e2e.fake_pce import FakePce
from tests.web.conftest import ADMIN_PASSWORD, make_ctx

sync_api = pytest.importorskip("playwright.sync_api")


@dataclass
class LiveApp:
    url: str
    ctx: AppContext


@pytest.fixture
def fake_pce() -> Iterator[FakePce]:
    pce = FakePce().start()
    yield pce
    pce.stop()


@pytest.fixture
def live_app(tmp_path, monkeypatch) -> Iterator[LiveApp]:
    assert (DEFAULT_STATIC_DIR / "index.html").is_file(), "build the frontend first"
    monkeypatch.setenv("ILLUMIO_OPS_RATELIMIT_URI", "memory://")
    ctx = make_ctx(tmp_path)
    app = create_app(ctx, use_https=False)
    server = make_server("127.0.0.1", 0, app, threaded=True)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield LiveApp(f"http://127.0.0.1:{server.server_port}", ctx)
    server.shutdown()


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def context(browser):
    ctx = browser.new_context(locale="en-US", viewport={"width": 1280, "height": 900})
    yield ctx
    ctx.close()


NARROW = 760  # the narrow width every page is checked at (UI redesign spec §9)


@pytest.fixture
def narrow_context(browser):
    ctx = browser.new_context(locale="en-US", viewport={"width": NARROW, "height": 900})
    yield ctx
    ctx.close()


def no_horizontal_overflow(page) -> bool:
    """Neither the page nor the content area scrolls sideways. The content area (main.content, base.css .content
    overflow: auto) is where overflow happens: the document itself never scrolls."""
    r = page.evaluate("""(() => {
      const doc = document.documentElement;
      const content = document.querySelector('main.content');
      return {found: !!content, doc: doc.scrollWidth <= doc.clientWidth + 1,
              content: !!content && content.scrollWidth <= content.clientWidth + 1};
    })()""")
    assert r["found"], "main.content not found: the overflow check would only see the document"
    return bool(r["doc"] and r["content"])


def sign_in(page, base_url: str) -> None:
    page.goto(base_url + "/")
    page.fill("input[autocomplete=username]", "illumio")
    page.fill("input[autocomplete=current-password]", ADMIN_PASSWORD)
    page.click("button[type=submit]")
    page.wait_for_selector(".shell")


def open_system(page, label: str) -> None:
    """System pages are listed in the System page's own sub-navigation (UI redesign spec §3)."""
    page.click(".sidenav .nav-item[data-nav='/system']")
    page.click(f".subnav >> text={label}")


def set_pce(ctx: AppContext) -> None:
    """A PCE connection is set (nothing answers there): without one the alerts page shows only what to set first."""
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["pce"].update(
        url="https://127.0.0.1:9", org_id="1", api_key="api_1", api_secret="s"))
