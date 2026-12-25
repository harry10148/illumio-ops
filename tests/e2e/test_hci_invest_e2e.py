"""6.31.0 operation review, the investigation group: Investigate, a host's page, Detect, the VEN overview and Quarantine
in a browser. What is shown is what the conditions shown asked for; a failure is said, never drawn as nothing or as an
older answer; what a keyboard, a screen reader and a finger meet; a quarantine writes what was confirmed. A slow answer
is held with page.route and let go, never waited for with a fixed sleep."""
import json
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlencode

from playwright.sync_api import expect

from illumio_ops.domain.alerting import Confidence, Trigger
from illumio_ops.domain.filter import FlowCondition, PortProto
from illumio_ops.domain.segment import FlowSegment
from illumio_ops.domain.values import AlertRuleType, DataOrigin, SegmentView, Severity
from illumio_ops.store import alerts as store
from illumio_ops.store.flowdb import analysis, workloads
from illumio_ops.store.flowdb.db import db_time
from illumio_ops.store.flowdb.flows import upsert_flows
from tests.e2e.conftest import sign_in
from tests.e2e.test_lateral_e2e import W, _result, unfold
from tests.e2e.test_lateral_e2e import _seed as lateral_seed
from tests.e2e.test_quarantine_e2e import WL as Q_WL
from tests.e2e.test_quarantine_e2e import _setup as quarantine_setup
from tests.services.reports.test_findings import flow

DB = "/orgs/1/workloads/db"


class Held:
    """The answers to requests matching `pattern`, kept until let go (or answered with a failure); the ones after that
    go through."""

    def __init__(self, page, pattern, when=lambda request: True):
        self.page, self.pattern, self.when, self.routes, self.holding = page, pattern, when, [], True
        page.route(pattern, self._take)

    def _take(self, route):
        if self.holding and self.when(route.request):
            self.routes.append(route)
        else:
            route.continue_()

    def wait(self, n=1):
        for _ in range(200):
            if len(self.routes) >= n:
                return
            self.page.wait_for_timeout(25)
        raise AssertionError(f"no request held for {self.pattern}")

    def release(self):
        self.holding = False
        while self.routes:
            self.routes.pop(0).continue_()

    def fail(self, status=503):
        self.holding = False
        while self.routes:
            self.routes.pop(0).fulfill(status=status, content_type="application/json", body=json.dumps(
                {"ok": False, "data": None, "error": {"code": "pce_failed", "message_key": "err_network", "params": {},
                                                      "field": None}, "meta": {}}))


def _requests(page, path):
    seen = []
    page.on("request", lambda r: seen.append(r) if path in r.url else None)
    return seen


def _full(live_app):
    ctx = live_app.ctx
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["collection"].update(mode="full"))
    return ctx


def _flows(live_app, rows, hours_ago=2):
    ctx = _full(live_app)
    now = datetime.now(UTC)
    with ctx.flows().connect() as conn:
        upsert_flows(conn, rows, origin=DataOrigin.INGEST, now=now)
        conn.execute("UPDATE flows SET first_detected = ?, last_detected = ?",
                     (db_time(now - timedelta(hours=hours_ago + 1)), db_time(now - timedelta(hours=hours_ago))))
        conn.commit()


def _host_seed(live_app):
    """db, reached by adm and bak in the last hours, with VEN tampering events (the host page's own seed)."""
    from tests.e2e.test_hosts_e2e import _seed
    _seed(live_app)


def _alert(live_app, condition):
    ctx = live_app.ctx
    now = datetime.now(UTC)
    seg = FlowSegment(filter=condition.within(now - timedelta(days=1), now), view=SegmentView.DETAIL, limit=50)
    trigger = Trigger(rule_id="b" * 32, rule_type=AlertRuleType.LATERAL, subject_key="x", severity=Severity.HIGH,
                      first_seen=now, last_seen=now, late=False, message_key="alert_system_disk_low",
                      params={"free": "1", "warn": "2"}, facts={}, evidence=seg, confidence=Confidence())
    pce = ctx.settings.current().pce
    with ctx.db() as conn:
        return store.insert_alert(conn, pce_url=pce.url, org_id=pce.org_id, rule_name="Fan-out", pack_key=None,
                                  trigger=trigger, at=now, channels=[], hold=None)


def _open(context, live_app, path):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}{path}")
    return page


def _chips(page):
    return page.locator("[data-role=chips] li")


# ── Investigate ─────────────────────────────────────────────────────────────

