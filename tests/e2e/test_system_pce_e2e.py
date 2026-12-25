from playwright.sync_api import expect

from tests.e2e.conftest import open_system, sign_in


def _fill_connection(page, pce_url: str) -> None:
    page.fill("input[name=url]", pce_url)
    page.fill("input[name=org_id]", "1")
    page.fill("input[name=api_key]", "api_e2e_key")
    page.fill("input[name=api_secret]", "e2e-secret-value")
    page.select_option("select[name=deployment_type]", "on_prem")


def _open_pce_page(page, base_url: str) -> None:
    sign_in(page, base_url)
    open_system(page, "PCE connection")
    page.wait_for_selector("input[name=url]")


def test_save_and_probe_happy_path(context, live_app, fake_pce):
    page = context.new_page()
    _open_pce_page(page, live_app.url)
    _fill_connection(page, fake_pce.url)
    page.click("button[type=submit]")
    page.wait_for_selector("text=Saved.")
    assert live_app.ctx.settings.current().pce.api_secret == "e2e-secret-value"
    assert page.input_value("input[name=api_secret]") == "********"

    page.click("text=Test connection")
    page.wait_for_selector(".probe-row >> nth=2")
    rows = page.locator(".probe-row")
    assert [rows.nth(i).get_attribute("data-tone") for i in range(3)] == ["ok", "ok", "ok"]
    assert rows.nth(0).inner_text().startswith("API authentication")
    assert "Last checked" in page.inner_text(".probe-results")
    assert fake_pce.calls == ["/api/v2/noop", "/api/v2/health", "/api/v2/node_available"]


def test_probe_shows_auth_failure_in_words(context, live_app, fake_pce):
    fake_pce.set("/api/v2/noop", 401)
    page = context.new_page()
    _open_pce_page(page, live_app.url)
    _fill_connection(page, fake_pce.url)
    page.click("button[type=submit]")
    page.wait_for_selector("text=Saved.")
    page.click("text=Test connection")
    row = page.locator(".probe-row").first
    row.wait_for()
    assert row.get_attribute("data-tone") == "crit"
    assert "Authentication failed (HTTP 401)" in row.inner_text()
    assert page.locator(".probe-row").count() == 1


def test_invalid_url_is_reported_next_to_the_field(context, live_app):
    page = context.new_page()
    _open_pce_page(page, live_app.url)
    _fill_connection(page, "pce.example.com")
    page.click("button[type=submit]")
    page.wait_for_selector(".field-error")
    assert page.locator("label:has(input[name=url]) .field-error").count() == 1


def test_two_tabs_second_save_sees_conflict(context, live_app, fake_pce):
    first, second = context.new_page(), context.new_page()
    _open_pce_page(first, live_app.url)
    second.goto(live_app.url + "/system/pce")
    second.wait_for_selector("input[name=url]")

    _fill_connection(first, fake_pce.url)
    first.click("button[type=submit]")
    first.wait_for_selector("text=Saved.")

    _fill_connection(second, "https://other.example.com:8443")
    second.click("button[type=submit]")
    # both changed the address: asked about, with theirs shown (savedForm), nothing typed lost before
    conflict = second.locator("[data-role=conflict]")
    conflict.wait_for()
    assert fake_pce.url in conflict.inner_text()
    assert live_app.ctx.settings.current().pce.url == fake_pce.url
    expect(second.locator("input[name=url]")).to_have_value("https://other.example.com:8443")
    second.click("[data-role=conflict-theirs]")
    expect(second.locator("input[name=url]")).to_have_value(fake_pce.url)


