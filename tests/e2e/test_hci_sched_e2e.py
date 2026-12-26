"""Rule schedules, 6.31.0 interaction review (A14, A15, A26, A29, A30, A44, A48–A50, A52, A59, B29, B33, C17, C22, C26,
C27; keys B3, B8; phone B2, B8). A schedule switches firewall policy at the time it names: the time is the display
zone's (or the schedule's own), a time that does not exist is said so, and what was confirmed is what is done."""
from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import pytest
from playwright.sync_api import expect

from illumio_ops.domain.rule_schedule import (
    Expiry,
    Weekly,
    local_instant,
    week_bars,
    zone,
)
from illumio_ops.services import rule_schedules as rs
from illumio_ops.services.rule_schedule_targets import TargetHit, TargetSearch
from illumio_ops.store import rule_schedules as store
from tests.e2e.conftest import no_horizontal_overflow, sign_in

RS = "/orgs/1/sec_policy/active/rule_sets/5"
OTHER = "/orgs/1/sec_policy/active/rule_sets/6"
NY = "America/New_York"


def _settings(live_app, *, display="UTC", write_key=True):
    s = live_app.ctx.settings
    s.update(s.current().revision, lambda d: (d["display"].update(timezone=display),
                                              d["pce"].update(write_api_key="wk" if write_key else "",
                                                              write_api_secret="ws" if write_key else "")))


def _hits(monkeypatch, *, limited=False):
    hits = [TargetHit(href=RS, is_ruleset=True, name="Backups", ruleset_name="Backups", summary="2 rules",
                      enabled=True, draft_pending=False, scheduled=False)]
    monkeypatch.setattr("illumio_ops.web.routes.rule_schedules.targets.search",
                        lambda ctx, q: TargetSearch(items=hits, limited=limited))


def _add(live_app, plan, *, href=RS, name="Backups", provision=False):
    pce = live_app.ctx.settings.current().pce
    with live_app.ctx.db() as conn:
        sid = store.create(conn, pce_url=pce.url, org_id=pce.org_id, href=href, is_ruleset=True, name=name,
                           ruleset_name=name, summary="2 rules", plan_json=plan.model_dump_json(), paused=False,
                           pce_status="active", by="a", at=datetime.now(UTC), provision=provision)
        conn.commit()
    return sid


def _change(live_app, sid, plan, provision):
    """Somebody else saves the schedule."""
    with live_app.ctx.db() as conn:
        store.update_schedule(conn, sid, plan.model_dump_json(), provision, datetime.now(UTC))
        conn.commit()


def _fake_writes(monkeypatch):
    """The PCE writes left out: the version check and the stored row are the real ones."""
    def update(ctx, sid, plan, *, provision, revision=None, now=None):
        with ctx.db() as conn:
            row = store.get(conn, sid)
            rs._same_revision(row, revision)
            store.update_schedule(conn, sid, plan.model_dump_json(), provision, datetime.now(UTC))
            conn.commit()
        return next(v for v in rs.schedules(ctx)[1] if v.id == sid)

    def create(ctx, *, href, plan, name, ruleset_name, summary, by, pce, provision=False, now=None):
        cfg = ctx.settings.current().pce
        with ctx.db() as conn:
            sid = store.create(conn, pce_url=cfg.url, org_id=cfg.org_id, href=href, is_ruleset=True, name=name,
                               ruleset_name=ruleset_name, summary=summary, plan_json=plan.model_dump_json(),
                               paused=False, pce_status="active", by=by, at=datetime.now(UTC), provision=provision)
            conn.commit()
        return next(v for v in rs.schedules(ctx)[1] if v.id == sid)
    monkeypatch.setattr("illumio_ops.web.routes.rule_schedules.rs.update", update)
    monkeypatch.setattr("illumio_ops.web.routes.rule_schedules.rs.create", create)


def _open(context, live_app, path="/rule-schedules"):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(live_app.url + path)
    page.locator("[data-role=rule-schedules], [data-role=rulesets]").first.wait_for()
    return page


def _pick(page):
    page.fill("input[name=rs_q]", "back")
    page.get_by_role("button", name="Search").click()
    page.locator("[data-role=rs-targets] input[name=rs_target]").first.check()


