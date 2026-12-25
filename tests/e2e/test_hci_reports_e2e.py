"""Reports, as people use them (6.31.0 interaction review, reports group): what is typed stays, a click acts once and on
what was shown, answers that come late do not replace newer ones, and a list that cannot be read says so."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from playwright.sync_api import expect

from illumio_ops.services import custom_reports as cr
from illumio_ops.services.workbench import EventRequest
from tests.e2e.conftest import sign_in

NOW = datetime.now(UTC)


def _events(kind: str) -> EventRequest:
    return EventRequest(mode="events", start=NOW - timedelta(days=1), end=NOW, view="detail", event_types=(kind,))


def _custom(ctx, name="Watch", titles=("A", "B", "C")) -> int:
    rid = None
    for title in titles:
        rid = cr.add_section(ctx, report_id=rid, name=name, title=title, request=_events(title.lower()), by="t",
                             now=NOW).id
    assert rid is not None
    return rid


def _titles(ctx, rid):
    return [s.title for s in cr.get(ctx, rid).sections]


def _schedule(ctx, rid, name="Nightly watch"):
    def add(d):
        d["reports"]["schedules"] = [*d["reports"]["schedules"], {
            "id": "a" * 32, "name": name, "enabled": True, "report_type": "custom", "lookback_days": 7,
            "custom_id": rid, "frequency": "daily", "day_of_week": None, "day_of_month": None, "hour": 1,
            "minute": 0, "formats": ["html"], "email": False, "recipients": [], "lang": None, "keep": 5}]
    ctx.settings.update(ctx.settings.current().revision, add)


# --- custom report sections (A03, A04, C24) ---

def test_section_removal_asks_by_name_and_acts_once(context, live_app):
    rid = _custom(live_app.ctx)
    _schedule(live_app.ctx, rid)
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/reports")
    rep = page.locator(f"[data-role=custom-report][data-custom-id='{rid}']")
    rep.locator("[data-role=custom-section-remove]").first.click()
    ask = rep.locator("[data-role=custom-section-remove-confirm]")
    expect(ask).to_contain_text("“A”")
    expect(ask).to_contain_text("Watch")
    expect(ask).to_contain_text("Nightly watch")  # a schedule makes it: what it changes is said
    removes = []
    page.on("request", lambda r: removes.append(r.url) if r.url.endswith("/remove") else None)
    ask.locator("[data-role=confirm-yes]").dblclick()
    expect(rep.locator("[data-role=custom-section]")).to_have_count(2)
    assert _titles(live_app.ctx, rid) == ["B", "C"] and len(removes) == 1
    # the focus goes on to the section that took its place
    assert page.evaluate("document.activeElement.dataset.role") == "custom-section-remove"
    expect(page.locator("[data-role=announcer]")).to_contain_text("Removed “A”")


def test_stale_page_does_not_remove_the_section_that_moved_up(context, live_app):
    rid = _custom(live_app.ctx)
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/reports")
    rep = page.locator(f"[data-role=custom-report][data-custom-id='{rid}']")
    expect(rep.locator("[data-role=custom-section]")).to_have_count(3)
    # another administrator removes A meanwhile
    cr.remove_section(live_app.ctx, rid, 0, version=cr.get(live_app.ctx, rid).version, now=NOW)
    rep.locator("[data-role=custom-section-remove]").nth(1).click()  # B, as this page shows it
    rep.locator("[data-role=custom-section-remove-confirm] [data-role=confirm-yes]").click()
    expect(rep.locator("[data-role=custom-error]")).to_contain_text("changed while this page was open")
    expect(rep.locator("[data-role=custom-section]")).to_have_count(2)  # read again
    assert _titles(live_app.ctx, rid) == ["B", "C"]
    # opening B as the old page shows it is refused the same way (before: the section now in that place opened)
    cr.remove_section(live_app.ctx, rid, 0, version=cr.get(live_app.ctx, rid).version, now=NOW)
    rep.locator("[data-role=custom-section-open]").first.click()
    expect(rep.locator("[data-role=custom-error]")).to_contain_text("changed while this page was open")
    assert "/reports" in page.url


def test_section_reopened_with_a_way_back(context, live_app):
    rid = _custom(live_app.ctx, titles=("A", "B"))
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/reports")
    with page.expect_request("**/api/workbench/run") as ran:
        page.locator(f"[data-custom-id='{rid}'] [data-role=custom-section-open]").nth(1).click()
    assert ran.value.post_data_json["request"]["event_types"] == ["b"]
    page.go_back()
    expect(page.locator(f"[data-custom-id='{rid}']")).to_have_count(1)


def test_custom_report_delete_names_it(context, live_app):
    _custom(live_app.ctx, name="Gone soon", titles=("A",))
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/reports")
    page.locator("[data-role=custom-delete]").click()
    ask = page.locator("[data-role=custom-delete-confirm]")
    expect(ask).to_contain_text("“Gone soon”")
    page.keyboard.press("Escape")
    expect(ask).to_have_count(0)
    page.locator("[data-role=custom-delete]").click()
    page.locator("[data-role=custom-delete-confirm] [data-role=confirm-yes]").click()
    expect(page.locator("[data-role=custom-none]")).to_have_count(1)


# --- saving a workbench view as a section (A35, B31) ---

def test_save_section_once_and_what_is_typed_meanwhile_stays(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/investigate")
    page.locator("[data-role=save-section]").click()
    form = page.locator("[data-role=save-section-form]")
    form.locator("input[name=custom-name]").fill("Twice")
    form.locator("input[name=section-title]").fill("First")
    held, sent = [], []
    page.route("**/api/custom-reports/sections", lambda route: (sent.append(1), held.append(route) if len(sent) == 1
                                                                 else route.continue_()))
    form.locator("button[type=submit]").dblclick()
    page.wait_for_timeout(300)
    assert len(sent) == 1  # the second press did nothing
    form.locator("input[name=section-title]").fill("Second")  # typed while the first is being saved
    held[0].continue_()
    expect(form.locator("[data-role=save-section-done]")).to_have_count(1)
    expect(form.locator("input[name=section-title]")).to_have_value("Second")
    # the next save goes into the report just made, not into a second new one
    expect(form.locator("input[name=custom-name]")).to_have_count(0)
    form.locator("button[type=submit]").click()
    expect(form.locator("[data-role=save-section-done]")).to_contain_text("2")
    [rep] = cr.list_reports(live_app.ctx)
    assert [s.title for s in rep.sections] == ["First", "Second"]
    # the same again is refused and said
    form.locator("input[name=section-title]").fill("Second")
    form.locator("button[type=submit]").click()
    expect(form.locator("[data-role=save-section-error]")).to_contain_text("already has a section")


def test_unsaved_section_title_asked_about_before_leaving(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/investigate")
    page.locator("[data-role=save-section]").click()
    page.locator("[data-role=save-section-form] input[name=section-title]").fill("Half typed")
    asked = []
    page.once("dialog", lambda d: (asked.append(d.message), d.dismiss()))
    page.locator(".sidenav .nav-item[data-nav='/reports']").click()
    page.wait_for_timeout(300)
    assert asked and "/investigate" in page.url
    expect(page.locator("[data-role=save-section-form] input[name=section-title]")).to_have_value("Half typed")


# --- report schedules (A16, A26, A28, C04, C05, keys B3/B8/B10) ---

def _sched(ctx, name="Nightly", **kw) -> str:
    import uuid
    sid = uuid.uuid4().hex
    schedule = {"id": sid, "name": name, "enabled": True, "report_type": "audit", "lookback_days": 7,
                "frequency": "daily", "day_of_week": None, "day_of_month": None, "hour": 8, "minute": 0,
                "formats": ["html"], "email": False, "recipients": [], "lang": None, "keep": 30, "filter": None, **kw}
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["reports"]["schedules"].append(schedule))
    return sid


def _saved(ctx, sid):
    return next(s for s in ctx.settings.current().reports.schedules if s.id == sid)


def _schedules_page(page, live_app):
    page.goto(f"{live_app.url}/reports?tab=schedules")
    page.wait_for_selector("[data-role=schedule-list]")


def test_edit_waits_for_a_toggle_and_a_run(context, live_app):
    sid = _sched(live_app.ctx)
    page = context.new_page()
    sign_in(page, live_app.url)
    _schedules_page(page, live_app)
    row = page.locator(f"tr[data-schedule-id='{sid}']")
    held = []
    page.route(f"**/api/report-schedules/{sid}", lambda route: held.append(route))
    row.locator("[role=switch]").click()
    page.wait_for_timeout(200)
    assert held
    expect(row.locator("[data-role=schedule-edit]")).to_be_disabled()  # A16: the editor would keep the old value
    held[0].continue_()
    expect(row.locator("[data-role=schedule-edit]")).to_be_enabled()
    assert _saved(live_app.ctx, sid).enabled is False
    runs = []
    page.route(f"**/api/report-schedules/{sid}/run", lambda route: runs.append(route))
    row.locator("[data-role=schedule-run]").click()
    page.wait_for_timeout(200)
    expect(row.locator("[data-role=schedule-edit]")).to_be_disabled()  # A28: a run's answer would take the editor away
    runs[0].continue_()
    expect(page.locator("[data-role=report-list]")).to_have_count(1)


def test_typed_while_saving_stays_and_a_new_schedule_is_saved_once(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    _schedules_page(page, live_app) if live_app.ctx.settings.current().reports.schedules else page.goto(
        f"{live_app.url}/reports?tab=schedules")
    page.locator("[data-role=schedule-add]").click()
    editor = page.locator("[data-role=schedule-editor]")
    editor.locator("input[name=name]").fill("First name")
    editor.locator("select[name=frequency]").select_option("daily")
    held, sent = [], []
    page.route("**/api/report-schedules", lambda route: (sent.append(route.request.method), held.append(route)
                                                         if route.request.method == "POST" and not held else route.continue_()))
    editor.locator("[data-role=schedule-save]").click()
    page.wait_for_timeout(200)
    editor.locator("input[name=name]").fill("Second name")
    held[0].continue_()
    expect(page.locator("[data-role=schedule-list] tr")).to_have_count(2)  # head + the new one
    expect(editor.locator("input[name=name]")).to_have_value("Second name")  # A26: not closed over it
    [saved] = live_app.ctx.settings.current().reports.schedules
    assert saved.name == "First name"
    editor.locator("[data-role=schedule-save]").click()
    expect(editor).to_have_count(0)
    [saved] = live_app.ctx.settings.current().reports.schedules  # the second save updated it
    assert saved.name == "Second name"
    expect(page.locator("[data-role=announcer]")).to_contain_text("Saved the schedule “Second name”")
    assert page.evaluate("document.activeElement.dataset.role") == "schedule-edit"


def test_a_two_day_lookback_is_kept(context, live_app):
    sid = _sched(live_app.ctx, lookback_days=2, report_type="traffic")
    page = context.new_page()
    sign_in(page, live_app.url)
    _schedules_page(page, live_app)
    page.locator(f"tr[data-schedule-id='{sid}'] [data-role=schedule-edit]").click()
    editor = page.locator("[data-role=schedule-editor]")
    expect(editor.locator("select[name=lookback_days]")).to_have_value("2")
    editor.locator("input[name=name]").fill("Renamed")
    editor.locator("[data-role=schedule-save]").click()
    expect(editor).to_have_count(0)
    assert (_saved(live_app.ctx, sid).name, _saved(live_app.ctx, sid).lookback_days) == ("Renamed", 2)


def test_a_filter_left_wrong_on_another_type_does_not_hold_save(context, live_app):
    sid = _sched(live_app.ctx, report_type="traffic")
    page = context.new_page()
    sign_in(page, live_app.url)
    _schedules_page(page, live_app)
    page.locator(f"tr[data-schedule-id='{sid}'] [data-role=schedule-edit]").click()
    editor = page.locator("[data-role=schedule-editor]")
    editor.locator("[data-role=report-filter] > details > summary").click()
    editor.locator("input[name=ports]").fill("not a port")
    editor.locator("input[name=ports]").blur()
    expect(editor.locator("[data-role=schedule-save]")).to_be_disabled()
    editor.locator("select[name=report_type]").select_option("audit")
    expect(editor.locator("[data-role=schedule-save]")).to_be_enabled()
    editor.locator("[data-role=schedule-save]").click()
    expect(editor).to_have_count(0)
    assert _saved(live_app.ctx, sid).report_type.value == "audit" and _saved(live_app.ctx, sid).filter is None


def test_another_setting_saved_meanwhile_is_no_conflict_but_this_schedule_is(context, live_app):
    sid = _sched(live_app.ctx)
    page = context.new_page()
    sign_in(page, live_app.url)
    _schedules_page(page, live_app)
    page.locator(f"tr[data-schedule-id='{sid}'] [data-role=schedule-edit]").click()
    editor = page.locator("[data-role=schedule-editor]")
    editor.locator("input[name=name]").fill("Mine")
    ctx = live_app.ctx
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["reports"].update(retention_days=33))
    editor.locator("[data-role=schedule-save]").click()
    expect(editor).to_have_count(0)  # another setting: saved over the new revision without asking
    assert _saved(ctx, sid).name == "Mine"
    page.locator(f"tr[data-schedule-id='{sid}'] [data-role=schedule-edit]").click()
    editor.locator("input[name=name]").fill("Mine again")
    _change(ctx, sid, hour=3)
    editor.locator("[data-role=schedule-save]").click()
    expect(editor).to_have_count(0)  # another part of this schedule: both are kept, and nothing is asked
    assert (_saved(ctx, sid).name, _saved(ctx, sid).hour) == ("Mine again", 3)


def _change(ctx, sid, **fields):
    """Somebody else's save of this schedule."""
    def theirs(d):
        next(s for s in d["reports"]["schedules"] if s["id"] == sid).update(fields)
    ctx.settings.update(ctx.settings.current().revision, theirs)


