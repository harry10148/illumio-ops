"""6.31.0: what operating the alert and rule pages ran into (tmp/hci-2026-12-25) — keys that saved what they should only
have moved to, a confirmation that named nothing, a press that sent twice, a phone that opened the alert below the
list, a mark that could not be found again, a list replaced under the reader."""
from __future__ import annotations

from datetime import UTC, datetime

from playwright.sync_api import expect

from illumio_ops.domain.alerting import Confidence, Trigger
from illumio_ops.domain.values import AlertRuleType, Severity
from illumio_ops.store import alerts as store
from tests.e2e.conftest import sign_in
from tests.e2e.test_alerts_e2e import seed
from tests.e2e.test_rules_page_e2e import _add_rules

RID = "e" * 32
RULE = {"id": RID, "name": "Sign-in failures", "pack_key": None, "enabled": True, "notify": True, "severity": None,
        "cooldown_minutes": 0, "throttle": None, "type": "event", "event_types": ["user.sign_in"], "status": "",
        "event_severity": "", "match_fields": {}, "threshold": "immediate", "threshold_count": 1, "window_minutes": 10}
PUT = "PUT"


def _requests(page, method: str, part: str) -> list:
    seen: list = []
    page.on("request", lambda r: seen.append(r) if r.method == method and part in r.url else None)
    return seen


def _active(page, expression: str):
    return page.evaluate(f"() => {{ const e = document.activeElement; return {expression}; }}")


def _focus_on(page, expression: str, expected) -> None:
    """The focus moves when the page has drawn what it goes to: wait for it, no longer than two seconds."""
    for _ in range(40):
        if _active(page, expression) == expected:
            return
        page.wait_for_timeout(50)
    assert _active(page, expression) == expected


def _said(page):
    return page.locator("[data-role=announcer]")


def _rules_page(context, live_app, query: str = ""):
    _add_rules(live_app, [RULE])
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/alert-rules{query}")
    return page


# ── the rules table and the rule form ───────────────────────────────────────

def test_arrow_keys_only_move_and_enter_saves_once(context, live_app):
    page = _rules_page(context, live_app)
    group = page.locator(f"tr[data-rule-id='{RID}'] [data-role=rule-state]")
    puts = _requests(page, PUT, f"/api/alert-rules/{RID}")
    group.locator("input[value=on]").focus()
    page.keyboard.press("ArrowRight")
    page.wait_for_timeout(300)
    moved = _active(page, "e && e.value")
    assert moved and moved != "on"  # the focus moved to the next state ...
    expect(group.locator("input[value=on]")).to_be_checked()  # ... and nothing was chosen or sent
    assert puts == []
    with page.expect_response(lambda r: r.request.method == PUT and r.url.endswith(f"/api/alert-rules/{RID}")):
        page.keyboard.press("Enter")
    expect(group.locator(f"input[value={moved}]")).to_be_checked()
    page.wait_for_timeout(200)
    assert len(puts) == 1
    assert _active(page, "e && e.value") == moved  # the focus stays where it was
    expect(_said(page)).to_contain_text("“Sign-in failures” set to")
    expect(page.locator(f"tr[data-rule-id='{RID}']").get_by_role("link", name="Edit “Sign-in failures”")).to_have_count(1)


def test_a_state_is_saved_over_somebody_elses_save_of_something_else(context, live_app):
    """The settings file has one revision: a channel saved in another tab refused the next state picked here."""
    page = _rules_page(context, live_app)
    row = page.locator(f"tr[data-rule-id='{RID}'] [data-role=rule-state]")
    row.wait_for()

    def elsewhere(d):
        d["siem"]["backlog_warn_rows"] = 7777
        next(r for r in d["alerts"]["rules"] if r["id"] == RID)["cooldown_minutes"] = 5
    live_app.ctx.settings.update(live_app.ctx.settings.current().revision, elsewhere)
    row.locator("input[value=off]").click()
    expect(row).to_have_attribute("data-state", "saved")
    s = live_app.ctx.settings.current()
    rule = next(r for r in s.alerts.rules if r.id == RID)
    assert (rule.enabled, rule.cooldown_minutes, s.siem.backlog_warn_rows) == (False, 5, 7777)


