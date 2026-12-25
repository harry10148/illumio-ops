"""6.32.0: a maintenance window set, seen on every page, changed and ended; a channel that takes only severe alerts;
and what the alerts list says of an alert no channel had."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from playwright.sync_api import expect

from illumio_ops.domain.alerting import Confidence, Trigger
from illumio_ops.domain.values import AlertRuleType, DeliveryStatus, Severity
from illumio_ops.services.alerts import pauses
from illumio_ops.store import alerts as store
from tests.e2e.conftest import no_horizontal_overflow, set_pce, sign_in
from tests.e2e.test_axe_e2e import SCREENS, found

CHANNELS = "/alert-rules?tab=channels"


def _line_on(ctx, **values):
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["alerts"]["channels"]["line"].update(
        enabled=True, access_token="t", target_id="U1", **values))


def _open(context, live_app):
    set_pce(live_app.ctx)
    _line_on(live_app.ctx)
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(live_app.url + CHANNELS)
    return page


def _alert(ctx, status, *, pause_id=None, subject="s1"):
    at = datetime.now(UTC)
    p = ctx.settings.current().pce
    t = Trigger(rule_id="a" * 32, rule_type=AlertRuleType.SYSTEM, subject_key=subject, severity=Severity.HIGH, first_seen=at,
                last_seen=at, late=False, message_key="alert_system_disk_low", params={"free": "1 GB", "warn": "10 GB"}, facts={},
                evidence=None, confidence=Confidence())
    with ctx.db() as conn:
        return store.insert_alert(conn, pce_url=p.url, org_id=p.org_id, rule_name="Disk", pack_key=None, trigger=t, at=at,
                                  channels=["line"], hold=None, kept={"line": status}, pause_id=pause_id)


def test_a_window_is_set_seen_everywhere_changed_and_ended(context, live_app):
    page = _open(context, live_app)
    panel = page.locator("[data-role=pauses]")
    expect(panel.locator("[data-role=pause-none]")).to_be_visible()
    panel.locator("[data-role=pause-add]").click()
    expect(panel.locator("[data-role=pause-begins] button").first).to_be_focused()
    expect(panel.locator("[data-role=pause-until]")).to_contain_text("Until ")
    panel.locator("[data-role=pause-length] button[data-value='4']").click()
    panel.locator("[name=pause_note]").fill("Move the storage")
    panel.locator("[type=submit]").click()
    running = panel.locator("[data-role=pause-running]")
    expect(running).to_contain_text("only critical alerts are sent")
    expect(running).to_contain_text("Move the storage")
    expect(page.locator("[data-role=announcer]")).to_contain_text("Maintenance window saved")
    now = pauses.pauses(live_app.ctx).running
    assert timedelta(hours=4) - timedelta(minutes=1) < now.ends_at - now.starts_at <= timedelta(hours=4) and now.keep_critical
    expect(page.locator("[data-role=shell-paused]")).to_be_visible()  # the frame, at once
    page.goto(live_app.url + "/")
    expect(page.locator("[data-role=alerts-paused]")).to_be_visible()
    page.locator("[data-role=alerts-paused] a").click()

    page.locator("[data-role=pause-change]").click()
    form = page.locator("[data-role=pause-form]")
    form.locator("[name=pause_keep_critical]").uncheck()
    form.locator("[type=submit]").click()
    expect(page.locator("[data-role=pause-running]")).to_contain_text("alerts are not sent")
    assert not pauses.pauses(live_app.ctx).running.keep_critical

    page.locator("[data-role=pause-end]").click()
    expect(page.locator("[data-role=confirm-no]")).to_be_focused()
    page.keyboard.press("Escape")  # back on the button that asked, which was drawn anew
    expect(page.locator("[data-role=pause-end]")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator("[data-role=confirm-no]")).to_be_focused()
    page.locator("[data-role=confirm-yes]").click()
    expect(page.locator("[data-role=pause-none]")).to_be_visible()
    expect(page.locator("[data-role=shell-paused]")).to_have_count(0)
    expect(page.locator("[data-role=pause-add]")).to_be_focused()
    page.locator("[data-role=pause-past] summary").click()
    expect(page.locator("[data-role=pause-past] li")).to_contain_text("ended early by")


def test_one_planned_for_later_is_listed_and_canceled(context, live_app):
    page = _open(context, live_app)
    page.locator("[data-role=pause-add]").click()
    page.locator("[data-role=pause-begins] button[data-value=later]").click()
    start = (datetime.now() + timedelta(days=1)).replace(hour=2, minute=0)
    page.locator("[name=pause_starts_at]").fill(start.strftime("%Y-%m-%dT%H:%M"))
    page.locator("[data-role=pause-length] button[data-value='set']").click()
    page.locator("[name=pause_ends_at]").fill((start - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"))
    page.locator("[data-role=pause-form] [type=submit]").click()
    expect(page.locator(".field-error")).to_contain_text("after the start")  # at the field it is about
    page.locator("[name=pause_ends_at]").fill((start + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M"))
    page.locator("[data-role=pause-form] [type=submit]").click()
    expect(page.locator("[data-role=pause-upcoming] li")).to_have_count(1)
    expect(page.locator("[data-role=pause-none]")).to_be_visible()  # nothing is paused yet
    expect(page.locator("[data-role=shell-paused]")).to_have_count(0)
    page.locator("[data-role=pause-upcoming] [data-role=pause-end]").click()
    page.locator("[data-role=confirm-yes]").click()
    expect(page.locator("[data-role=pause-upcoming]")).to_have_count(0)


def test_somebody_elses_change_is_not_written_over_unseen(context, live_app):
    page = _open(context, live_app)
    at = datetime.now(UTC)
    pauses.create(live_app.ctx, starts_at=None, ends_at=at + timedelta(hours=2), note="mine", keep_critical=True, by="a")
    page.reload()
    page.locator("[data-role=pause-change]").click()
    page.locator("[name=pause_note]").fill("typed here")
    p = pauses.pauses(live_app.ctx).running
    pauses.change(live_app.ctx, p.id, starts_at=None, ends_at=at + timedelta(hours=6), note="theirs", keep_critical=True, version=p.version)
    page.locator("[data-role=pause-form] [type=submit]").click()
    expect(page.locator("[data-role=pause-form] .form-error")).to_contain_text("nothing was saved")
    expect(page.locator("[data-role=pause-running]")).to_contain_text("theirs")
    expect(page.locator("[name=pause_note]")).to_have_value("typed here")
    page.locator("[data-role=pause-form] [type=submit]").click()
    expect(page.locator("[data-role=pause-form]")).to_have_count(0)
    kept = pauses.pauses(live_app.ctx).running
    assert kept.note == "typed here" and kept.ends_at == at + timedelta(hours=6)  # their longer end, to the microsecond


def test_a_window_after_the_one_that_runs_begins_where_that_ends(context, live_app):
    page = _open(context, live_app)
    pauses.create(live_app.ctx, starts_at=None, ends_at=datetime.now(UTC) + timedelta(hours=2), note="", keep_critical=True, by="a")
    page.goto(live_app.url + "/")
    expect(page.locator("[data-role=alerts-paused]")).to_contain_text("only critical alerts are sent")
    expect(page.locator("[data-role=pause-link]")).to_have_count(0)
    page.goto(live_app.url + CHANNELS)
    page.locator("[data-role=pause-add]").click()
    page.locator("[data-role=pause-form] [type=submit]").click()  # as it is offered: no overlap
    expect(page.locator("[data-role=pause-upcoming] li")).to_have_count(1)


def test_what_is_typed_and_asked_belongs_to_one_window(context, live_app):
    """A page left open while one window ends and the next begins (independent review, 2026-12-26)."""
    page = _open(context, live_app)
    at = datetime.now(UTC)
    pauses.create(live_app.ctx, starts_at=None, ends_at=at + timedelta(hours=1), note="first", keep_critical=True, by="a")
    pauses.create(live_app.ctx, starts_at=at + timedelta(hours=1), ends_at=at + timedelta(hours=3), note="second", keep_critical=True, by="a")
    first, second = pauses.pauses(live_app.ctx).running, pauses.pauses(live_app.ctx).upcoming[0]
    page.reload()
    page.locator("[data-role=pause-upcoming] [data-role=pause-change]").click()
    page.locator("[name=pause_note]").fill("half typed")
    page.locator("[data-role=pause-running] [data-role=pause-end]").click()
    expect(page.locator("[data-role=pause-end-confirm]")).to_be_visible()
    with live_app.ctx.db() as conn:  # an hour later
        conn.execute("UPDATE notification_pauses SET starts_at = ?, ends_at = ? WHERE id = ?",
                     ((at - timedelta(hours=2)).isoformat(), (at - timedelta(hours=1)).isoformat(), first.id))
        conn.execute("UPDATE notification_pauses SET starts_at = ? WHERE id = ?", ((at - timedelta(hours=1)).isoformat(), second.id))
    page.evaluate("window.dispatchEvent(new Event('shell-status-changed'))")
    expect(page.locator("[data-role=pause-running]")).to_contain_text("second")
    expect(page.locator("[data-role=pause-end-confirm]")).to_have_count(0)
    expect(page.locator("[name=pause_note]")).to_have_value("half typed")
    page.locator("[data-role=pause-form] [type=submit]").click()
    expect(page.locator("[data-role=pause-running]")).to_contain_text("half typed")
    assert pauses.pauses(live_app.ctx).running.ends_at == second.ends_at


def test_an_open_page_counts_what_is_held_since_and_keeps_what_is_typed(context, live_app):
    page = _open(context, live_app)
    pauses.create(live_app.ctx, starts_at=None, ends_at=datetime.now(UTC) + timedelta(hours=2), note="", keep_critical=True, by="a")
    page.reload()
    expect(page.locator("[data-role=pause-running]")).to_contain_text("0 alerts held")
    page.locator("[data-role=pause-change]").click()
    page.locator("[name=pause_note]").fill("half typed")
    _alert(live_app.ctx, DeliveryStatus.PAUSED, pause_id=pauses.pauses(live_app.ctx).running.id)
    page.evaluate("window.dispatchEvent(new Event('shell-status-changed'))")  # the frame's own minute
    expect(page.locator("[data-role=pause-running]")).to_contain_text("1 alert held")
    expect(page.locator("[name=pause_note]")).to_have_value("half typed")


@pytest.mark.parametrize("screen", SCREENS)
def test_axe_finds_nothing_in_any_state_of_the_panel(browser, live_app, screen):
    context = browser.new_context(locale="en-US", bypass_csp=True, **SCREENS[screen])
    page = _open(context, live_app)
    page.locator("[data-role=pause-add]").click()
    page.locator("[data-role=pause-begins] button[data-value=later]").click()
    page.locator("[data-role=pause-length] button[data-value='set']").click()
    page.locator("[name=pause_ends_at]").fill("")
    page.locator("[data-role=pause-form] [type=submit]").click()
    expect(page.locator(".field-error")).to_be_visible()
    wrong = {"form": found(page)}
    page.locator("[data-role=pause-begins] button[data-value=now]").click()
    page.locator("[data-role=pause-length] button[data-value='1']").click()
    page.locator("[data-role=pause-form] [type=submit]").click()
    expect(page.locator("[data-role=pause-running]")).to_be_visible()
    wrong["running"] = found(page)
    page.locator("[data-role=pause-end]").click()
    wrong["ending"] = found(page)
    assert {k: v for k, v in wrong.items() if v} == {}
    context.close()


def test_the_window_is_used_on_a_phone(browser, live_app):
    context = browser.new_context(locale="en-US", viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    page = _open(context, live_app)
    page.locator("[data-role=pause-add]").click()
    page.locator("[data-role=pause-length] button[data-value='set']").click()
    expect(page.locator("[name=pause_ends_at]")).to_be_visible()
    assert no_horizontal_overflow(page)
    context.close()


def test_a_channel_keeps_its_own_lowest_severity(context, live_app):
    page = _open(context, live_app)
    page.locator("[name=line_min_severity]").select_option("high")
    page.locator("form[data-role=channels] .actions [type=submit]").click()
    expect(page.locator("form[data-role=channels] .form-ok")).to_be_visible()
    assert live_app.ctx.settings.current().alerts.channels.line.min_severity == "high"
    page.goto(live_app.url + "/alerts/rules/new?only=special")
    page.goto(live_app.url + "/alert-rules")
    page.locator("tr[data-rule-id] a").first.click()
    expect(page.locator("[data-role=notify-channels]")).to_contain_text("LINE (High and above)")


def test_the_list_says_why_no_channel_had_an_alert(context, live_app):
    set_pce(live_app.ctx)
    _line_on(live_app.ctx)
    pauses.create(live_app.ctx, starts_at=None, ends_at=datetime.now(UTC) + timedelta(hours=2), note="", keep_critical=False, by="a")
    held = _alert(live_app.ctx, DeliveryStatus.PAUSED, pause_id=pauses.pauses(live_app.ctx).running.id)
    _alert(live_app.ctx, DeliveryStatus.BELOW_SEVERITY, subject="s2")
    page = context.new_page()
    sign_in(page, live_app.url)
    expect(page.locator("[data-delivery=paused]")).to_have_text("Maintenance")
    expect(page.locator("[data-delivery=below_severity]")).to_have_text("Below channel severity")
    page.goto(f"{live_app.url}/alerts/{held}")
    expect(page.locator("[data-role=deliveries] li")).to_contain_text("LINE: Not sent: maintenance window")