def test_switching_from_event_details_to_flows_keeps_the_page(context, live_app):
    """B01: the event rows were drawn by the flow table while the flows were coming, and the page went blank."""
    _host_seed(live_app)
    page = _open(context, live_app, "/investigate")
    page.get_by_role("button", name="Events", exact=True).click()
    expect(page.locator("[data-role=wb-detail] tbody tr").first).to_be_visible()
    held = Held(page, "**/api/workbench/run")
    page.get_by_role("button", name="Traffic", exact=True).click()
    held.wait()
    expect(page.locator("[data-role=wb-stale]")).to_be_visible()  # the events, said to be the previous answer
    expect(page.locator("[data-role=wb-detail] thead")).to_contain_text("Event")
    held.release()
    expect(page.locator("[data-role=wb-stale]")).to_have_count(0)
    expect(page.locator("[data-role=wb-ranking]")).to_be_visible()  # the flows' own view, drawn by its own table
    expect(page.locator("[data-role=page-error]")).to_have_count(0)


def test_an_answer_is_drawn_with_its_own_conditions_and_a_failure_takes_it_away(context, live_app):
    """A40: the flows ranked under the bytes heading while the new answer came; a failure left them beside its error."""
    _flows(live_app, [flow(src="adm", dst="db"), flow(src="bak", dst="db")])
    page = _open(context, live_app, "/investigate")
    page.click("role=tab[name=/Ranking/]")
    expect(page.locator("[data-role=wb-ranking] tbody tr")).to_have_count(2)
    held = Held(page, "**/api/workbench/run")
    page.select_option("select[name=metric]", "bytes")
    held.wait()
    expect(page.locator("[data-role=wb-stale]")).to_be_visible()
    expect(page.locator("[data-role=wb-ranking] thead")).to_contain_text("Flows")  # the heading the numbers are of
    expect(page.locator("[data-role=wb-result]")).not_to_contain_text("report bytes")  # nor the bytes' caveat yet
    held.fail()
    expect(page.locator("[data-role=wb-result]")).to_have_count(0)
    expect(page.locator(".wb-main .form-error")).to_be_visible()
    page.click("[data-role=wb-retry]")  # slip 14: asked again from where it failed
    expect(page.locator("[data-role=wb-ranking] thead")).to_contain_text("Bytes")


def test_an_unreadable_alert_queries_nothing_else(context, live_app):
    """A39: a removed alert's link turned into a query of every flow of the last day, and the error went."""
    _full(live_app)
    page = context.new_page()
    sign_in(page, live_app.url)
    runs = _requests(page, "/api/workbench/run")
    page.goto(f"{live_app.url}/investigate?alert=987654")
    failed = page.locator("[data-role=wb-start-failed]")
    expect(failed).to_contain_text("#987654")
    page.wait_for_load_state("networkidle")
    assert runs == [] and "alert=987654" in page.url
    page.click("[data-role=wb-start-retry]")
    expect(failed).to_be_visible()
    page.click("[data-role=wb-start-fresh]")  # asked for, it is another query
    expect(page.locator("[data-role=wb-start-failed]")).to_have_count(0)
    expect(page.locator("[data-role=wb-result]")).to_be_visible()
    assert len(runs) == 1


def test_the_mode_already_shown_keeps_the_investigation_and_the_alert_takes_its_conditions_away(context, live_app):
    """B02: pressing the mode already shown reset everything; B03: removing the alert left its conditions in force."""
    _flows(live_app, [flow(src="adm", dst="db", port=3389), flow(src="bak", dst="web", port=443)])
    alert_id = _alert(live_app, FlowCondition(ports=(PortProto(port=3389, proto=6),)))
    page = _open(context, live_app, f"/investigate?alert={alert_id}")
    expect(page.locator("[data-chip=alert]")).to_have_count(1)
    expect(_chips(page)).to_have_count(2)  # the alert, and its port
    src = page.locator("[data-dim=src_host]")
    src.locator(".wb-dim-row", has_text="adm").click()  # a condition of this investigation's own
    expect(_chips(page)).to_have_count(3)
    page.get_by_role("button", name="Traffic", exact=True).click()
    expect(_chips(page)).to_have_count(3)
    expect(page.locator("[data-chip=alert]")).to_have_count(1)
    page.locator("[data-chip=alert] button").click()
    expect(_chips(page)).to_have_count(1)  # the alert's port went with it; the host picked here stays
    expect(page.locator("[data-chip^='src:h:']")).to_have_count(1)
    assert "alert=" not in page.url


