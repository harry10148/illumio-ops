"""The alerts home page's severity filters, URL view and grouped repeats."""
from datetime import UTC, datetime, timedelta

from playwright.sync_api import expect

from illumio_ops.domain.alert_devices import Device
from illumio_ops.domain.values import Severity
from illumio_ops.store import alerts as store
from tests.e2e.conftest import sign_in
from tests.e2e.test_alerts_e2e import seed


def _host(ctx, alert_id):
    with ctx.db() as conn:
        store._write_devices(conn, alert_id, [Device("/orgs/1/workloads/triage-host", "subject")])


def test_severity_kpi_toggles_filter_and_aria_pressed(context, live_app):
    seed(live_app.ctx)
    low = seed(live_app.ctx)
    with live_app.ctx.db() as conn:
        conn.execute("UPDATE alerts SET severity = ? WHERE id = ?", (Severity.LOW.value, low))
    page = context.new_page()
    sign_in(page, live_app.url)

    high = page.locator("[data-kpi=high]")
    expect(high).to_have_attribute("aria-pressed", "false")
    high.click()
    expect(high).to_have_attribute("aria-pressed", "true")
    assert "severity=high" in page.url
    expect(page.locator("[data-role=alert-total]")).to_have_text("Alerts: 1")
    high.click()
    expect(high).to_have_attribute("aria-pressed", "false")
    assert "severity=high" not in page.url
    expect(page.locator("[data-role=alert-total]")).to_have_text("Alerts: 2")


def test_url_restores_alert_view_after_reload(context, live_app):
    alert_id = seed(live_app.ctx)
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/?days=30&category=system&severity=high&page=1&alert={alert_id}")
    expect(page.locator("[data-category=system]")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("[data-kpi=high]")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("[data-role=alert-side]")).to_be_visible()
    page.reload()
    expect(page.locator("[data-category=system]")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("[data-kpi=high]")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("[data-role=alert-side]")).to_be_visible()
    assert f"alert={alert_id}" in page.url and "days=30" in page.url


def test_grouped_row_expands_and_member_selects_detail(context, live_app):
    at = datetime.now(UTC).replace(minute=10, second=0, microsecond=0)
    first = seed(live_app.ctx, at=at)
    second = seed(live_app.ctx, at=at + timedelta(minutes=20))
    _host(live_app.ctx, first)
    _host(live_app.ctx, second)
    page = context.new_page()
    sign_in(page, live_app.url)
    toggle = page.get_by_role("button", name="Expand 2 alerts")
    expect(toggle).to_be_visible()
    expect(page.locator("[data-role=alert-total]")).to_have_text("Alerts: 2")  # alerts, not the one row they share
    toggle.click()
    members = page.locator("[data-role=alert-group-members]")
    expect(members.locator("[data-member-id]")).to_have_count(2)
    members.locator(f"[data-member-id='{first}']").click()
    assert f"alert={first}" in page.url
    expect(page.locator("[data-role=alert-side]")).to_be_visible()


def test_an_open_group_keeps_the_notification_column_on_the_list(context, live_app):
    """The sentences of an open group stood on one line each, and pushed the last column off the list (6.32.0)."""
    at = datetime.now(UTC).replace(minute=10, second=0, microsecond=0)
    for minutes in (0, 20):
        _host(live_app.ctx, seed(live_app.ctx, at=at + timedelta(minutes=minutes)))
    with live_app.ctx.db() as conn:
        conn.execute("UPDATE alerts SET params_json = json_set(params_json, '$.free', ?)",
                     ("three gigabytes on the volume that holds the databases, the reports and the archive of this server",))
    page = context.new_page()
    page.set_viewport_size({"width": 1120, "height": 900})
    sign_in(page, live_app.url)
    page.get_by_role("button", name="Expand 2 alerts").click()
    expect(page.locator("[data-role=alert-group-members] [data-member-id]")).to_have_count(2)
    right = "(e) => e.getBoundingClientRect().right"
    column = page.locator("[data-role=alert-list] thead th").last.evaluate(right)
    assert column <= page.locator("[data-role=alert-side]").evaluate("(e) => e.getBoundingClientRect().left") + 1


def test_a_withdrawn_alert_is_out_of_the_list_and_the_counts_and_can_be_shown(context, live_app):
    """6.21.0: an alert whose connections were the reply half of others is kept, marked, and counted nowhere."""
    seed(live_app.ctx)
    gone = seed(live_app.ctx)
    with live_app.ctx.db() as conn:
        conn.execute("UPDATE alerts SET withdrawn_at = ? WHERE id = ?", (datetime.now(UTC).isoformat(), gone))
    page = context.new_page()
    sign_in(page, live_app.url)
    total = page.locator("[data-role=alert-total]")
    expect(total).to_contain_text("Alerts: 1")
    expect(page.locator("[data-kpi=high]")).to_contain_text("1")
    page.locator("[data-role=withdrawn-show]").click()
    expect(page.locator("[data-role=withdrawn-note]")).to_be_visible()
    expect(page.locator(f"[data-role=alert-list] [data-alert-id='{gone}']")).to_have_count(1)
    expect(page.locator("[data-role=alert-side] [data-role=withdrawn]")).to_be_visible()
    expect(page.locator("[data-role=alert-side] [data-role=next-steps]")).to_have_count(0)
    page.locator("[data-role=withdrawn-back]").click()
    expect(page.locator(f"[data-role=alert-list] [data-alert-id='{gone}']")).to_have_count(0)