def _sent(page, method):
    """The JSON bodies the page sends with `method` to the schedules API."""
    bodies: list[dict] = []
    page.on("request", lambda r: bodies.append(json.loads(r.post_data or "{}"))
            if r.method == method and "/api/rule-schedules" in r.url else None)
    return bodies


def _sundays(year):
    """New York's switch days that year: the second Sunday of March, the first of November."""
    def nth_sunday(month, n):
        d = date(year, month, 1)
        d += timedelta(days=(6 - d.weekday()) % 7)
        return d + timedelta(weeks=n - 1)
    return nth_sunday(3, 2), nth_sunday(11, 1)


NEXT = datetime.now(UTC).year + 1
SPRING, FALL = _sundays(NEXT)


# ── A48: a new schedule is in the display zone ──────────────────────

def test_a_new_schedule_takes_the_display_zone_not_the_browsers(browser, live_app, monkeypatch):
    _settings(live_app, display="Asia/Taipei")
    _hits(monkeypatch)
    context = browser.new_context(locale="en-US", timezone_id="Europe/London", viewport={"width": 1280, "height": 900})
    try:
        page = _open(context, live_app)
        _pick(page)
        expect(page.locator("[data-role=rs-new] [data-role=rs-zone]")).to_have_text("Zone: Asia/Taipei")
        sent = _sent(page, "POST")
        page.get_by_role("button", name="Create schedule").click()
        expect(page.locator("[data-role=rs-error]")).to_be_visible()  # no write to a real PCE here
        assert sent and sent[0]["plan"]["timezone"] == "Asia/Taipei"
    finally:
        context.close()


# ── A49: an expiry is the instant its zone says; a skipped time is none ──

@pytest.mark.parametrize("display", ["Asia/Taipei", "UTC", NY])
@pytest.mark.parametrize("typed", [f"{SPRING}T02:30", f"{SPRING}T03:30", f"{FALL}T01:30"])
def test_an_expiry_is_read_in_its_zone_as_the_server_reads_it(context, live_app, monkeypatch, display, typed):
    _settings(live_app, display=display)
    _hits(monkeypatch)
    page = _open(context, live_app)
    _pick(page)
    page.get_by_role("button", name="Expiry").click()
    expect(page.locator("[data-role=rs-new]")).to_contain_text(f"Expires at ({display})")
    page.fill("input[name=rs_expire_at]", typed)
    want = local_instant(typed, display)
    create = page.get_by_role("button", name="Create schedule")
    if want is None:
        box = page.locator("input[name=rs_expire_at]")
        expect(box).to_have_attribute("aria-invalid", "true")
        expect(page.locator("#field-error-expire_at")).to_contain_text(f"There is no {typed.replace('T', ' ')} in {display}")
        expect(create).to_be_disabled()
        expect(page.locator("[data-role=rs-preview]")).to_have_count(0)
        return
    sent = _sent(page, "POST")
    expect(page.locator("[data-role=rs-preview]")).to_contain_text(f"{typed.replace('T', ' ')} ({display})")
    create.click()
    expect(page.locator("[data-role=rs-error]")).to_be_visible()
    [body] = sent
    assert datetime.fromisoformat(body["plan"]["expire_at"]) == want
    assert body["expire_local"] == typed and body["plan"]["timezone"] == display


# ── A48 for an existing schedule: its own zone, also while edited ───

def test_an_existing_schedule_keeps_and_shows_its_own_zone(context, live_app, monkeypatch):
    _settings(live_app, display="UTC")
    expiry_at = datetime.now(UTC).replace(microsecond=0) + timedelta(days=3, seconds=17)  # seconds: kept as they are
    sid = _add(live_app, Expiry(expire_at=expiry_at, timezone=NY))
    _fake_writes(monkeypatch)
    page = _open(context, live_app)
    expect(page.locator("[data-role=rs-plan]")).to_contain_text(NY)
    sent = _sent(page, "PUT")
    page.locator(f"[data-role=rs-edit-open][data-id='{sid}']").click()
    edit = page.locator("[data-role=rs-edit]")
    expect(edit.locator("[data-role=rs-own-zone]")).to_contain_text(NY)
    expect(edit).to_contain_text(f"Expires at ({NY})")
    expect(edit.locator("input[name=rs_expire_at]")).to_have_value(
        expiry_at.astimezone(zone(NY)).strftime("%Y-%m-%dT%H:%M"))
    # a change of only the mode: the expiry goes back as it is kept, to the second, in its own zone
    edit.locator("input[name=rs_provision]").check()
    edit.get_by_role("button", name="Save schedule").click()
    expect(page.locator("[data-role=rs-new]")).to_be_visible()
    [body] = sent
    assert body["plan"]["timezone"] == NY and body.get("expire_local") is None
    assert datetime.fromisoformat(body["plan"]["expire_at"]) == expiry_at