@pytest.mark.parametrize(("answer", "name", "lang"), [("schedule-keep-mine", "Mine", "zh_TW"), ("schedule-take-theirs", "Theirs", "zh_TW")])
def test_a_schedule_two_people_changed_asks_about_what_both_changed(context, live_app, answer, name, lang):
    ctx = live_app.ctx
    sid = _sched(ctx, name="Weekly audit")
    page = context.new_page()
    sign_in(page, live_app.url)
    _schedules_page(page, live_app)
    page.locator(f"tr[data-schedule-id='{sid}'] [data-role=schedule-edit]").click()
    editor = page.locator("[data-role=schedule-editor]")
    editor.locator("input[name=name]").fill("Mine")
    _change(ctx, sid, name="Theirs", hour=3)
    editor.locator("[data-role=schedule-save]").click()
    box = editor.locator("[data-role=schedule-conflict]")
    expect(box).to_contain_text("Theirs")
    assert "03:00" not in box.inner_text()  # only they changed the time: not asked about
    assert editor.locator("input[name=name]").input_value() == "Mine"
    expect(editor.locator("[data-role=schedule-save]")).to_be_disabled()
    editor.locator("select[name=lang]").select_option(lang)  # typed before the question is answered: kept either way
    box.locator(f"[data-role={answer}]").click()
    if answer == "schedule-take-theirs":
        expect(editor.locator("input[name=name]")).to_have_value("Theirs")
        editor.locator("[data-role=schedule-save]").click()
    expect(editor).to_have_count(0)
    s = _saved(ctx, sid)
    assert (s.name, s.hour, s.lang.value) == (name, 3, lang)