def test_two_hosts_of_one_name_are_two_groups(context, live_app):
    """B04: rows of two hosts called the same were drawn as one host's, and the second host's link was gone."""
    a, b = flow(src="twin", dst="db", port=22), flow(src="twin2", dst="db", port=22)
    object.__setattr__(b, "src_hostname", "twin")
    _flows(live_app, [a, b])
    page = _open(context, live_app, "/investigate")
    page.click("role=tab[name=/Ranking/]")
    page.select_option("select[name=group_1]", "service")
    rows = page.locator("[data-role=wb-ranking] tbody tr")
    expect(rows).to_have_count(2)
    expect(rows.locator("td:first-child [data-role=host-link]")).to_have_count(2)


def test_an_address_changed_from_outside_is_read_again(context, live_app):
    """C18: Investigate in the menu while on it left the conditions shown under an address without them."""
    _flows(live_app, [flow(src="adm", dst="db"), flow(src="bak", dst="db")])
    page = _open(context, live_app, "/investigate")
    page.locator("[data-dim=src_host] .wb-dim-row", has_text="adm").click()
    expect(_chips(page)).to_have_count(1)
    page.click(".sidenav .nav-item[data-nav='/investigate']")
    expect(_chips(page)).to_have_count(0)
    expect(page).to_have_url(re.compile(r"q="))


def test_the_period_moves_by_keys_and_is_asked_once_chosen(context, live_app):
    """keys B6: each arrow key ran a query and the list was rebuilt on its first entry: the last 7 days could not be
    reached with the keyboard."""
    _flows(live_app, [flow(src="adm", dst="db")])
    page = _open(context, live_app, "/investigate")
    expect(page.locator("[data-role=wb-result]")).to_be_visible()
    page.wait_for_load_state("networkidle")
    runs = _requests(page, "/api/workbench/run")
    period = page.locator("select[name=period]")
    period.focus()
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    expect(period).to_have_value("720")
    page.keyboard.press("ArrowUp")
    expect(period).to_have_value("168")
    page.wait_for_timeout(300)
    assert runs == []
    page.keyboard.press("Enter")
    expect(page.locator("[data-role=wb-stale]")).to_have_count(0)
    page.wait_for_load_state("networkidle")
    assert len(runs) == 1
    sent = json.loads(runs[0].post_data)["request"]
    hours = (datetime.fromisoformat(sent["end"]) - datetime.fromisoformat(sent["start"])).total_seconds() / 3600
    assert round(hours) == 168
    expect(period).to_have_value("168")


def test_the_buttons_of_a_row_name_their_host_and_are_a_finger_apart(browser, live_app):
    """keys B10, phone B8: twenty "Host profile" and fourteen "Quarantine" read alike; at 28 px with no gap one was
    pressed for the other."""
    _host_seed(live_app)
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    try:
        page = ctx.new_page()
        sign_in(page, live_app.url)
        page.goto(f"{live_app.url}/investigate")
        item = page.locator("[data-dim=dst_host] .wb-dim-item", has_text="db")
        profile, isolate = item.locator("a.wb-dim-host"), item.locator("[data-role=wb-quarantine]")
        expect(profile).to_have_attribute("aria-label", "Host profile: db")
        expect(isolate).to_have_attribute("aria-label", "Quarantine: db")
        p, q = profile.bounding_box(), isolate.bounding_box()
        assert p["height"] >= 44 and q["height"] >= 44 and q["x"] - (p["x"] + p["width"]) >= 6
    finally:
        ctx.close()


def test_a_page_that_fails_to_draw_leaves_the_menu(context, live_app):
    """An error in one page's program took the whole console down to a blank page."""
    _flows(live_app, [flow(src="adm", dst="db")])
    page = context.new_page()
    sign_in(page, live_app.url)

    def broken(route):
        body = route.fetch().json()
        body["data"]["result"]["ranking"] = [{"keys": ["x"]}]  # a row without what the table needs
        route.fulfill(json=body)
    page.route("**/api/workbench/run", broken)
    page.goto(f"{live_app.url}/investigate")
    expect(page.locator("[data-role=page-error]")).to_be_visible()
    expect(page.locator("[data-role=page-error] button")).to_have_text("Reload this page")
    page.click(".sidenav .nav-item[data-nav='/fleet']")
    expect(page.locator("[data-role=fleet]")).to_be_visible()
    expect(page.locator("[data-role=page-error]")).to_have_count(0)


# ── a host's page ───────────────────────────────────────────────────────────

def test_the_host_alerts_unread_are_said_with_a_retry(context, live_app):
    """B07: a failed read of the host's alerts said Loading for ever."""
    _host_seed(live_app)
    page = context.new_page()
    sign_in(page, live_app.url)
    held = Held(page, re.compile(r"/api/alerts\?"), when=lambda r: "device=" in r.url)
    page.goto(f"{live_app.url}/hosts?key={DB}")
    held.wait()
    held.fail()
    box = page.locator("[data-role=host-alerts-error]")
    expect(box).to_contain_text("could not be read")
    box.locator("button").click()
    expect(page.locator("[data-role=host-alerts-none]")).to_be_visible()