# ── A50, C22: the week in the display zone, not by colour alone ─────

def test_the_week_is_drawn_in_the_display_zone_and_names_the_others(context, live_app):
    _settings(live_app, display="Asia/Taipei")
    ny = Weekly(days=("mon",), start="09:00", end="18:00", timezone=NY, action="enable_in_window")
    utc = Weekly(days=("mon",), start="12:00", end="20:00", timezone="UTC", action="disable_in_window")
    a = _add(live_app, ny)
    b = _add(live_app, utc, href=OTHER, name="Web")
    page = _open(context, live_app)
    now = datetime.now(UTC)
    for sid, plan in ((a, ny), (b, utc)):
        row = page.locator(f"[data-role=rs-week-row][data-id='{sid}']")
        want = [f"{x.start}-{x.end}" for x in week_bars(plan, zone("Asia/Taipei"), now)]
        expect(row.locator("i[data-bar]")).to_have_count(len(want))
        assert [row.locator("i[data-bar]").nth(i).get_attribute("data-bar") for i in range(len(want))] == want
        expect(row).to_contain_text(f"in its own zone {plan.timezone}")
    # across Taipei's midnight: cut in two, Monday's evening and Tuesday's early hours
    assert [f"{x.day} {x.start}-{x.end}" for x in week_bars(utc, zone("Asia/Taipei"), now)] == [
        "mon 20:00-24:00", "tue 00:00-04:00"]
    row = page.locator(f"[data-role=rs-week-row][data-id='{b}']")
    expect(row.locator("i[data-action=disable]")).to_have_count(2)
    expect(row).to_contain_text("Disable in the window")
    expect(page.locator("[data-role=rs-week-legend]")).to_contain_text("striped")
    expect(page.locator("[data-role=rs-week-legend]")).to_contain_text("Asia/Taipei")


# ── A14: two people, one schedule ───────────────────────────────────

WINDOW = Weekly(days=("mon",), start="08:00", end="18:00", timezone="UTC", action="enable_in_window")
THEIRS = Weekly(days=("mon", "tue", "wed"), start="08:00", end="18:00", timezone="UTC", action="enable_in_window")


def _edit_after_theirs(context, live_app, monkeypatch):
    _settings(live_app)
    sid = _add(live_app, WINDOW)
    _fake_writes(monkeypatch)
    page = _open(context, live_app)
    page.locator(f"[data-role=rs-edit-open][data-id='{sid}']").click()
    edit = page.locator("[data-role=rs-edit]")
    edit.locator("input[name=rs_end]").fill("19:00")
    _change(live_app, sid, THEIRS, True)  # theirs: more days, and provisioning
    edit.get_by_role("button", name="Save schedule").click()
    return page, edit, sid


def test_a_save_over_somebody_elses_is_refused_and_both_are_shown(context, live_app, monkeypatch):
    _page, edit, sid = _edit_after_theirs(context, live_app, monkeypatch)
    expect(edit.locator("[data-role=rs-error]")).to_contain_text("nothing was saved")
    conflict = edit.locator("[data-role=rs-conflict]")
    expect(conflict.locator("[data-role=rs-conflict-theirs]")).to_contain_text("Mon Tue Wed")
    expect(conflict.locator("[data-role=rs-conflict-theirs]")).to_contain_text("Provision")
    expect(conflict.locator("[data-role=rs-conflict-mine]")).to_contain_text("08:00–19:00")
    expect(conflict.locator("[data-role=rs-conflict-mine]")).to_contain_text("Draft only")
    expect(edit.get_by_role("button", name="Save schedule")).to_be_disabled()
    with live_app.ctx.db() as conn:
        assert rs.plan_of(store.get(conn, sid)["plan_json"]) == THEIRS  # theirs stands
    conflict.locator("[data-role=rs-take-theirs]").click()
    expect(edit.locator("input[name=rs_day_wed]")).to_be_checked()
    expect(edit.locator("input[name=rs_end]")).to_have_value("18:00")
    expect(edit.locator("input[name=rs_provision]")).to_be_checked()