def test_url_guidance_follows_the_deployment_type(context, live_app):
    page = context.new_page()
    _open_pce_page(page, live_app.url)
    url_label = page.locator("label:has(input[name=url])")
    console = page.locator("input[name=console_url]")
    page.select_option("select[name=deployment_type]", "on_prem")
    expect(url_label).to_contain_text("8443")
    assert page.get_attribute("input[name=url]", "placeholder") == "https://pce.example.com:8443"
    page.select_option("select[name=deployment_type]", "saas")
    expect(url_label).to_contain_text("illum.io")
    expect(url_label).not_to_contain_text("8443")
    assert console.get_attribute("placeholder") == "https://console.illum.io"


def test_same_pce_at_a_new_address_keeps_the_data(context, live_app, fake_pce):
    """Decision D3: 127.0.0.1 and localhost are one fake PCE at two addresses; the page asks, verifies and keeps."""
    from datetime import UTC, datetime

    from illumio_ops.store.flowdb import binding
    from tests.web.test_system_pce import WL, _stored_workload

    page = context.new_page()
    _open_pce_page(page, live_app.url)
    _fill_connection(page, fake_pce.url)
    page.click("button[type=submit]")
    page.wait_for_selector("text=Saved.")
    ctx = live_app.ctx
    with ctx.flows().connect() as conn:
        binding.bind(conn, fake_pce.url, "1", datetime.now(UTC))
    _stored_workload(ctx)
    fake_pce.set(f"/api/v2{WL}", 200, {"href": WL})

    moved = fake_pce.url.replace("127.0.0.1", "localhost")
    _fill_connection(page, moved)
    page.click("button[type=submit]")
    choice = page.locator("[data-role=pce-data-choice]")
    choice.wait_for()
    assert moved in choice.inner_text()
    choice.locator("text=Same PCE: keep the collected data").click()
    page.wait_for_selector("text=Saved as the same PCE at a new address")
    assert ctx.settings.current().pce.url == moved
    with ctx.flows().connect() as conn:
        assert binding.current(conn).pce_url == moved
        assert conn.execute("SELECT count(*) FROM workloads").fetchone()[0] == 1


def _warning_body(percent: int) -> list[dict]:
    return [{"status": "warning", "notifications": [], "nodes": [{
        "hostname": "pce", "cpu": {"status": "normal", "percent": 28},
        "memory": {"status": "warning", "percent": percent}}]}]


def test_a_busy_pce_below_the_limit_reads_as_a_warning_with_its_reading(context, live_app, fake_pce):
    # lab 2026-12-04: memory at 82% kept /health at warning; it is shown, not alerted
    fake_pce.set("/api/v2/health", 200, _warning_body(82))
    page = context.new_page()
    _open_pce_page(page, live_app.url)
    _fill_connection(page, fake_pce.url)
    page.click("button[type=submit]")
    page.wait_for_selector("text=Saved.")
    page.click("text=Test connection")
    page.wait_for_selector(".probe-row >> nth=2")
    row = page.locator(".probe-row").nth(1)
    assert row.get_attribute("data-tone") == "warn"
    assert "below the 90% that is alerted" in row.inner_text()
    assert row.locator(".probe-notes li").all_inner_texts() == ["pce memory warning 82%"]
    for width in (1280, 390):
        page.set_viewport_size({"width": width, "height": 900})
        box, notes = row.bounding_box(), row.locator(".probe-notes").bounding_box()
        assert notes["x"] + notes["width"] <= box["x"] + box["width"] + 1, width
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), width


def test_a_pce_at_the_limit_reads_as_failed(context, live_app, fake_pce):
    fake_pce.set("/api/v2/health", 200, _warning_body(93))
    page = context.new_page()
    _open_pce_page(page, live_app.url)
    _fill_connection(page, fake_pce.url)
    page.click("button[type=submit]")
    page.wait_for_selector("text=Saved.")
    page.click("text=Test connection")
    page.wait_for_selector(".probe-row >> nth=1")
    row = page.locator(".probe-row").nth(1)
    assert row.get_attribute("data-tone") == "crit"
    assert row.locator(".probe-notes li").all_inner_texts() == ["pce memory warning 93%"]
    assert page.locator(".probe-row").count() == 2