def test_a_failed_event_query_goes_with_it_and_what_was_pulled_with_the_host(context, live_app):
    """B08: an earlier period's failure stayed beside the events of the next."""
    _host_seed(live_app)
    page = context.new_page()
    sign_in(page, live_app.url)
    held = Held(page, "**/api/workbench/run", when=lambda r: '"mode":"events"' in (r.post_data or "").replace(" ", ""))
    page.goto(f"{live_app.url}/hosts?key={DB}")
    held.wait()
    held.fail()
    events = page.locator("[data-section=events]")
    expect(events.locator(".form-error")).to_be_visible()
    page.select_option("[data-role=host-profile] select[name=period]", "168")
    expect(events.locator("tbody tr").first).to_be_visible()
    expect(events.locator(".form-error")).to_have_count(0)


def test_the_last_24_hours_end_when_the_next_host_is_opened(context, live_app):
    """B34: a host opened two hours later through a link read a period that ended when the first was opened."""
    _host_seed(live_app)
    page = context.new_page()
    page.clock.install()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/hosts?key={DB}")
    expect(page.locator("h1")).to_have_text("db")
    page.clock.fast_forward("02:00:00")
    asked = _requests(page, "/api/workbench/dimension")
    page.locator("[data-section=src_host] [data-role=host-link]", has_text="adm").first.click()
    expect(page.locator("h1")).to_have_text("adm")
    page.wait_for_load_state("networkidle")
    ends = [datetime.fromisoformat(json.loads(r.post_data)["request"]["end"]) for r in asked if "/adm" in r.post_data]
    browser_now = datetime.fromtimestamp(page.evaluate("Date.now()") / 1000, UTC)
    assert ends and all(abs((browser_now - e).total_seconds()) < 600 for e in ends)


def test_a_late_note_answer_does_not_bring_the_host_left_back(context, live_app):
    """A41: the answer to a tamper note for db, arriving after adm was opened, put db's page under adm's address."""
    _host_seed(live_app)
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/hosts?key={DB}")
    held = Held(page, "**/api/hosts/tamper-notes")
    form = page.locator("[data-role=tamper-note-form]")
    form.locator("input[name=reason]").fill("NetBird, known")
    form.locator("button[type=submit]").click()
    held.wait()
    page.locator("[data-section=src_host] [data-role=host-link]", has_text="adm").first.click()
    expect(page.locator("h1")).to_have_text("adm")
    held.release()
    page.wait_for_load_state("networkidle")
    expect(page.locator("h1")).to_have_text("adm")


def test_a_known_cause_is_added_once_and_a_command_copied_says_so(browser, live_app):
    _host_seed(live_app)
    ctx = browser.new_context(locale="en-US", viewport={"width": 1280, "height": 900}, permissions=["clipboard-read", "clipboard-write"])
    page = ctx.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/hosts?key={DB}")
    form = page.locator("[data-role=tamper-note-form]")
    form.locator("input[name=reason]").fill("NetBird, known")
    form.locator("button[type=submit]").dblclick()
    notes = page.locator("[data-role=tamper-notes] li")
    expect(notes).to_have_count(1)
    expect(form.locator("input[name=reason]")).to_have_value("")
    page.wait_for_load_state("networkidle")
    with live_app.ctx.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM tamper_annotations").fetchone()[0] == 1
    notes.locator("[data-role=tamper-remove]").click()
    assert page.evaluate("document.activeElement.dataset.role") == "confirm-no"
    notes.locator("[data-role=confirm-yes]").click()
    expect(notes).to_have_count(0)
    page.locator("[data-role=tamper-guidance]").evaluate("e => { e.closest('details').open = true; }")
    copy = page.locator("[data-role=tamper-copy]").first
    copy.click()
    expect(copy).to_have_text("Copied")
    assert page.evaluate("navigator.clipboard.readText()") == page.locator("[data-role=tamper-guidance] code").first.inner_text()
    ctx.close()


def test_the_usual_days_are_said_as_counted(context, live_app):
    """phone C1: seventeen days of rollups were said to be fewer than seven."""
    _host_seed(live_app)
    page = context.new_page()
    sign_in(page, live_app.url)

    def seventeen(route):
        body = route.fetch().json()
        body["data"]["usual"] = {"top_destinations": [], "top_processes": [], "top_accounts": [], "days_covered": 17}
        body["data"]["usual_state"] = "ok"
        route.fulfill(json=body)
    page.route(re.compile(r"/api/hosts/profile\?"), seventeen)
    page.goto(f"{live_app.url}/hosts?key={DB}")
    said = page.locator("[data-role=usual-days]")
    expect(said).to_contain_text("17 days")
    expect(said).not_to_contain_text("fewer than 7")