def test_keeping_mine_saves_over_theirs_only_when_asked(context, live_app, monkeypatch):
    page, edit, sid = _edit_after_theirs(context, live_app, monkeypatch)
    edit.locator("[data-role=rs-keep-mine]").click()
    expect(edit.locator("[data-role=rs-conflict]")).to_have_count(0)
    edit.get_by_role("button", name="Save schedule").click()
    expect(page.locator("[data-role=rs-new]")).to_be_visible()
    with live_app.ctx.db() as conn:
        row = store.get(conn, sid)
    assert rs.plan_of(row["plan_json"]).end == "19:00" and row["provision"] == 0


# ── A15: "check now" in the mode it ran in ──────────────────────────

def test_check_now_says_the_mode_it_ran_in(context, live_app, monkeypatch):
    _settings(live_app)
    _add(live_app, WINDOW, provision=False)  # the page shows "Draft only"; somebody switched it meanwhile
    monkeypatch.setattr("illumio_ops.web.routes.rule_schedules.rs.check_now",
                        lambda ctx, sid, **kw: rs.CheckResult(outcome="switched", item=rs.schedules(ctx)[1][0],
                                                              provision=True))
    page = _open(context, live_app)
    page.locator("[data-role=rs-check]").click()
    expect(page.locator("[data-role=rs-checked]")).to_contain_text("switched and provisioned")
    expect(page.locator("[data-role=announcer]")).to_contain_text("switched and provisioned")


# ── A29, A30, B29, A26: nothing typed is lost ───────────────────────