def test_enter_in_the_event_search_or_on_a_box_does_not_save_the_rule(context, live_app):
    page = _rules_page(context, live_app, f"?rule={RID}")
    form = page.locator("[data-role=rule-form]")
    puts = _requests(page, PUT, f"/api/alert-rules/{RID}")
    search = form.locator("input[name=event_search]")
    search.fill("user")
    search.press("Enter")
    box = form.locator("input[data-event-type]").first
    box.focus()
    page.keyboard.press("Enter")
    page.wait_for_timeout(400)
    assert puts == []
    expect(form).to_be_visible()


def test_opening_the_form_focuses_its_title_and_saving_returns_to_the_row(context, live_app):
    page = _rules_page(context, live_app, f"?rule={RID}")
    page.locator("[data-role=rule-form] [data-role=rule-form-title]").wait_for()
    _focus_on(page, "e && e.dataset.role", "rule-form-title")
    with page.expect_response(lambda r: r.request.method == PUT and r.url.endswith(f"/api/alert-rules/{RID}")):
        page.locator("[data-role=rule-form] button[type=submit]").click()
    expect(page.locator("[data-role=rule-form]")).to_have_count(0)
    expect(_said(page)).to_contain_text("“Sign-in failures” saved.")
    _focus_on(page, "e && e.closest('tr') && e.closest('tr').dataset.ruleId", RID)


def test_the_event_list_can_be_skipped_with_a_link_seen_only_when_focused(context, live_app):
    page = _rules_page(context, live_app, f"?rule={RID}")
    skip = page.locator("[data-role=rule-form] [data-role=skip-events]")
    skip.wait_for(state="attached")
    assert skip.evaluate("e => e.getBoundingClientRect().right") <= 0  # out of sight ...
    skip.focus()
    assert skip.evaluate("e => { const r = e.getBoundingClientRect(); return r.left >= 0 && r.width > 20; }")  # ... until reached
    page.keyboard.press("Enter")
    _focus_on(page, "e && e.dataset.role", "event-after")


def test_delete_names_the_rule_and_a_double_click_sends_one_delete(context, live_app):
    page = _rules_page(context, live_app, f"?rule={RID}")
    deletes = _requests(page, "DELETE", f"/api/alert-rules/{RID}")
    form = page.locator("[data-role=rule-form]")
    form.locator("[data-role=rule-delete]").click()
    confirm = form.locator("[data-role=delete-confirm-row]")
    expect(confirm).to_contain_text("Delete the rule “Sign-in failures”?")
    _focus_on(page, "e && e.dataset.role", "confirm-no")  # Enter pressed once too often deletes nothing
    confirm.locator("[data-role=confirm-yes]").dblclick()
    expect(page.locator("[data-role=rule-deleted]")).to_have_text("“Sign-in failures” deleted.")
    page.wait_for_timeout(300)
    assert len(deletes) == 1
    assert all(r.id != RID for r in live_app.ctx.settings.current().alerts.rules)


def test_a_conflict_says_what_each_side_changed(context, live_app):
    page = _rules_page(context, live_app, f"?rule={RID}")
    form = page.locator("[data-role=rule-form]")
    expect(form.locator("input[data-event-type='user.sign_in']")).to_be_checked()
    form.locator("input[name=name]").fill("Mine")

    def theirs(d):
        next(r for r in d["alerts"]["rules"] if r["id"] == RID).update(cooldown_minutes=30)
    live_app.ctx.settings.update(live_app.ctx.settings.current().revision, theirs)
    form.locator("button[type=submit]").click()
    expect(form.locator("[data-role=conflict-theirs]")).to_have_text("They changed: Cooldown")
    expect(form.locator("[data-role=conflict-mine]")).to_contain_text("You changed: ")
    expect(form.locator("[data-role=conflict-mine]")).not_to_contain_text("nothing")
    assert next(r for r in live_app.ctx.settings.current().alerts.rules if r.id == RID).name == RULE["name"]


def test_what_is_typed_while_a_save_is_on_its_way_stays(context, live_app):
    page = _rules_page(context, live_app, f"?rule={RID}")
    form = page.locator("[data-role=rule-form]")
    expect(form.locator("input[data-event-type='user.sign_in']")).to_be_checked()
    held = []
    page.route(lambda url: url.endswith(f"/api/alert-rules/{RID}"),
               lambda route: held.append(route) if route.request.method == PUT else route.continue_())
    form.locator("button[type=submit]").click()
    for _ in range(40):
        if held:
            break
        page.wait_for_timeout(50)
    assert len(held) == 1
    form.locator("input[name=name]").fill("Typed meanwhile")
    held[0].continue_()
    expect(_said(page)).to_contain_text("what you changed while it was saving is not saved yet")
    expect(form.locator("input[name=name]")).to_have_value("Typed meanwhile")