def test_arriving_at_a_section_names_the_host(context, live_app):
    """phone B4: a link from an alert landed on "Who connects to it" with the host's name nowhere in sight."""
    _host_seed(live_app)
    page = _open(context, live_app, f"/hosts?key={DB}#connections")
    named = page.locator("[data-role=arrived-host]")
    expect(named).to_have_text("Host: db")
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(200)
    box = named.bounding_box()
    assert 0 <= box["y"] < page.viewport_size["height"] / 2


# ── Quarantine ──────────────────────────────────────────────────────────────

def test_the_level_and_hosts_confirmed_are_the_ones_sent_and_said(context, live_app, fake_pce):
    """A42: the level could be changed while the write ran and the finished dialog showed that one; C26: the result was
    not said."""
    quarantine_setup(live_app, fake_pce)
    page = _open(context, live_app, f"/hosts?key={Q_WL}")
    page.locator("[data-role=q-open]").click()
    dialog = page.locator("[data-role=quarantine]")
    expect(dialog.locator("[data-role=q-policy]")).to_have_count(1)
    held = Held(page, "**/api/quarantine/apply")
    dialog.locator("[data-role=q-apply]").click()
    held.wait()
    expect(dialog.locator("select[name=level]")).to_be_disabled()
    sent = json.loads(held.routes[0].request.post_data)
    assert (sent["level"], sent["expect_keys"]) == ("Severe", [Q_WL])
    held.release()
    expect(dialog.locator("[data-role=q-outcome-summary]")).to_contain_text("Severe")
    expect(page.locator("[data-role=announcer]")).to_contain_text("Severe")


def _quarantined_page(context, live_app, fake_pce):
    from tests.e2e.test_quarantine_e2e import _quarantined
    _quarantined(live_app, fake_pce)
    page = _open(context, live_app, "/quarantine")
    expect(page.locator(f"[data-role=quarantined] tr[data-host='{Q_WL}']")).to_have_count(1)
    return page


def test_a_failed_release_stays_said_after_the_list_is_read_again(context, live_app, fake_pce):
    """A44: the list read after a failed release took the failure away; C24: the focus went with the row's button."""
    page = _quarantined_page(context, live_app, fake_pce)
    reads = _requests(page, "/api/quarantine/current")
    held = Held(page, "**/api/quarantine/remove")
    row = page.locator(f"[data-role=quarantined] tr[data-host='{Q_WL}']")
    expect(row.locator("[data-role=q-release]")).to_have_attribute("aria-label", re.compile("web-01"))
    row.locator("[data-role=q-release]").click()
    row.locator("[data-role=q-release-confirm]").click()
    held.wait()
    held.fail(409)
    expect(page.locator("[data-role=q-act-error]")).to_be_visible()
    page.wait_for_load_state("networkidle")
    assert reads  # the list was read again
    expect(page.locator("[data-role=q-act-error]")).to_be_visible()
    expect(page.locator("[data-role=q-act-error]")).to_be_focused()


def test_a_released_host_stays_out_of_the_list_after_a_reload(context, live_app, fake_pce):
    """A43: what the page held back it held for as long as it was open, and only then: a reload brought the released
    host back, and one quarantined again since never came back."""
    page = _quarantined_page(context, live_app, fake_pce)
    row = page.locator(f"[data-role=quarantined] tr[data-host='{Q_WL}']")
    row.locator("[data-role=q-release]").click()
    row.locator("[data-role=q-release-confirm]").click()
    expect(page.locator("[data-role=q-outcome]")).to_be_visible()
    expect(row).to_have_count(0)
    page.reload()
    expect(page.locator("[data-role=quarantined] tbody tr")).to_have_count(1)
    expect(page.locator(f"[data-role=quarantined] tr[data-host='{Q_WL}']")).to_have_count(0)
    expect(page.locator("[data-role=q-lag]")).to_be_visible()


# ── the VEN overview ────────────────────────────────────────────────────────

def _fleet(live_app, fake_pce):
    from tests.e2e.test_fleet_e2e import _setup
    _setup(live_app, fake_pce)