def test_schedule_delete_asks_by_name_cancel_first_escape_and_names_on_buttons(context, live_app):
    sid = _sched(live_app.ctx, name="Weekly audit")
    page = context.new_page()
    sign_in(page, live_app.url)
    _schedules_page(page, live_app)
    row = page.locator(f"tr[data-schedule-id='{sid}']")
    for role, name in (("schedule-run", "Run “Weekly audit” now"), ("schedule-edit", "Edit “Weekly audit”"),
                       ("schedule-delete", "Delete “Weekly audit”")):
        assert row.locator(f"[data-role={role}]").get_attribute("aria-label") == name
    assert row.locator("[role=switch]").get_attribute("aria-label") == "Enable “Weekly audit”"
    assert page.locator("[data-role=schedule-list] thead th").last.inner_text().strip() != "" or \
        page.locator("[data-role=schedule-list] thead th .sr-only").count() == 1
    row.locator("[data-role=schedule-delete]").click()
    ask = row.locator("[data-role=schedule-delete-confirm]")
    expect(ask).to_contain_text("“Weekly audit”")
    assert page.evaluate("document.activeElement.dataset.role") == "confirm-no"  # Enter twice deletes nothing
    page.keyboard.press("Escape")
    expect(ask).to_have_count(0)
    assert page.evaluate("document.activeElement.dataset.role") == "schedule-delete"
    row.locator("[data-role=schedule-delete]").click()
    deletes = []
    page.on("request", lambda r: deletes.append(r) if r.method == "DELETE" else None)
    ask.locator("[data-role=confirm-yes]").dblclick()  # slip 13: twice is one DELETE
    expect(row).to_have_count(0)
    page.wait_for_timeout(300)
    assert len(deletes) == 1
    expect(page.locator("[data-role=announcer]")).to_contain_text("Deleted the schedule “Weekly audit”")
    assert page.evaluate("document.activeElement.dataset.role") == "schedule-add"


