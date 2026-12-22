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


def test_an_older_alert_can_still_be_found_before_the_pce_is_set(context, live_app):
    from datetime import UTC, datetime, timedelta

    from tests.e2e.test_alerts_e2e import seed

    seed(live_app.ctx, at=datetime.now(UTC) - timedelta(days=9))
    page = context.new_page()
    sign_in(page, live_app.url)
    expect(page.locator("[data-role=setup]")).to_be_visible()
    page.select_option("select[name=days]", "30")
    expect(page.locator("[data-role=alert-list] tbody tr[data-row]")).to_have_count(1)
    page.select_option("select[name=days]", "1")  # none in that period: what is not set up is said again
    expect(page.locator("[data-role=setup]")).to_be_visible()


def test_a_rule_whose_kind_could_not_be_read_opens_no_form(context, live_app):
    from illumio_ops.domain.alertpack import pack_rule_id

    page = context.new_page()
    sign_in(page, live_app.url)
    asked = []
    page.route("**/api/alert-rules", lambda r: (asked.append(1), r.abort() if len(asked) == 1 else r.continue_()))
    page.goto(f"{live_app.url}/alerts/rules/{pack_rule_id('rule_agent_tampering')}")
    expect(page.locator("main [role=alert]")).to_be_visible()
    expect(page.locator("[data-role=rule-editor]")).to_have_count(0)


def test_an_alert_of_a_deleted_rule_says_so(context, live_app):
    from tests.e2e.test_alerts_e2e import seed

    seed(live_app.ctx)
    page = context.new_page()
    sign_in(page, live_app.url)
    page.locator("[data-role=alert-detail-pane] [data-role=open-rule]").click()
    expect(page.locator("[data-role=rule-gone]")).to_be_visible()
    expect(page.locator("[data-role=rules-event]")).to_be_visible()
    expect(page.locator("[data-role=rule-form-loading]")).to_have_count(0)


def test_a_detection_alert_opens_the_form_its_rule_has(context, live_app):
    """The event and traffic form showed a detection rule as a traffic rule, without the severity it notifies from."""
    from datetime import UTC, datetime

    from illumio_ops.domain.alerting import Confidence, Trigger
    from illumio_ops.domain.alertpack import pack_rule_id
    from illumio_ops.domain.values import AlertRuleType, DeliveryStatus, Severity
    from illumio_ops.store import alerts as store

    ctx, now = live_app.ctx, datetime.now(UTC)
    rule = next(r for r in ctx.settings.current().alerts.rules if r.type == "lateral" and r.pack_key == "rule_anomaly_volume")
    assert rule.id == pack_rule_id(rule.pack_key)
    pce = ctx.settings.current().pce
    with ctx.db() as conn:
        store.insert_alert(conn, pce_url=pce.url, org_id=pce.org_id, rule_name="", pack_key=rule.pack_key, at=now, channels=[],
                           hold=DeliveryStatus.NOT_NOTIFIED, trigger=Trigger(
                               rule_id=rule.id, rule_type=AlertRuleType.LATERAL, subject_key="volume|/orgs/1/workloads/w1",
                               severity=Severity.MEDIUM, first_seen=now, last_seen=now, late=False,
                               message_key="focus_title_volume_surge", facts={}, evidence=None, confidence=Confidence(),
                               params={"detector": "volume_surge", "account": "/orgs/1/workloads/w1", "host": "w1",
                                       "connections": 5000, "previous_max": 10}))
    page = context.new_page()
    sign_in(page, live_app.url)
    page.locator("[data-role=alert-detail-pane] [data-role=open-rule]").click()
    editor = page.locator("[data-role=rule-editor]")
    expect(editor.locator("select[name=notify_min_severity]")).to_be_visible()
    page.goto(f"{live_app.url}/alert-rules?rule={rule.id}")  # an old address of the wrong form
    expect(editor).to_be_visible()
    asked = _dialogs(page, accept=False)
    editor.locator("select[name=min_severity]").select_option("critical")
    page.click(".sidenav .nav-item[data-nav='/reports']")
    assert len(asked) == 1 and urlparse(page.url).path == f"/alerts/rules/{rule.id}"
    page.close(run_before_unload=False)
    page = context.new_page()
    page.goto(live_app.url + "/alert-rules")
    page.locator(f"[data-role=rules-special] a[href='/alerts/rules/{rule.id}']").click()
    expect(page.locator("[data-role=rule-editor]")).to_be_visible()