def test_the_filters_are_in_the_address_and_the_search_box_waits_its_turn(context, live_app, fake_pce):
    """C16: the filters were lost on a reload, a return and a shared link; keys B5: only this page took the focus."""
    _fleet(live_app, fake_pce)
    page = _open(context, live_app, "/fleet")
    rows = page.locator("[data-role=fleet-list] tbody tr")
    expect(rows).to_have_count(2)
    assert page.evaluate("document.activeElement.name") != "q"
    page.locator("select[name=env]").select_option("Prod")
    expect(rows).to_have_count(1)
    page.fill("[data-role=fleet-find] input[name=q]", "db")
    expect(page).to_have_url(re.compile(r"env=Prod.*|.*q=db.*env=Prod"))
    page.reload()
    expect(page.locator("select[name=env]")).to_have_value("Prod")
    expect(page.locator("[data-role=fleet-find] input[name=q]")).to_have_value("db")
    expect(rows).to_have_count(1)


def test_the_hosts_of_a_filter_changed_since_are_not_offered(context, live_app, fake_pce):
    """B11: the hosts of the previous filter could be chosen under the new one, and stayed when its answer failed."""
    _fleet(live_app, fake_pce)
    page = _open(context, live_app, "/fleet")
    expect(page.locator("[data-role=fleet-list] tbody tr")).to_have_count(2)
    held = Held(page, re.compile(r"/api/fleet/hosts\?"))
    page.locator("select[name=mode]").select_option("full")
    expect(page.locator("[data-role=fleet-updating]")).to_be_visible()
    expect(page.get_by_role("button", name="Choose the hosts shown")).to_be_disabled()
    held.wait()
    held.fail()
    expect(page.locator("[data-role=fleet-list-error]")).to_be_visible()
    expect(page.locator("[data-role=fleet-list] tbody tr [data-host]")).to_have_count(0)


def test_a_failed_lookup_of_an_unmanaged_address_is_said(context, live_app, fake_pce):
    """B12: the lookup for an address the inventory does not hold failed as "nothing found"."""
    _fleet(live_app, fake_pce)
    page = _open(context, live_app, "/fleet")
    page.route(re.compile(r"/api/hosts/search\?"), lambda route: route.fulfill(status=503, body="down"))
    page.fill("[data-role=fleet-find] input[name=q]", "203.0.113.7")
    expect(page.locator("[data-role=fleet-unmanaged-unread]")).to_be_visible()


def test_choosing_other_hosts_while_the_rate_runs_keeps_its_answer(context, live_app, fake_pce):
    """B13: the dialog was drawn anew for the new selection and the running action's answer was lost."""
    _fleet(live_app, fake_pce)
    page = _open(context, live_app, "/fleet")
    boxes = page.locator("[data-role=fleet-list] tbody tr input[type=checkbox]")
    boxes.first.check()
    page.click("[data-role=fleet-open-rate]")
    rate = page.locator("[data-role=fleet-rate]")
    held = Held(page, "**/api/fleet/traffic-rate/apply")
    rate.locator("[data-role=fleet-rate-apply]").click()
    held.wait()
    boxes.nth(1).check()
    held.release()
    expect(rate.locator("[data-role=fleet-rate-until]")).to_have_count(1)


def test_the_tallies_name_their_first_column(context, live_app, fake_pce):
    """keys C3: the modes table's first column, the one that says which mode, had no heading."""
    _fleet(live_app, fake_pce)
    page = _open(context, live_app, "/fleet")
    expect(page.locator("[data-role=fleet-modes] thead th").first).to_have_text("Enforcement mode")


# ── Detect ──────────────────────────────────────────────────────────────────

def test_a_link_to_an_asset_no_longer_computed_says_so_and_the_choice_is_in_the_address(context, live_app):
    """B14: the first asset was shown for one the link named and no longer there; choosing left the address naming it."""
    lateral_seed(live_app)
    page = _open(context, live_app, f"/detect?{urlencode({'asset': W + 'gone'})}")
    page.wait_for_selector("[data-section=status]")
    expect(page.locator("[data-role=asset-missing]")).to_be_visible()
    expect(page.locator("[data-role=asset]")).to_have_count(0)
    page.locator("select[name=asset]").select_option(W + "hr")
    expect(page.locator("[data-role=asset]")).to_have_attribute("data-asset", W + "hr")
    expect(page).to_have_url(re.compile("asset=" + re.escape(quote(W + "hr", safe=""))))
    page.reload()
    expect(page.locator("[data-role=asset]")).to_have_attribute("data-asset", W + "hr")