def test_schedule_recipients_split_on_full_width_and_wrong_ones_named(context, live_app):
    sid = _sched(live_app.ctx)
    page = context.new_page()
    sign_in(page, live_app.url)
    _schedules_page(page, live_app)
    page.locator(f"tr[data-schedule-id='{sid}'] [data-role=schedule-edit]").click()
    editor = page.locator("[data-role=schedule-editor]")
    editor.locator("input[name=email]").check()
    box = editor.locator("input[name=recipients]")
    box.fill("a@example.com；b@example.com，nobody")
    expect(editor.locator("[data-role=recipients-bad]")).to_contain_text("nobody")
    expect(editor.locator("[data-role=schedule-save]")).to_be_disabled()
    box.fill("a@example.com；b@example.com，c@example.com")
    editor.locator("[data-role=schedule-save]").click()
    expect(editor).to_have_count(0)
    assert list(_saved(live_app.ctx, sid).recipients) == ["a@example.com", "b@example.com", "c@example.com"]


# --- the generate form (A32, A33, slip 2) ---

def _made(ctx, n=1):
    from illumio_ops.domain.values import ReportType
    from illumio_ops.services.reports import generate
    from illumio_ops.services.reports.registry import ReportParams
    ids = [generate.enqueue(ctx, ReportParams(report_type=ReportType.NEW_CONNECTIONS), trigger="manual",
                            schedule_id=None, now=datetime.now(UTC)) for _ in range(n)]
    generate.run_queued(ctx)
    return ids