def test_an_address_range_is_refused_at_its_field(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/alert-rules?rule=new")
    form = page.locator("[data-role=rule-form]")
    form.locator("input[name=rule_kind][value=flow]").check()
    field = form.locator("input[name=src_ips]")
    if not field.is_visible():
        form.locator("details:has(input[name=src_ips]) > summary").first.click()
    field.fill("10.0.0.1-10.0.0.5")
    field.blur()
    error = form.locator("[data-role=ips-error]").first
    expect(error).to_contain_text("Ranges like “10.0.0.1-10.0.0.5” are not supported")
    expect(field).to_have_attribute("aria-invalid", "true")
    assert field.get_attribute("aria-describedby") == error.get_attribute("id")
    posts = _requests(page, "POST", "/api/alert-rules")
    form.locator("input[name=name]").fill("Range")
    form.locator("button[type=submit]").click()
    _focus_on(page, "e && e.name", "src_ips")
    page.wait_for_timeout(300)
    assert posts == []


def test_resetting_built_in_rules_lists_what_changes_first(context, live_app):
    def off(d):
        next(r for r in d["alerts"]["rules"] if r["pack_key"] == "rule_agent_tampering").update(enabled=False)
        next(r for r in d["alerts"]["rules"] if r["pack_key"] == "rule_anomaly_volume").update(notify_min_severity="medium")
    live_app.ctx.settings.update(live_app.ctx.settings.current().revision, off)
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/alert-rules")
    pack = page.locator("details[data-role=pack]")
    pack.locator("summary").click()
    pack.get_by_role("button", name="Reset built-in rules").click()
    changes = pack.locator("[data-role=pack-changes] li")
    expect(changes).to_have_count(2)
    expect(changes.first).to_contain_text("Off → Notify")
    expect(changes.nth(1)).to_contain_text("Medium → Send all")  # from which severity it notifies: said to be as shipped
    pack.locator("[data-role=confirm-yes]").click()
    expect(pack.locator("[data-role=pack-done]")).to_have_text("2 put back and 0 added among the built-in rules.")
    assert next(r for r in live_app.ctx.settings.current().alerts.rules if r.pack_key == "rule_agent_tampering").enabled
    pack.get_by_role("button", name="Reset built-in rules").click()  # nothing left to put back: nothing is asked
    expect(pack.locator("[data-role=pack-nothing]")).to_be_visible()
    expect(pack.locator("[data-role=confirm-yes]")).to_have_count(0)


# ── an alert ────────────────────────────────────────────────────────────────

def _lateral(ctx, subject="/orgs/1/workloads/w1"):
    now = datetime.now(UTC)
    t = Trigger(rule_id="b" * 32, rule_type=AlertRuleType.LATERAL, subject_key=f"fanout|{subject}",
                severity=Severity.HIGH, first_seen=now, last_seen=now, late=False, message_key="focus_title_fanout",
                params={"detector": "fanout", "account": subject, "host": "w1", "targets": 9}, facts={},
                evidence=None, confidence=Confidence())
    pce = ctx.settings.current().pce
    with ctx.db() as conn:
        return store.insert_alert(conn, pce_url=pce.url, org_id=pce.org_id, rule_name="", pack_key=None, trigger=t,
                                  at=now, channels=["line"], hold=None)


def test_a_note_pressed_twice_is_added_once(context, live_app):
    alert = seed(live_app.ctx)
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/alerts/{alert}")
    posts = _requests(page, "POST", f"/api/alerts/{alert}/notes")
    notes = page.locator("[data-role=notes]")
    notes.locator("textarea[name=note]").fill("Checked the disk")
    notes.locator("button[type=submit]").dblclick()
    expect(notes.locator("li")).to_have_count(1)
    page.wait_for_timeout(300)
    assert len(posts) == 1
    expect(_said(page)).to_contain_text("Note added.")


def test_a_mark_says_who_set_it_and_cancelling_it_says_notifications_are_back(context, live_app):
    alert = _lateral(live_app.ctx)
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/alerts/{alert}")
    form = page.locator("[data-role=mark-known]")
    form.locator("input[name=known_reason]").fill("Backup host")
    form.locator("input[name=known_scope]").nth(1).check()
    expect(form.locator("[data-role=known-scope-said]")).to_contain_text("Every")
    expect(form.locator("[data-role=known-scope-said]")).not_to_contain_text("/orgs/")
    form.locator("button[type=submit]").click()
    now = form.locator("[data-role=known-now]")
    expect(now).to_contain_text("Reason: Backup host")
    body = page.locator("[data-role=alert-body]")
    expect(body).to_contain_text("This kind is set not to notify: Backup host")
    # the same again is one mark, its reason the latest
    form.locator("input[name=known_reason]").fill("Nightly backup host")
    form.locator("input[name=known_scope]").nth(1).check()
    form.locator("button[type=submit]").click()
    expect(now.locator("li")).to_have_count(1)
    expect(now).to_contain_text("Reason: Nightly backup host")
    now.locator("[data-role=known-remove]").click()
    now.locator("[data-role=known-remove-confirm] [data-role=confirm-yes]").click()
    restored = "This kind notifies again: later detections like it are sent as usual."
    expect(form.locator("[data-role=known-restored]")).to_have_text(restored)
    expect(body).to_contain_text(restored)
    # what this alert itself was sent is the deliveries' to say, not the mark's (it was sent to LINE)
    expect(body).not_to_contain_text("not notified")
    expect(body).not_to_contain_text("tampering")
    expect(body).not_to_contain_text("set not to notify:")


def test_the_settings_list_of_marks_names_the_host_and_links_the_alert(context, live_app):
    alert = _lateral(live_app.ctx)
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/alerts/{alert}")
    form = page.locator("[data-role=mark-known]")
    form.locator("input[name=known_reason]").fill("Backup host")
    form.locator("button[type=submit]").click()
    expect(form.locator("[data-role=known-now]")).to_be_visible()
    page.goto(f"{live_app.url}/system/lateral")
    known = page.locator("[data-role=known-detections]")
    expect(known).to_contain_text("Backup host")
    expect(known).not_to_contain_text("/orgs/")
    expect(known.locator("[data-role=known-alert]")).to_have_attribute("href", f"/alerts/{alert}")


# ── the alerts list ─────────────────────────────────────────────────────────

def test_severities_add_up_in_the_address(context, live_app):
    seed(live_app.ctx, severity=Severity.CRITICAL, subject="a")
    seed(live_app.ctx, severity=Severity.HIGH, subject="b")
    seed(live_app.ctx, severity=Severity.LOW, subject="c")
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/?severity=critical,high")
    rows = page.locator("[data-role=alert-list] tbody tr[data-row]")
    expect(rows).to_have_count(2)
    for level, pressed in (("critical", "true"), ("high", "true"), ("low", "false")):
        expect(page.locator(f'[data-kpi="{level}"]')).to_have_attribute("aria-pressed", pressed)
    page.locator('[data-kpi="low"]').click()
    expect(rows).to_have_count(3)
    assert "severity=critical%2Chigh%2Clow" in page.url or "severity=critical,high,low" in page.url
    expect(_said(page)).not_to_have_text("")


def test_on_a_phone_an_alert_opens_its_page_and_back_keeps_the_list(browser, live_app):
    first = seed(live_app.ctx, subject="a")
    seed(live_app.ctx, subject="b")
    c = browser.new_context(locale="en-US", viewport={"width": 390, "height": 844})
    try:
        page = c.new_page()
        sign_in(page, live_app.url)
        rows = page.locator("[data-role=alert-list] tbody tr[data-row]")
        expect(rows).to_have_count(2)
        page.locator(f"[data-role=alert-list] tbody tr[data-row='{first}']").click()
        page.wait_for_url(f"{live_app.url}/alerts/{first}")
        page.locator("[data-role=alert-back]").click()
        expect(rows).to_have_count(2)
        assert f"alert={first}" in page.url
    finally:
        c.close()


def test_a_keyboard_opened_alert_takes_the_focus_and_escape_gives_it_back(context, live_app):
    first = seed(live_app.ctx, subject="a")
    seed(live_app.ctx, subject="b")
    page = context.new_page()
    sign_in(page, live_app.url)
    row = page.locator(f"[data-role=alert-list] tbody tr[data-row='{first}']")
    row.focus()
    page.keyboard.press("Enter")
    _focus_on(page, "e && Boolean(e.closest('[data-role=alert-detail-pane]'))", True)
    page.keyboard.press("Escape")
    _focus_on(page, "e && e.closest('tr') && e.closest('tr').dataset.row", str(first))
    assert "alert=" in page.url and page.evaluate("history.length") <= 3  # a pick replaces the entry


def test_new_alerts_are_announced_not_swapped_in(context, live_app):
    seed(live_app.ctx, subject="a")
    page = context.new_page()
    page.clock.install()
    sign_in(page, live_app.url)
    rows = page.locator("[data-role=alert-list] tbody tr[data-row]")
    expect(rows).to_have_count(1)
    expect(page.locator("[data-role=alerts-read-at]")).to_contain_text("List read at")
    seed(live_app.ctx, subject="b")
    with page.expect_response(lambda r: "/api/shell/status" in r.url):
        page.clock.run_for(61_000)
    banner = page.locator("[data-role=alerts-new]")
    expect(banner).to_contain_text("1 new alert")
    expect(rows).to_have_count(1)  # the list stays as it was read
    banner.locator("[data-role=alerts-load-new]").click()
    expect(rows).to_have_count(2)
    expect(banner).to_have_count(0)


def test_a_list_being_read_says_so(context, live_app):
    seed(live_app.ctx)
    page = context.new_page()
    sign_in(page, live_app.url)
    held: list = []
    holding = [True]
    page.route(lambda url: "/api/alerts?" in url,
               lambda route: held.append(route) if holding[0] else route.continue_())
    page.goto(f"{live_app.url}/?days=30")
    expect(page.locator("[data-role=alerts-loading]")).to_have_text("Loading…")
    expect(page.locator('[data-kpi="high"]')).to_contain_text("Loading…")
    holding[0] = False
    for route in held:
        route.continue_()
    expect(page.locator("[data-role=alert-list] tbody tr[data-row]")).to_have_count(1)
    expect(page.locator("[data-role=alerts-loading]")).to_have_count(0)


def test_a_fraction_of_connections_is_asked_for_as_a_whole_number(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/alert-rules?rule=new")
    form = page.locator("[data-role=rule-form]")
    form.locator("input[name=rule_kind][value=flow]").check()
    box = form.locator("input[name=threshold]")
    box.fill("2.5")
    expect(box).to_have_js_property("validationMessage", "Enter a whole number, 1 or more.")


def test_switching_the_kind_and_back_keeps_what_was_picked(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/alert-rules?rule=new")
    form = page.locator("[data-role=rule-form]")
    box = form.locator("input[data-event-type='user.sign_in']")
    box.check()
    form.locator("input[name=rule_kind][value=flow]").check()
    expect(box).to_have_count(0)
    form.locator("input[name=rule_kind][value=event]").check()
    expect(form.locator("input[data-event-type='user.sign_in']")).to_be_checked()


def test_evaluate_now_pressed_twice_asks_once(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/alert-rules")
    posts = _requests(page, "POST", "/api/alert-rules/evaluate-now")
    page.locator("[data-role=evaluate-now]").wait_for()
    expect(page.locator("[data-role=evaluate-now]")).to_be_enabled()
    with page.expect_response(lambda r: r.url.endswith("/api/alert-rules/evaluate-now")):  # no scheduler here: 503
        page.locator("[data-role=evaluate-now]").dblclick()
    page.wait_for_timeout(300)
    assert len(posts) == 1


def test_the_next_page_starts_at_the_top_of_the_list(context, live_app):
    for i in range(110):  # a second page as long as the first: it does not come to the top by being short
        seed(live_app.ctx, subject=f"s{i}")
    page = context.new_page()
    sign_in(page, live_app.url)
    rows = page.locator("[data-role=alert-list] tbody tr[data-row]")
    expect(rows).to_have_count(50)
    page.get_by_role("button", name="Next").click()
    expect(page.get_by_text("Page 2 of 3")).to_be_visible()
    expect(rows).to_have_count(50)
    for _ in range(40):  # the list's top comes into view once the page has its rows
        if page.locator("[data-role=alert-filters]").evaluate(
                "e => { const r = e.getBoundingClientRect(); return r.top >= -1 && r.top < window.innerHeight; }"):
            break
        page.wait_for_timeout(50)
    else:
        raise AssertionError("the next page did not start at the top of the list")
    assert "alert=" not in page.url or page.evaluate("history.length") <= 3