def _many_pivots(live_app, n):
    lateral_seed(live_app)
    ctx = live_app.ctx
    now = datetime.now(UTC)
    result = _result(now)
    names = [f"p{i:02d}" for i in range(n)]
    result["hosts"] = [{"key": W + h, "reach_now": 3, "reach_enforced": 1, "pivot_now": True, "pivot_enforced": False}
                       for h in names]
    from tests.e2e.test_lateral_e2e import _wl
    with ctx.flows().connect() as conn:
        workloads.replace_inventory(conn, [_wl(h) for h in names])
        analysis.write_result(conn, "exposure", params={}, result=result, at=now)
        conn.commit()


def test_no_more_pivots_are_picked_than_can_be_quarantined_at_once(context, live_app):
    """B16: 51 could be picked; the server then refused them all."""
    _many_pivots(live_app, 51)
    page = _open(context, live_app, "/detect")
    page.wait_for_selector("[data-section=status]")
    boxes = page.locator("[data-role=pivots] input[type=checkbox]")
    expect(boxes).to_have_count(51)
    for i in range(50):
        boxes.nth(i).check()
    expect(boxes.nth(50)).to_be_disabled()
    expect(page.locator("[data-role=pivots-max]")).to_contain_text("50")
    expect(page.locator("[data-role=pivots-quarantine]")).to_contain_text("50")


def test_a_pivot_gone_after_computing_again_leaves_the_selection(context, live_app):
    """B15: a host that was no pivot after computing again stayed in the count and in the quarantine."""
    _many_pivots(live_app, 3)
    page = context.new_page()
    sign_in(page, live_app.url)

    def pulled(route):
        body = route.fetch().json()
        body["data"]["state"] = "lightweight"  # what offers to compute here
        route.fulfill(json=body)
    page.route(re.compile(r"/api/lateral$"), pulled)

    def computed(route):
        body = page.evaluate("fetch('/api/lateral').then((r) => r.json())")
        body["data"]["exposure"]["hosts"] = [h for h in body["data"]["exposure"]["hosts"] if not h["key"].endswith("p02")]
        route.fulfill(json=body)
    page.route("**/api/lateral/compute", computed)
    page.goto(f"{live_app.url}/detect")
    page.wait_for_selector("[data-section=status]")
    boxes = page.locator("[data-role=pivots] input[type=checkbox]")
    for i in range(3):
        boxes.nth(i).check()
    expect(page.locator("[data-role=pivots-quarantine]")).to_contain_text("(3)")
    page.click("[data-role=lat-compute]")
    expect(boxes).to_have_count(2)
    expect(page.locator("[data-role=pivots-quarantine]")).to_contain_text("(2)")


def test_the_matrix_says_its_states_and_a_simulation_takes_the_focus(context, live_app):
    """C22: a matrix cell said its number, not its state; C23: the simulation opened above the button out of sight;
    keys B10: eleven "Simulate" read alike."""
    lateral_seed(live_app)
    page = _open(context, live_app, f"/detect?{urlencode({'asset': W + 'fin'})}")
    page.wait_for_selector("[data-section=status]")
    unfold(page)
    expect(page.locator("[data-role=matrix] td[data-state=allowed] .sr-only").first).to_contain_text("Allowed")
    cut = page.locator("[data-role=sim-cut]").first
    expect(cut).to_have_attribute("aria-label", re.compile("Simulate: .*h01.* → .*fin"))
    cut.click()
    expect(page.locator("[data-role=simulation] h2")).to_be_focused()
    page.locator("[data-role=simulation]").get_by_role("button", name=re.compile("Close")).click()
    expect(cut).to_be_focused()
    th = page.locator("[data-role=cross-env] thead th").last
    expect(th.locator(".sr-only")).to_have_count(1)



# ── the third walk (slip): while it is read, after it fails ─────────────────

def test_the_counts_say_loading_while_read_and_a_failed_read_can_be_asked_again(context, live_app, fake_pce):
    """slip 8 and 14: the five counts said "Not computed" while they were still being read; the failure had no way
    to ask again."""
    _fleet(live_app, fake_pce)
    page = context.new_page()
    sign_in(page, live_app.url)
    held = Held(page, "**/api/fleet/overview")
    page.goto(f"{live_app.url}/fleet")
    held.wait()
    kpis = page.locator(".kpi-strip, [data-role=kpi-strip]").first
    expect(kpis).to_contain_text("Loading")
    expect(kpis).not_to_contain_text("Not computed")
    held.fail()
    expect(kpis).to_contain_text("Not computed")
    page.click("[data-role=fleet-retry]")
    expect(page.locator("[data-role=fleet-error]")).to_have_count(0)
    expect(kpis).not_to_contain_text("Not computed")