def _templates(page, live_app):
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/reports")
    page.wait_for_selector("[data-role=report-catalog]")


def _open_generate(page, kind):
    page.locator(f"[data-report-type={kind}] button[aria-expanded]").click()
    panel = page.locator(f"[data-role=generate-panel][data-for={kind}]")
    expect(panel).to_be_visible()
    return panel


def test_generate_form_kept_over_a_resize_and_a_tab(context, live_app):
    page = context.new_page()
    page.set_viewport_size({"width": 1440, "height": 900})
    _templates(page, live_app)
    panel = _open_generate(page, "traffic")
    panel.locator("select[name=lang]").select_option("zh_TW")
    panel.locator("[data-role=report-filter] > details > summary").click()
    panel.locator("input[name=ports]").fill("80, 44")  # typed, not yet read as ports
    cols = lambda: page.evaluate("getComputedStyle(document.querySelector('.rpt-grid')).gridTemplateColumns.split(' ').length")
    before = cols()
    page.set_viewport_size({"width": 900, "height": 900})
    page.wait_for_timeout(300)
    assert cols() != before  # the panel now follows another row
    expect(panel.locator("select[name=lang]")).to_have_value("zh_TW")
    expect(panel.locator("input[name=ports]")).to_have_value("80, 44")
    page.click("[data-tab=schedules]")
    page.click("[data-tab=templates]")
    expect(panel.locator("input[name=ports]")).to_have_value("80, 44")
    # another template asks first; No keeps the form
    asked = []
    page.once("dialog", lambda d: (asked.append(1), d.dismiss()))
    page.locator("[data-report-type=audit] button[aria-expanded]").click()
    assert asked
    expect(panel.locator("select[name=lang]")).to_have_value("zh_TW")


def test_generate_once_and_recipients_split_and_named(context, live_app):
    ctx = live_app.ctx
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["alerts"]["channels"]["smtp"].update(
        enabled=True, host="127.0.0.1", sender="ops@example.com", recipients=["ops@example.com"]))
    page = context.new_page()
    _templates(page, live_app)
    panel = _open_generate(page, "audit")
    panel.locator("input[name=email]").check()
    panel.locator("input[name=recipients]").fill("a@example.com；b@example.com，oops")
    expect(panel.locator("[data-role=recipients-bad]")).to_contain_text("oops")
    expect(panel.locator("[data-role=generate-submit]")).to_be_disabled()
    panel.locator("input[name=recipients]").fill("a@example.com；b@example.com，c@example.com")
    posts = []
    page.on("request", lambda r: posts.append(r) if r.method == "POST" and r.url.endswith("/api/reports") else None)
    panel.locator("[data-role=generate-submit]").dblclick()
    expect(page.locator("[data-role=report-list]")).to_have_count(1)
    page.wait_for_timeout(300)
    assert len(posts) == 1
    assert posts[0].post_data_json["recipients"] == ["a@example.com", "b@example.com", "c@example.com"]