def test_a_changed_expiry_is_unsaved(context, live_app):
    _settings(live_app)
    sid = _add(live_app, Expiry(expire_at=datetime.now(UTC) + timedelta(days=2), timezone="UTC"))
    page = _open(context, live_app)
    page.locator(f"[data-role=rs-edit-open][data-id='{sid}']").click()
    box = page.locator("[data-role=rs-edit] input[name=rs_expire_at]")
    box.fill((datetime.now(UTC) + timedelta(days=5)).strftime("%Y-%m-%dT10:00"))
    dialogs = []
    page.once("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
    page.click(".sidenav .nav-item[data-nav='/fleet']")
    assert dialogs
    expect(box).to_be_visible()


def test_another_edit_asks_before_the_draft_goes(context, live_app):
    _settings(live_app)
    a = _add(live_app, WINDOW)
    b = _add(live_app, WINDOW, href=OTHER, name="Web")
    page = _open(context, live_app)
    page.locator(f"[data-role=rs-edit-open][data-id='{a}']").click()
    page.locator("[data-role=rs-edit] input[name=rs_day_fri]").check()
    page.once("dialog", lambda d: d.dismiss())
    page.locator(f"[data-role=rs-edit-open][data-id='{b}']").click()
    expect(page.locator("[data-role=rs-edit]")).to_contain_text("Backups")
    expect(page.locator("[data-role=rs-edit] input[name=rs_day_fri]")).to_be_checked()
    page.once("dialog", lambda d: d.accept())
    page.locator(f"[data-role=rs-edit-open][data-id='{b}']").click()
    expect(page.locator("[data-role=rs-edit]")).to_contain_text("Web")
    expect(page.locator("[data-role=rs-edit] input[name=rs_day_fri]")).not_to_be_checked()


def test_a_created_schedule_leaves_a_fresh_form(context, live_app, monkeypatch):
    _settings(live_app)
    _hits(monkeypatch)
    _fake_writes(monkeypatch)
    page = _open(context, live_app)
    _pick(page)
    page.locator("input[name=rs_provision]").check()
    page.locator("input[name=rs_day_sat]").check()
    page.get_by_role("button", name="Create schedule").click()
    expect(page.locator("[data-role=rs-list]")).to_contain_text("Backups")
    expect(page.locator("[data-role=announcer]")).to_contain_text("is created")
    expect(page.locator("[data-role=rs-targets]")).to_have_count(0)
    _pick(page)
    expect(page.locator("input[name=rs_provision]")).not_to_be_checked()  # not the last one's choice
    expect(page.locator("input[name=rs_day_sat]")).not_to_be_checked()


def test_what_is_typed_during_a_save_stays_unsaved(context, live_app, monkeypatch):
    _settings(live_app)
    sid = _add(live_app, WINDOW)
    _fake_writes(monkeypatch)
    page = _open(context, live_app)
    page.locator(f"[data-role=rs-edit-open][data-id='{sid}']").click()
    edit = page.locator("[data-role=rs-edit]")
    edit.locator("input[name=rs_day_tue]").check()
    held = []
    page.route("**/api/rule-schedules/*", lambda route: held.append(route) if route.request.method == "PUT"
               else route.continue_())
    edit.get_by_role("button", name="Save schedule").click()
    for _ in range(50):
        if held:
            break
        page.wait_for_timeout(50)
    edit.locator("input[name=rs_day_wed]").check()  # typed while the save is under way
    held[0].continue_()
    expect(edit.locator("[data-role=rs-kept]")).to_be_visible()
    expect(edit.locator("input[name=rs_day_wed]")).to_be_checked()
    with live_app.ctx.db() as conn:
        assert rs.plan_of(store.get(conn, sid)["plan_json"]).days == ("mon", "tue")
    dialogs = []
    page.once("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
    page.click(".sidenav .nav-item[data-nav='/fleet']")
    assert dialogs


# ── A44, A52: a failure is said, and stays said ─────────────────────

def test_a_failed_action_stays_after_the_list_is_read_again(context, live_app, monkeypatch):
    _settings(live_app)
    _add(live_app, WINDOW)

    def gone(*a, **kw):
        raise LookupError(1)
    monkeypatch.setattr("illumio_ops.web.routes.rule_schedules.rs.set_paused", gone)
    page = _open(context, live_app)
    with page.expect_response("**/api/rule-schedules"):  # the list read after the failure
        page.locator("[data-role=rs-pause]").click()
    expect(page.locator("[data-role=rs-op-error]")).to_contain_text("Backups")


def test_a_history_that_cannot_be_read_is_not_an_empty_one(context, live_app):
    _settings(live_app)
    page = context.new_page()
    page.route("**/api/rule-schedules/runs*", lambda route: route.fulfill(
        status=500, content_type="application/json",
        body=json.dumps({"ok": False, "data": None, "error": {"code": "internal", "message_key": "err_internal",
                                                             "params": {}, "field": None},
                         "meta": {"partial": False, "truncated": False, "notes": []}})))
    sign_in(page, live_app.url)
    page.goto(live_app.url + "/rule-schedules")
    runs = page.locator("[data-role=rs-runs]")
    expect(runs.locator("[data-role=rs-runs-error]")).to_contain_text("cannot be read")
    expect(runs.get_by_role("button", name="Try again")).to_be_visible()
    expect(runs).not_to_contain_text("No runs yet")


# ── B33: read again while open, without touching the editor ─────────

def test_the_page_reads_again_and_leaves_the_editor_alone(context, live_app):
    _settings(live_app)
    a = _add(live_app, WINDOW)
    page = context.new_page()
    page.clock.install()
    sign_in(page, live_app.url)
    page.goto(live_app.url + "/rule-schedules")
    page.locator(f"[data-role=rs-edit-open][data-id='{a}']").click()
    page.locator("[data-role=rs-edit] input[name=rs_end]").fill("19:30")
    expect(page.locator("[data-role=rs-read-at]")).to_contain_text("Read at")
    with live_app.ctx.db() as conn:  # the engine switched it meanwhile
        store.set_checked(conn, a, pce_status="active", live="enabled", at=datetime.now(UTC))
        conn.commit()
    _add(live_app, WINDOW, href=OTHER, name="Web")
    with page.expect_response("**/api/rule-schedules") as answer:
        page.clock.run_for(61_000)
    read_at = datetime.fromisoformat(answer.value.json()["data"]["read_at"])
    expect(page.locator("[data-role=rs-list]")).to_contain_text("Web")
    expect(page.locator("[data-role=rs-list]")).to_contain_text("Enabled")
    expect(page.locator("[data-role=rs-read-at]")).to_contain_text(read_at.strftime("%H:%M:%S"))  # the new read's time
    expect(page.locator("[data-role=rs-edit] input[name=rs_end]")).to_have_value("19:30")


# ── A59: a search cut at twenty rule sets says so ───────────────────

def test_a_target_search_cut_short_says_so(context, live_app, monkeypatch):
    _settings(live_app)
    _hits(monkeypatch, limited=True)
    page = _open(context, live_app)
    _pick(page)
    expect(page.locator("[data-role=rs-targets-limited]")).to_contain_text("More than 20 rulesets")


# ── C17: the rule set search is in the address ──────────────────────

def test_the_ruleset_search_is_in_the_address(context, live_app, monkeypatch):
    from illumio_ops.services import rulesets as rsb
    _settings(live_app)
    asked = []

    def browse(ctx, q):
        asked.append(q)
        return rsb.RulesetBrowse(total=0, limited=False, items=[])
    monkeypatch.setattr("illumio_ops.web.routes.rule_schedules.rulesets.browse", browse)
    page = _open(context, live_app, "/rule-schedules/rulesets")
    expect(page.locator("[data-role=rsb-count]")).to_be_visible()
    page.fill("input[name=rsb_q]", "back")
    with page.expect_response("**/api/rule-schedules/rulesets?q=back"):  # a reload before it takes the question back
        page.get_by_role("button", name="Search").click()
    expect(page).to_have_url(f"{live_app.url}/rule-schedules/rulesets?q=back")
    page.reload()
    expect(page.locator("input[name=rsb_q]")).to_have_value("back")
    expect(page.locator("[data-role=rsb-count]")).to_be_visible()
    assert asked[-1] == "back" and asked.count("back") == 2


# ── C26, C27, keys B3/B8: deleting says what goes with it ──────────

def test_delete_names_the_schedule_and_what_the_pce_is_asked(context, live_app, monkeypatch):
    _settings(live_app)
    sid = _add(live_app, WINDOW, provision=True)
    seen = {}

    def delete(ctx, schedule_id, *, by, revision=None, now=None):
        seen["revision"] = revision
        with ctx.db() as conn:
            rs._same_revision(store.get(conn, schedule_id), revision)
            store.delete(conn, schedule_id)
            conn.commit()
        return rs.DeleteResult(note_cleared=True, provisioned=True, status=None, detail=None)
    monkeypatch.setattr("illumio_ops.web.routes.rule_schedules.rs.delete", delete)
    page = _open(context, live_app)
    page.get_by_role("button", name="Delete the schedule of Backups (whole ruleset)").click()
    ask = page.locator("[data-role=rs-delete-confirm]")
    expect(ask).to_contain_text("Backups")
    expect(ask).to_contain_text("ruleset is provisioned")
    expect(ask.locator("[data-role=confirm-no]")).to_be_focused()  # Enter pressed once too often deletes nothing
    page.keyboard.press("Escape")
    expect(ask).to_have_count(0)
    page.get_by_role("button", name="Delete the schedule of Backups (whole ruleset)").click()
    # somebody switches it to Draft only after this was asked: what was confirmed is no longer what would be done
    _change(live_app, sid, WINDOW, False)
    page.locator("[data-role=rs-delete-confirm] [data-role=confirm-yes]").click()
    expect(page.locator("[data-role=rs-op-error]")).to_contain_text("was not deleted")
    expect(page.locator("[data-role=rs-list]")).to_contain_text("Draft only")
    page.get_by_role("button", name="Delete the schedule of Backups (whole ruleset)").click()
    expect(page.locator("[data-role=rs-delete-confirm]")).to_contain_text("nothing is provisioned")
    page.locator("[data-role=rs-delete-confirm] [data-role=confirm-yes]").click()
    expect(page.locator("[data-role=rs-deleted]")).to_contain_text("Backups")
    expect(page.locator("[data-role=rs-deleted]")).to_be_focused()
    expect(page.locator("[data-role=announcer]")).to_contain_text("is deleted")
    with live_app.ctx.db() as conn:
        assert store.get(conn, sid) is None


def test_row_buttons_name_their_schedule_and_the_editor_takes_the_focus(context, live_app):
    _settings(live_app)
    a = _add(live_app, WINDOW)
    _add(live_app, WINDOW, href=OTHER, name="Web")
    page = _open(context, live_app)
    for name in ("Check Web (whole ruleset) now", "Edit the schedule of Web (whole ruleset)",
                 "Pause the schedule of Web (whole ruleset)", "Delete the schedule of Web (whole ruleset)"):
        expect(page.get_by_role("button", name=name, exact=True)).to_have_count(1)
    page.locator(f"[data-role=rs-edit-open][data-id='{a}']").click()
    expect(page.locator("[data-role=rs-edit] h2")).to_be_focused()
    page.locator("[data-role=rs-edit-cancel]").click()
    expect(page.locator(f"[data-role=rs-edit-open][data-id='{a}']")).to_be_focused()


# ── phone (B2, B8) ─────────────────────────────────────────────────

def test_on_a_phone_the_week_and_the_rows_are_read_down_and_tapped_apart(browser, live_app):
    _settings(live_app)
    _add(live_app, Weekly(days=("mon", "fri"), start="22:00", end="06:00", timezone=NY, action="enable_in_window"))
    context = browser.new_context(locale="en-US", viewport={"width": 390, "height": 844}, has_touch=True)
    try:
        page = _open(context, live_app)
        expect(page.locator("[data-role=rs-week-row]")).to_have_count(1)
        assert no_horizontal_overflow(page)
        name = page.locator("[data-role=rs-week-row] .rs-week-name").bounding_box()
        cell = page.locator("[data-role=rs-week-row] .rs-week-cell").first.bounding_box()
        assert name and cell and cell["y"] >= name["y"] + name["height"] - 1  # the name above, the days under it
        buttons = page.locator("[data-role=rs-list] .rs-actions > button")
        boxes = [buttons.nth(i).bounding_box() for i in range(buttons.count())]
        assert all(b and b["height"] >= 44 for b in boxes)
        assert page.locator("[data-role=rs-list] td[data-label='Time']").is_visible()  # a card: each cell names its column
    finally:
        context.close()


# ── slip 3, 13, 14: not read is not "none"; a double press deletes once ──

def _fail(route):
    route.fulfill(status=500, content_type="text/html", body="<html>boom</html>")


def test_schedules_that_cannot_be_read_are_not_said_to_be_none(context, live_app, monkeypatch):
    _settings(live_app)
    _hits(monkeypatch)
    _add(live_app, WINDOW)
    page = context.new_page()
    page.route("**/api/rule-schedules", _fail)
    sign_in(page, live_app.url)
    page.goto(live_app.url + "/rule-schedules")
    shown = page.locator("[data-role=rule-schedules]")
    expect(shown.locator("[data-role=rs-load-error]")).to_be_visible()
    for none in ("No rule schedule yet", "Nothing scheduled", "No active weekly window"):
        expect(shown).not_to_contain_text(none)
    expect(shown.locator(".kpi").first).to_contain_text("Cannot be read")
    expect(page.locator("input[name=rs_q]")).to_be_disabled()  # nothing added on top of what may be there
    expect(page.locator("[data-role=rs-new-unread]")).to_be_visible()
    page.unroute("**/api/rule-schedules", _fail)
    shown.locator("[data-role=rs-load-error]").get_by_role("button", name="Try again").click()
    expect(shown.locator("[data-role=rs-list]")).to_contain_text("Backups")
    expect(page.locator("input[name=rs_q]")).to_be_enabled()


def test_a_double_press_on_confirm_deletes_once(context, live_app, monkeypatch):
    _settings(live_app)
    _add(live_app, WINDOW)
    calls = []

    def delete(ctx, schedule_id, *, by, revision=None, now=None):
        calls.append(schedule_id)
        with ctx.db() as conn:
            store.delete(conn, schedule_id)
            conn.commit()
        return rs.DeleteResult(note_cleared=True, provisioned=False, status=None, detail="draft_only")
    monkeypatch.setattr("illumio_ops.web.routes.rule_schedules.rs.delete", delete)
    page = _open(context, live_app)
    page.locator("[data-role=rs-delete]").click()
    page.locator("[data-role=rs-delete-confirm] [data-role=confirm-yes]").dblclick()
    expect(page.locator("[data-role=rs-deleted]")).to_contain_text("Backups")
    assert calls == [calls[0]]


def _held(page, method):
    """Requests of `method` to the schedules API held until released (an answer that comes late)."""
    held = []
    page.route("**/api/rule-schedules/*", lambda route: held.append(route) if route.request.method == method
               else route.continue_())
    return held


def _wait_for(page, held):
    for _ in range(100):
        if held:
            return
        page.wait_for_timeout(50)
    raise AssertionError("the request was not sent")


def test_a_late_save_does_not_close_the_editor_opened_after_it(context, live_app, monkeypatch):
    _settings(live_app)
    a = _add(live_app, WINDOW)
    b = _add(live_app, WINDOW, href=OTHER, name="Web")
    _fake_writes(monkeypatch)
    page = _open(context, live_app)
    page.locator(f"[data-role=rs-edit-open][data-id='{a}']").click()
    page.locator("[data-role=rs-edit] input[name=rs_day_tue]").check()
    held = _held(page, "PUT")
    page.locator("[data-role=rs-edit-save]").click()
    _wait_for(page, held)
    page.once("dialog", lambda d: d.accept())  # the editor of A still has its change on screen
    page.locator(f"[data-role=rs-edit-open][data-id='{b}']").click()
    edit = page.locator("[data-role=rs-edit]")
    expect(edit).to_contain_text("Web")
    edit.locator("input[name=rs_day_sun]").check()
    held[0].continue_()
    expect(page.locator("[data-role=announcer]")).to_contain_text("Backups (whole ruleset) is saved")
    expect(edit).to_contain_text("Web")  # still open, with what was typed in it
    expect(edit.locator("input[name=rs_day_sun]")).to_be_checked()


def test_a_weekly_time_the_zone_skips_is_said(context, live_app, monkeypatch):
    _settings(live_app, display=NY)
    _hits(monkeypatch)
    page = _open(context, live_app)
    _pick(page)
    page.locator("input[name=rs_day_sun]").check()
    page.fill("input[name=rs_start]", "02:30")
    page.fill("input[name=rs_end]", "04:00")
    said = page.locator("[data-role=rs-weekly-skipped]")
    expect(said).to_contain_text(f"there is no 02:30 in {NY}")
    first = said.inner_text().split("On ")[1].split(" ")[0]
    assert local_instant(f"{first}T02:30", NY) is None and date.fromisoformat(first).weekday() == 6
    page.fill("input[name=rs_start]", "04:30")
    page.fill("input[name=rs_end]", "05:00")
    expect(said).to_have_count(0)


def test_the_focus_stays_on_pause_and_check_now(context, live_app, monkeypatch):
    _settings(live_app)
    _add(live_app, WINDOW)
    monkeypatch.setattr("illumio_ops.web.routes.rule_schedules.rs.check_now",
                        lambda ctx, sid, **kw: rs.CheckResult(outcome="none", item=rs.schedules(ctx)[1][0], provision=False))
    page = _open(context, live_app)
    pause = page.locator("[data-role=rs-pause]")
    pause.focus()
    page.keyboard.press("Enter")
    expect(page.locator("[data-role=announcer]")).to_contain_text("is paused")
    expect(pause).to_have_text("Resume")
    expect(pause).to_be_focused()
    page.keyboard.press("Enter")
    expect(pause).to_have_text("Pause")
    check = page.locator("[data-role=rs-check]")
    check.focus()
    page.keyboard.press("Enter")
    expect(page.locator("[data-role=rs-checked]")).to_be_visible()
    expect(check).to_be_focused()


def test_a_re_read_under_an_open_question_does_not_change_what_is_deleted(context, live_app, monkeypatch):
    _settings(live_app)
    a = _add(live_app, WINDOW, provision=True)
    _add(live_app, WINDOW, href=OTHER, name="Web")
    page = _open(context, live_app)
    page.locator(f"[data-role=rs-delete][data-id='{a}']").click()
    expect(page.locator("[data-role=rs-delete-confirm]")).to_contain_text("ruleset is provisioned")
    _change(live_app, a, WINDOW, False)  # switched to Draft only by somebody else
    with page.expect_response("**/api/rule-schedules"):  # the list read again while the question is open
        page.get_by_role("button", name="Pause the schedule of Web (whole ruleset)").click()
    page.locator("[data-role=rs-delete-confirm] [data-role=confirm-yes]").click()
    expect(page.locator("[data-role=rs-op-error]")).to_contain_text("was not deleted")
    with live_app.ctx.db() as conn:
        assert store.get(conn, a) is not None