def test_letters_still_being_composed_are_not_searched_for(context, live_app, fake_pce):
    """slip 18: the search ran on 「ㄇㄚ」 before a character was chosen and said no host matched."""
    _fleet(live_app, fake_pce)
    page = _open(context, live_app, "/fleet")
    expect(page.locator("[data-role=fleet-list] tbody tr")).to_have_count(2)
    asked = _requests(page, "/api/fleet/hosts?")
    page.focus("[data-role=fleet-find] input[name=q]")
    cdp = context.new_cdp_session(page)
    cdp.send("Input.imeSetComposition", {"text": "ㄇㄚ", "selectionStart": 2, "selectionEnd": 2})
    page.wait_for_timeout(800)  # past the 300 ms the box waits before it asks
    assert not [r for r in asked if "q=" in r.url and "q=&" not in r.url and not r.url.endswith("q=")], [r.url for r in asked]
    expect(page.locator("[data-role=fleet-list] tbody tr")).to_have_count(2)
    cdp.send("Input.insertText", {"text": "db"})  # the word the input method ends with
    expect(page.locator("[data-role=fleet-list] tbody tr")).to_have_count(1)


def test_two_addresses_of_a_host_are_two_lines(context, live_app, fake_pce):
    """slip 19: the two addresses of a cell were one line apart by two spaces, and a triple click copied both."""
    _fleet(live_app, fake_pce)
    page = context.new_page()
    sign_in(page, live_app.url)

    def two(route):
        body = route.fetch().json()
        body["data"]["hosts"][0]["addresses"] = ["10.1.2.3", "10.9.9.9"]
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    page.route(re.compile(r"/api/fleet/hosts(\?|$)"), two)
    page.goto(f"{live_app.url}/fleet")
    cell = page.locator("[data-role=host-addresses]").first
    expect(cell.locator("div")).to_have_count(2)
    expect(cell.locator("div").nth(1)).to_have_text("10.9.9.9")


def test_a_failed_detection_page_and_host_page_can_be_asked_again(context, live_app):
    """slip 14: a page whose read failed stayed failed after the connection came back, with no way but a reload."""
    _host_seed(live_app)
    page = context.new_page()
    sign_in(page, live_app.url)
    down = {"on": True}

    def maybe(route):
        if down["on"]:
            route.fulfill(status=503, body="down")
        else:
            route.continue_()
    page.route(re.compile(r"/api/lateral$"), maybe)
    page.route(re.compile(r"/api/hosts/profile\?"), maybe)
    page.goto(f"{live_app.url}/detect")
    retry = page.locator("[data-role=lat-retry]")
    expect(retry).to_be_visible()
    down["on"] = False
    retry.click()
    expect(retry).to_have_count(0)
    expect(page.locator("[data-role=lateral]")).to_be_visible()
    down["on"] = True
    page.goto(f"{live_app.url}/hosts?key={quote(DB)}")
    retry = page.locator("[data-role=host-unread] [data-role=host-retry]")
    expect(retry).to_be_visible()
    down["on"] = False
    retry.click()
    expect(page.locator("h1")).to_have_text("db")


def test_a_host_named_by_the_address_is_shown_by_its_name_after_a_reload(context, live_app):
    """slip 15: after a reload the chip read "Destination = workloads/…" instead of the host's name."""
    _host_seed(live_app)
    now = datetime.now(UTC).replace(microsecond=0)
    req = {"mode": "flows", "view": "detail", "condition": {"dst": {"hrefs": [DB]}},
           "start": (now - timedelta(days=1)).isoformat().replace("+00:00", "Z"), "end": now.isoformat().replace("+00:00", "Z")}
    page = _open(context, live_app, "/investigate?" + urlencode({"q": json.dumps(req)}))
    expect(_chips(page).first).to_contain_text("db")
    expect(_chips(page).first).not_to_contain_text("workloads/")


def test_each_request_names_the_tab_it_came_from(context, live_app):
    """A newer query of the same tab stops the pull of an older one: the server is told which tab asks."""
    _host_seed(live_app)
    page = context.new_page()
    sign_in(page, live_app.url)
    runs = _requests(page, "/api/workbench/run")
    page.goto(f"{live_app.url}/investigate")
    expect(page.locator("[data-role=wb-result]")).to_be_visible()
    tabs = {r.headers.get("x-illumio-ops-tab") for r in runs}
    assert len(tabs) == 1 and re.fullmatch(r"[0-9a-f]{24}", tabs.pop() or "")
    other = context.new_page()
    runs2 = _requests(other, "/api/workbench/run")
    other.goto(f"{live_app.url}/investigate")
    expect(other.locator("[data-role=wb-result]")).to_be_visible()
    assert {r.headers.get("x-illumio-ops-tab") for r in runs2} != {r.headers.get("x-illumio-ops-tab") for r in runs}