# --- the produced reports (C06, C08, C10, C17, slip 8/9, phone B9/B10) ---

def test_history_page_in_the_address_and_an_emptied_last_page_falls_back(context, live_app):
    ids = _made(live_app.ctx, 51)
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/reports?tab=produced&page=2")
    rows = page.locator("[data-role=report-list] tbody tr")
    expect(rows).to_have_count(1)
    expect(page.locator("[data-role=report-pager]")).to_contain_text("2")
    row = page.locator(f"[data-report-id='{ids[0]}']")
    row.locator("[data-role=report-delete]").click()
    row.locator("[data-role=report-delete-confirm] [data-role=confirm-yes]").click()
    expect(rows).to_have_count(50)  # page one, not an empty second page
    assert "page=" not in page.url
    expect(page.locator("[data-role=announcer]")).to_contain_text("Deleted the report")


def test_a_late_answer_for_another_page_is_dropped(context, live_app):
    _made(live_app.ctx, 51)
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/reports?tab=produced")
    rows = page.locator("[data-role=report-list] tbody tr")
    expect(rows).to_have_count(50)
    held = []
    page.route("**/api/reports?page=2", lambda route: held.append(route))
    page.locator("[data-role=report-pager] button").last.click()
    page.wait_for_timeout(200)
    page.locator("[data-role=report-pager] button").first.click()
    page.wait_for_timeout(300)
    held[0].continue_()
    page.wait_for_timeout(500)
    expect(rows).to_have_count(50)  # page one, as the address says
    assert "page=" not in page.url


def test_loading_and_read_failures_are_said(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    held = []
    page.route("**/api/reports/catalog", lambda route: held.append(route))
    page.goto(f"{live_app.url}/reports")
    expect(page.locator("[data-role=loading]").first).to_be_visible()  # slip 8: not a blank page
    for _ in range(50):
        if held:
            break
        page.wait_for_timeout(100)
    held[0].fulfill(status=500, body="no")
    expect(page.locator("[data-role=catalog-error]")).to_contain_text("templates could not be read")  # slip 9
    page.unroute("**/api/reports/catalog")
    page.locator("[data-role=catalog-error] button").click()
    expect(page.locator("[data-role=report-catalog]")).to_have_count(1)
    page.route("**/api/reports?page=*", lambda route: route.fulfill(status=500, body="no"))
    page.click("[data-tab=produced]")
    page.reload()
    expect(page.locator("[data-role=report-list-error]")).to_contain_text("could not be read")
    expect(page.locator("[data-role=empty-state]")).to_have_count(0)  # not "no reports"


def test_a_gone_file_is_said_in_the_list(context, live_app):
    [rid] = _made(live_app.ctx)
    from illumio_ops.store import reports as store
    with live_app.ctx.db() as conn:
        files = store.get(conn, rid).files
    html = next(f for f in files if f.endswith(".html"))
    (live_app.ctx.paths.reports_dir / str(rid) / html).unlink()
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/reports?tab=produced")
    row = page.locator(f"[data-report-id='{rid}']")
    expect(row.locator("[data-role=report-file-missing]")).to_contain_text("HTML")
    expect(row.locator("[data-role=report-open]")).to_have_count(0)
    page.goto(f"{live_app.url}/reports/view/{rid}/{html}")
    expect(page.locator("h1")).to_contain_text("not there")
    assert page.evaluate("getComputedStyle(document.querySelector('main')).borderRadius") == "8px"  # styled
    page.locator("a").click()
    page.wait_for_selector("[data-role=report-list]")
    assert f"id={rid}" in page.url


def test_produced_list_is_cards_on_a_phone(browser, live_app):
    _made(live_app.ctx)
    ctx = browser.new_context(locale="en-US", viewport={"width": 390, "height": 844})
    page = ctx.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/reports?tab=produced")
    row = page.locator("[data-role=report-list] tbody tr").first
    expect(row).to_be_visible()
    opener = row.locator("[data-role=report-open]")
    box = opener.bounding_box()
    assert box and box["x"] + box["width"] <= 390  # in sight, not past a sideways scroll
    assert row.locator("td[data-label]").count() >= 6
    ctx.close()
