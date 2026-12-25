"""6.31.0 interaction review, system settings, notification channels and SIEM: what a person confirms is what is done,
what is typed stays, what could not be read says so."""
from datetime import UTC, datetime

import pytest
from playwright.sync_api import expect

from tests.e2e.conftest import sign_in


def _page(context, live_app, path, ready):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(live_app.url + path)
    page.wait_for_selector(ready)
    return page


def _wait(page, js, timeout=5000):
    """page.wait_for_function is refused by the page's CSP: poll with evaluate."""
    for _ in range(timeout // 50):
        if page.evaluate(js):
            return
        page.wait_for_timeout(50)
    raise AssertionError(f"never true: {js}")


def _pce(ctx, url, org="1"):
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["pce"].update(
        url=url, org_id=org, api_key="api_1", api_secret="s", deployment_type="on_prem"))


def _bound(ctx, url, org="1"):
    from illumio_ops.store.flowdb import binding
    with ctx.flows().connect() as conn:
        binding.bind(conn, url, org, datetime.now(UTC))
        conn.commit()
    with ctx.flows().connect() as conn:
        return binding.current(conn)


def _still_bound(ctx):
    from illumio_ops.store.flowdb import binding
    with ctx.flows().connect() as conn:
        return binding.current(conn) is not None


# ── PCE connection (A01, A02, A53) ───────────────────────────────────────────

BASE = "https://pce.example.com:8443"


def test_another_org_is_asked_about_before_the_data_is_cleared(context, live_app):
    ctx = live_app.ctx
    _pce(ctx, BASE)
    _bound(ctx, BASE)
    page = _page(context, live_app, "/system/pce", "input[name=org_id]")
    page.fill("input[name=org_id]", "2")
    assert page.locator("[data-role=pce-org-changed]").is_visible()
    page.click("form.card button[type=submit]")
    ask = page.locator("[data-role=pce-org-choice]")
    ask.wait_for()
    assert "2" in ask.inner_text() and BASE in ask.inner_text()
    assert ctx.settings.current().pce.org_id == "1" and _still_bound(ctx)  # nothing done before it is answered
    ask.locator("[data-role=pce-org-clear]").click()
    page.wait_for_selector("form.card .form-ok")
    assert ctx.settings.current().pce.org_id == "2" and not _still_bound(ctx)


def test_the_address_answered_for_is_the_address_saved(context, live_app):
    """A02: the question named B, the address was changed to C before the answer, and C was cleared for."""
    ctx = live_app.ctx
    _pce(ctx, BASE)
    _bound(ctx, BASE)
    page = _page(context, live_app, "/system/pce", "input[name=url]")
    page.fill("input[name=url]", "https://b.example.com:8443")
    page.fill("input[name=api_key]", "k2")
    page.fill("input[name=api_secret]", "s2")
    page.click("form.card button[type=submit]")
    page.wait_for_selector("[data-role=pce-data-choice]")
    page.fill("input[name=url]", "https://c.example.com:8443")
    # the question about B is gone with B; saving C asks about C
    assert page.locator("[data-role=pce-data-choice]").count() == 0
    page.click("form.card button[type=submit]")
    ask = page.locator("[data-role=pce-data-choice]")
    ask.wait_for()
    assert "c.example.com" in ask.inner_text() and "b.example.com" not in ask.inner_text()
    assert ctx.settings.current().pce.url == BASE and _still_bound(ctx)


def test_mine_over_theirs_can_still_be_asked_what_becomes_of_the_data(context, live_app):
    """Two questions in a row: keeping mine is answered, and then the server's own could not be."""
    ctx = live_app.ctx
    _pce(ctx, BASE)
    _bound(ctx, BASE)
    page = _page(context, live_app, "/system/pce", "input[name=url]")
    page.fill("input[name=url]", "https://b.example.com:8443")
    page.fill("input[name=api_key]", "k2")
    page.fill("input[name=api_secret]", "s2")
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["pce"].update(url="https://d.example.com:8443"))
    page.click("form.card button[type=submit]")
    page.click("[data-role=pce-data-choice] .btn-danger")
    page.wait_for_selector("[data-role=conflict]")  # another address was saved meanwhile
    page.click("[data-role=conflict-mine]")
    page.wait_for_selector("[data-role=pce-data-choice]")
    assert page.locator("[data-role=conflict]").count() == 0
    page.click("[data-role=pce-data-choice] .btn-danger")
    page.wait_for_selector("form.card .form-ok")
    assert ctx.settings.current().pce.url == "https://b.example.com:8443" and not _still_bound(ctx)


def test_a_stale_answer_is_asked_again_by_the_server(context, live_app):
    """The page held the question while somebody else's typing changed what is sent: the server asks again."""
    ctx = live_app.ctx
    _pce(ctx, BASE)
    _bound(ctx, BASE)
    page = _page(context, live_app, "/system/pce", "input[name=url]")
    page.fill("input[name=url]", "https://b.example.com:8443")
    page.fill("input[name=api_key]", "k2")
    page.fill("input[name=api_secret]", "s2")
    page.click("form.card button[type=submit]")
    page.wait_for_selector("[data-role=pce-data-choice]")

    def change_url(route):
        body = route.request.post_data_json
        body["url"] = "https://c.example.com:8443"
        route.continue_(post_data=__import__("json").dumps(body))
    page.route("**/api/system/pce", lambda r: change_url(r) if r.request.method == "PUT" else r.continue_())
    page.click("[data-role=pce-data-choice] .btn-danger")
    page.wait_for_selector("[data-role=pce-data-choice] >> text=c.example.com")
    assert ctx.settings.current().pce.url == BASE and _still_bound(ctx)


def test_a_check_of_the_pce_before_is_not_shown_under_another(context, live_app, fake_pce):
    from tests.e2e.test_system_pce_e2e import _fill_connection
    ctx = live_app.ctx
    page = _page(context, live_app, "/system/pce", "input[name=url]")
    _fill_connection(page, fake_pce.url)
    page.click("form.card button[type=submit]")
    page.wait_for_selector("form.card .form-ok")
    page.click("text=Test connection")
    page.wait_for_selector(".probe-row")
    page.fill("input[name=url]", "https://other.example.com:8443")
    page.fill("input[name=api_key]", "k2")
    page.fill("input[name=api_secret]", "s2")
    page.click("form.card button[type=submit]")
    page.wait_for_selector("form.card .form-ok")
    _wait(page, "document.querySelectorAll('.probe-row').length === 0")
    assert ctx.settings.current().pce.url == "https://other.example.com:8443"
    assert "Not checked yet" in page.inner_text("[data-role=pce-probe]")


def test_a_last_check_that_cannot_be_read_says_so(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.route("**/api/system/pce/latest", lambda r: r.fulfill(status=500, content_type="application/json",
               body='{"ok": false, "data": null, "error": {"code": "internal_error", "message_key": "err_internal_error", "params": {"ref": "x"}, "field": null}}'))
    page.goto(live_app.url + "/system/pce")
    page.wait_for_selector("[data-role=probe-unread]")
    assert "Not checked yet" not in page.inner_text("[data-role=pce-probe]")
    page.unroute("**/api/system/pce/latest")
    page.click("[data-role=probe-unread] button")
    _wait(page, "!document.querySelector('[data-role=probe-unread]')")


# ── Data collection (A07, A08, A09, A47, A51, B26, C01) ─────────────────────

def _collection(context, live_app):
    return _page(context, live_app, "/system/collection", "[data-role=collection-settings]")


def test_clean_up_waits_for_the_days_shown_to_be_saved(context, live_app):
    page = _collection(context, live_app)
    button = page.locator("[data-role=collection-maintenance] button.btn-quiet")
    expect(button).to_be_enabled()
    page.fill("input[name=flow_days]", "90")
    expect(button).to_be_disabled()
    assert page.locator("[data-role=retention-unsaved]").is_visible()
    page.click("[data-role=collection-settings] button[type=submit]")
    page.wait_for_selector("[data-role=collection-settings] .form-ok")
    expect(button).to_be_enabled()
    button.click()
    page.wait_for_selector("[data-role=collection-maintenance] .form-ok")


def test_a_mode_switch_and_back_keeps_the_days_set(context, live_app):
    ctx = live_app.ctx
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["collection"]["retention"].update(flow_days=180, rollup_days=180))
    page = _collection(context, live_app)
    page.select_option("select[name=mode]", "alert")
    assert page.input_value("input[name=flow_days]") == "8"
    note = page.locator("[data-role=mode-changed-retention]")
    assert "180" in note.inner_text() and "8" in note.inner_text()
    page.select_option("select[name=mode]", "full")
    assert page.input_value("input[name=flow_days]") == "180" and page.input_value("input[name=rollup_days]") == "180"
    assert page.locator("[data-role=unsaved-bar]").count() == 0  # back as it was saved


def test_an_empty_number_is_not_saved_as_zero(context, live_app):
    ctx = live_app.ctx
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["collection"]["archive"].update(retention_days=400))
    page = _collection(context, live_app)
    page.fill("input[name=archive_days]", "")  # 0 is "keep archive files forever"
    page.click("[data-role=collection-settings] button[type=submit]")
    page.wait_for_timeout(300)
    assert page.locator("[data-role=collection-settings] .form-ok").count() == 0
    assert live_app.ctx.settings.current().collection.archive.retention_days == 400
    page.fill("input[name=archive_days]", "１２０")  # full-width digits are digits
    page.click("[data-role=collection-settings] button[type=submit]")
    page.wait_for_selector("[data-role=collection-settings] .form-ok")
    assert live_app.ctx.settings.current().collection.archive.retention_days == 120


def test_clearing_names_the_pce_and_refuses_another(context, live_app):
    ctx = live_app.ctx
    _pce(ctx, BASE)
    page = _collection(context, live_app)
    assert BASE in page.inner_text("[data-role=collection-clear-pce]")
    _pce(ctx, "https://other.example.com:8443")  # another administrator switched the PCE meanwhile
    page.fill("input[name=clear_confirm]", "CLEAR")
    page.click("[data-role=collection-clear] button[type=submit]")
    page.wait_for_selector("[data-role=collection-clear] .form-error")
    assert page.locator("[data-role=collection-clear] .form-ok").count() == 0


def test_backfill_says_the_times_it_reads_in_the_display_zone(context, live_app, monkeypatch):
    from illumio_ops.services.collect import backfill
    monkeypatch.setattr(backfill, "run_backfill", lambda *a, **k: None)
    ctx = live_app.ctx
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["display"].update(timezone="Asia/Taipei"))
    page = _collection(context, live_app)
    assert "Asia/Taipei" in page.inner_text("[data-role=backfill]")
    page.click("[data-role=backfill] button[type=submit]")  # today in Taipei, as it is filled in
    note = page.locator("[data-role=backfill] .form-ok")
    note.wait_for()
    assert "00:00" in note.inner_text()


def test_a_status_that_cannot_be_read_says_so_and_since_when(context, live_app):
    page = context.new_page()
    page.clock.install()
    sign_in(page, live_app.url)
    page.goto(live_app.url + "/system/collection")
    page.wait_for_selector("[data-role=collection-status]")
    page.route("**/api/system/collection/status", lambda r: r.abort())
    page.clock.fast_forward(31_000)  # the next poll
    page.wait_for_selector("[data-role=collection-status-unread]")
    assert "read at" in page.inner_text("[data-role=collection-status-unread]")
    assert page.locator("[data-role=collection-status]").is_visible()  # what was read before, said to be of then
    page.unroute("**/api/system/collection/status")
    page.click("[data-role=collection-status-unread] button")
    _wait(page, "!document.querySelector('[data-role=collection-status-unread]')")


def test_settings_that_cannot_be_read_say_so_with_a_way_to_try_again(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.route("**/api/system/collection", lambda r: r.abort() if r.request.method == "GET" else r.continue_())
    page.goto(live_app.url + "/system/collection")
    page.wait_for_selector("[data-role=collection-settings-unread]")
    page.unroute("**/api/system/collection")
    page.click("[data-role=collection-settings-unread] button")
    page.wait_for_selector("[data-role=collection-settings]")


# ── SIEM DLQ (A05, A06, A56, C07, C17) ───────────────────────────────────────

DEST = "b" * 32


def _dlq(ctx, errors):
    from illumio_ops.store import siem as store
    now = datetime.now(UTC)
    with ctx.db() as conn:
        for i, error in enumerate(errors):
            store.quarantine(conn, destination_id=DEST, source="audit", record_id=i, external_id=f"audit:{i}",
                             event_time=now, payload=f"line {i}", sent_as="[]", error=error, attempts=1, at=now)


def _dlq_left(ctx):
    from illumio_ops.store import siem as store
    with ctx.db() as conn:
        return store.dlq_count(conn, None)


ROWS = "[data-role=dlq-rows] tbody tr"


def test_a_purge_all_question_goes_with_the_filter_it_was_asked_under(context, live_app):
    ctx = live_app.ctx
    _dlq(ctx, ["refused: 400", "format: x", "format: y"])
    page = _page(context, live_app, "/siem/dlq", ROWS)
    page.fill("input[name=dlq_error]", "refused")
    expect(page.locator(ROWS)).to_have_count(1)
    assert "error=refused" in page.url  # in the address: a reload, Back or a link keep it
    page.click("[data-role=dlq-purge-all]")
    ask = page.locator("[data-role=dlq-confirm]")
    assert "1" in ask.inner_text() and "refused" in ask.inner_text()
    page.fill("input[name=dlq_error]", "")
    expect(ask).to_have_count(0)  # the question about one line is not left standing over three
    page.fill("input[name=dlq_error]", "refused")
    expect(page.locator(ROWS)).to_have_count(1)
    page.click("[data-role=dlq-purge-all]")
    page.click("[data-role=dlq-confirm] [data-role=confirm-yes]")
    expect(page.locator("[data-role=dlq-done]")).to_contain_text("Purged 1.")
    assert _dlq_left(ctx) == 2
    page.reload()
    page.wait_for_selector("[data-role=dlq-empty]")
    assert page.input_value("input[name=dlq_error]") == "refused"


def test_a_count_that_changed_before_the_answer_is_refused(context, live_app):
    ctx = live_app.ctx
    _dlq(ctx, ["e", "e"])
    page = _page(context, live_app, "/siem/dlq", ROWS)
    page.click("[data-role=dlq-purge-all]")
    _dlq(ctx, ["e"])  # another line arrives while the question is open
    page.click("[data-role=dlq-confirm] [data-role=confirm-yes]")
    page.wait_for_selector("[data-role=dlq-error]")
    assert "2" in page.inner_text("[data-role=dlq-error]") and "3" in page.inner_text("[data-role=dlq-error]")
    assert _dlq_left(ctx) == 3


def test_a_selection_is_of_the_page_it_was_made_on(context, live_app):
    ctx = live_app.ctx
    _dlq(ctx, ["e"] * 55)
    page = _page(context, live_app, "/siem/dlq", ROWS)
    page.check("[data-role=dlq-rows] thead input[type=checkbox]")
    expect(page.locator("[data-role=dlq-purge]")).to_contain_text("50")
    page.click("[data-role=dlq-pager] button >> nth=1")
    expect(page.locator(ROWS)).to_have_count(5)
    assert "page=2" in page.url
    assert not page.is_checked("[data-role=dlq-rows] thead input[type=checkbox]")
    expect(page.locator("[data-role=dlq-purge]")).to_be_disabled()


def test_purging_the_last_page_goes_back_to_the_one_before(context, live_app):
    ctx = live_app.ctx
    _dlq(ctx, ["e"] * 51)
    page = _page(context, live_app, "/siem/dlq?page=2", ROWS)
    expect(page.locator(ROWS)).to_have_count(1)
    page.check("[data-role=dlq-rows] thead input[type=checkbox]")
    page.click("[data-role=dlq-purge]")
    page.click("[data-role=dlq-confirm] [data-role=confirm-yes]")
    expect(page.locator(ROWS)).to_have_count(50)
    assert page.locator("[data-role=dlq-pager]").is_visible() and "page=1" in page.url
    _wait(page, "document.activeElement && document.activeElement.dataset.role === 'dlq-done'")


def test_a_late_answer_to_an_earlier_search_is_not_shown(context, live_app):
    ctx = live_app.ctx
    _dlq(ctx, ["alpha", "beta", "beta"])
    page = _page(context, live_app, "/siem/dlq", ROWS)
    held = []
    page.route("**/api/siem/dlq?*", lambda r: held.append(r) if "error=alpha" in r.request.url else r.continue_())
    page.fill("input[name=dlq_error]", "alpha")
    while not held:
        page.wait_for_timeout(20)
    page.fill("input[name=dlq_error]", "beta")
    expect(page.locator(ROWS)).to_have_count(2)
    held[0].continue_()
    page.wait_for_timeout(300)
    expect(page.locator(ROWS)).to_have_count(2)
    assert "alpha" not in page.inner_text("[data-role=dlq-rows]")


# ── Rule Hit Count (A17, B28) ───────────────────────────────────────────────

def test_rule_hit_count_does_only_the_steps_confirmed(context, live_app, fake_pce):
    from tests.e2e.test_rhc_e2e import ORG, _configure, _open
    _configure(live_app, fake_pce)
    fake_pce.set(f"{ORG}/report_templates/rule_hit_count_report", 200, {"enabled": False})
    fake_pce.set(f"{ORG}/sec_policy/active/firewall_settings", 200, {"rule_hit_count_enabled_scopes": [[]]})
    fake_pce.set(f"{ORG}/sec_policy/draft/firewall_settings", 200, {"rule_hit_count_enabled_scopes": [[]]})
    fake_pce.set(f"{ORG}/sec_policy", 201, {})
    page = context.new_page()
    _open(page, live_app)
    page.click("text=Turn on Rule Hit Count")
    assert page.locator("[data-role=rhc-confirm] li").count() == 1  # the template only: the VENs' half is on
    # somebody turns the VENs' half off before the answer
    fake_pce.set(f"{ORG}/sec_policy/active/firewall_settings", 200, {"rule_hit_count_enabled_scopes": []})
    page.click("[data-role=rhc-confirm] .btn-primary")
    page.wait_for_selector("[data-role=rhc-error]")
    assert "other steps" in page.inner_text("[data-role=rhc-error]")
    assert f"{ORG}/sec_policy" not in fake_pce.calls
    page.click("[data-role=rhc] button:has-text('Check again')")
    _wait(page, "!document.querySelector('[data-role=rhc-error]')")  # the enable's outcome is not this check's


# ── Notification channels (A25, A38, B27, C14, C15, keys B1, slip 2, 19) ────

CHANNELS = "/alert-rules?tab=channels"


def _channels(context, live_app):
    page = _page(context, live_app, CHANNELS, "[data-role=channels]")
    page.locator("[data-channel=smtp] summary").first.click()
    return page


def test_the_smtp_port_keeps_what_is_typed_and_says_what_is_wrong_at_the_field(context, live_app):
    page = _channels(context, live_app)
    port = page.locator("input[name=smtp_port]")
    port.fill("")
    assert port.input_value() == ""
    port.fill("abc")
    assert port.input_value() == "abc"  # not NaN
    page.click("[data-role=channels] button[type=submit]")
    _wait(page, "document.activeElement && document.activeElement.name === 'smtp_port'")  # the browser stops at the box
    port.fill("２５")
    page.fill("input[name=smtp_host]", "mail.example.com")
    page.click("[data-role=channels] button[type=submit]")
    page.wait_for_selector("[data-role=channels] .form-ok")
    assert live_app.ctx.settings.current().alerts.channels.smtp.port == 25


def test_recipients_with_full_width_separators_are_several(context, live_app):
    page = _channels(context, live_app)
    page.fill("textarea[name=smtp_recipients]", "a@example.com；b@example.com，c@example.com")
    assert "3" in page.inner_text("label:has(textarea[name=smtp_recipients]) .hint")
    page.click("[data-role=channels] button[type=submit]")
    page.wait_for_selector("[data-role=channels] .form-ok")
    assert live_app.ctx.settings.current().alerts.channels.smtp.recipients == ("a@example.com", "b@example.com", "c@example.com")


def test_one_test_at_a_time_and_its_answer_goes_with_the_values_it_tested(context, live_app):
    page = _channels(context, live_app)
    page.fill("input[name=smtp_host]", "mail.example.com")
    sent, held = [], []

    def hold(route):
        sent.append(route.request.url)
        held.append(route)
    page.route("**/api/system/channels/test*", hold)
    page.click("[data-channel=smtp] button:has-text('Send a test')")
    while not held:
        page.wait_for_timeout(20)
    page.locator("[data-role=test-all]").evaluate("b => b.click()")  # pressed meanwhile: not a second message
    page.wait_for_timeout(200)
    assert len(sent) == 1
    held[0].fulfill(status=200, content_type="application/json", body='{"ok": true, "data": {"ok": true, "error": null}, "error": null}')
    result = page.locator("[data-channel=smtp] [data-role=test-result]")
    result.wait_for()
    page.fill("input[name=smtp_host]", "other.example.com")
    expect(result).to_have_count(0)  # "sent" no longer speaks for these values
    page.fill("input[name=smtp_host]", "mail.example.com")
    expect(result).to_have_count(1)


def test_only_the_latest_action_says_how_it_went(context, live_app):
    page = _channels(context, live_app)
    page.route("**/api/system/channels/test", lambda r: r.fulfill(status=200, content_type="application/json",
               body='{"ok": true, "data": {"ok": false, "error": "refused"}, "error": null}'))
    page.click("[data-channel=smtp] button:has-text('Send a test')")
    page.wait_for_selector("[data-channel=smtp] [data-role=test-result]")
    page.click("[data-role=channels] button[type=submit]")
    page.wait_for_selector("[data-role=channels] .form-ok")
    assert page.locator("[data-role=test-result]").count() == 0
    page.click("[data-channel=smtp] button:has-text('Send a test')")
    page.wait_for_selector("[data-channel=smtp] [data-role=test-result]")
    assert page.locator("[data-role=channels] > .form-ok").count() == 0


def test_another_channel_saved_elsewhere_is_no_conflict(context, live_app):
    page = _channels(context, live_app)
    page.fill("input[name=smtp_host]", "mail.example.com")
    ctx = live_app.ctx
    ctx.settings.update(ctx.settings.current().revision,
                        lambda d: d["alerts"]["channels"]["webhook"].update(url="https://hooks.example.com/x"))
    page.click("[data-role=channels] button[type=submit]")
    page.wait_for_selector("[data-role=channels] .form-ok")
    ch = ctx.settings.current().alerts.channels
    assert ch.smtp.host == "mail.example.com" and ch.webhook.url == "https://hooks.example.com/x"
    assert page.locator("[data-role=conflict]").count() == 0
    _wait(page, "document.activeElement && document.activeElement.type === 'submit'")  # the focus stays on the save


# ── SIEM (A20, A21, B28, C14, keys B1, slip 5, 6) ─────────────────────────────

def _siem_dest(id_, name, **more):
    return {"id": id_, "name": name, "enabled": True, "transport": "udp", "format": "json", "host": "127.0.0.1",
            "port": 5514, "framing": "lf", "verify_tls": True, "hec_token": "", "batch_size": 100, "max_retries": 10,
            "sources": ["audit"], "new_connection_decisions": [], "new_connection_internal_only": True, "mask_pii": False, **more}


def _siem(context, live_app, *dests):
    ctx = live_app.ctx
    if dests:
        ctx.settings.update(ctx.settings.current().revision, lambda d: d["siem"].update(destinations=list(dests)))
    return _page(context, live_app, "/siem", "[data-role=siem-settings]")


SAVED = "[data-role=siem-settings] p.form-ok"


def test_not_removing_a_destination_goes_back_to_the_button_that_asked(context, live_app):
    page = _siem(context, live_app, _siem_dest(DEST, "graylog"), _siem_dest("f" * 32, "splunk"))
    remove = page.locator("[data-name=splunk] [data-role=siem-remove]")
    remove.click()
    page.keyboard.press("Escape")  # the question stood in the button's place: it is another button now
    expect(remove).to_be_focused()


def test_the_siem_port_keeps_what_is_typed(context, live_app):
    page = _siem(context, live_app, _siem_dest(DEST, "graylog"))
    port = page.locator("[data-name=graylog] input[name=siem_port]")
    port.fill("")
    assert port.input_value() == ""  # not 0 or NaN
    port.fill("５５１４")
    port.fill("6514")
    page.click("[data-role=siem-settings] button[type=submit]")
    page.wait_for_selector(SAVED)
    assert live_app.ctx.settings.current().siem.destinations[0].port == 6514


def test_save_anyway_is_for_the_destinations_it_named(context, live_app):
    other = "c" * 32
    page = _siem(context, live_app, _siem_dest(DEST, "first", transport="tls", port=6514),
                 _siem_dest(other, "second", transport="tls", port=6514))
    first = page.locator("[data-name=first]")
    first.locator("input[name=siem_verify_tls]").uncheck()
    page.click("[data-role=siem-settings] button[type=submit]")
    page.wait_for_selector("[data-role=siem-save-anyway]")
    page.locator("[data-name=second] input[name=siem_verify_tls]").uncheck()  # changed after the question
    expect(page.locator("[data-role=siem-save-anyway]")).to_have_count(0)
    page.click("[data-role=siem-settings] button[type=submit]")
    page.wait_for_selector("[data-role=siem-save-anyway]")
    assert "second" in page.inner_text("[data-role=siem-settings] .form-error")
    sent = []
    page.on("request", lambda r: sent.append(r.post_data_json) if "/api/siem/settings" in r.url and r.method == "PUT" else None)
    page.click("[data-role=siem-save-anyway]")
    page.wait_for_selector(SAVED)
    assert sorted(sent[-1]["confirmed_unverified"]) == sorted([DEST, other])
    assert [d.verify_tls for d in live_app.ctx.settings.current().siem.destinations] == [False, False]


def test_removing_a_destination_says_what_its_dlq_holds(context, live_app):
    _dlq(live_app.ctx, ["refused", "refused"])
    page = _siem(context, live_app, _siem_dest(DEST, "graylog"))
    page.wait_for_selector("[data-role=siem-status]")
    page.click("[data-name=graylog] [data-role=siem-remove]")
    confirm = page.locator("[data-role=siem-remove-confirm]")
    expect(confirm).to_contain_text("2 lines")
    confirm.locator("[data-role=confirm-yes]").click()
    expect(page.locator("[data-name=graylog]")).to_have_count(0)
    page.click("[data-role=siem-settings] button[type=submit]")
    page.wait_for_selector("[data-role=siem-remove-anyway]")  # the server asks too: someone else may have added lines
    assert live_app.ctx.settings.current().siem.destinations != ()
    page.click("[data-role=siem-remove-anyway]")
    page.wait_for_selector(SAVED)
    assert live_app.ctx.settings.current().siem.destinations == ()
    assert _dlq_left(live_app.ctx) == 2  # kept, for the DLQ page


def test_a_siem_test_answer_goes_with_the_values_it_tested(context, live_app):
    page = _siem(context, live_app, _siem_dest(DEST, "graylog"))
    card = page.locator("[data-name=graylog]")
    page.route("**/api/siem/test", lambda r: r.fulfill(status=200, content_type="application/json",
               body='{"ok": true, "data": {"ok": true, "error": null}, "error": null}'))
    card.locator("[data-role=siem-test]").click()
    result = card.locator("[data-role=siem-test-result]")
    result.wait_for()
    card.locator("input[name=siem_host]").fill("10.0.0.9")
    expect(result).to_have_count(0)


def test_channels_and_siem_saved_in_two_tabs_do_not_refuse_each_other(context, live_app):
    siem = _siem(context, live_app, _siem_dest(DEST, "graylog"))
    channels = context.new_page()  # the same sign-in, another tab
    channels.goto(f"{live_app.url}{CHANNELS}")
    channels.wait_for_selector("[data-role=channels]")
    channels.locator("[data-channel=smtp] summary").first.click()
    siem.bring_to_front()
    siem.fill("[data-name=graylog] input[name=siem_host]", "10.0.0.9")
    channels.bring_to_front()
    channels.fill("input[name=smtp_host]", "mail.example.com")
    channels.click("[data-role=channels] button[type=submit]")
    channels.wait_for_selector("[data-role=channels] .form-ok")
    siem.bring_to_front()
    siem.click("[data-role=siem-settings] button[type=submit]")
    siem.wait_for_selector(SAVED)
    assert siem.locator("[data-role=conflict], [data-role=siem-settings] .form-error").count() == 0
    cur = live_app.ctx.settings.current()
    assert cur.siem.destinations[0].host == "10.0.0.9" and cur.alerts.channels.smtp.host == "mail.example.com"
    channels.bring_to_front()
    channels.fill("input[name=smtp_host]", "mail2.example.com")  # and back again, from the first tab
    channels.click("[data-role=channels] button[type=submit]")
    channels.wait_for_selector("[data-role=channels] .form-ok")
    assert live_app.ctx.settings.current().alerts.channels.smtp.host == "mail2.example.com"


def test_a_siem_status_that_cannot_be_read_says_so(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    failing = {"on": True}
    page.route("**/api/siem/status", lambda r: r.fulfill(status=500, body="") if failing["on"] else r.continue_())
    page.goto(f"{live_app.url}/siem")
    page.wait_for_selector("[data-role=siem-status-unread]")
    failing["on"] = False
    page.click("[data-role=siem-status-unread] button")
    expect(page.locator("[data-role=siem-status-unread]")).to_have_count(0)


# ── Jobs (B32, phone: scrollable-region-focusable) ────────────────────────────

def test_jobs_read_again_by_themselves_and_say_when(context, live_app):
    page = context.new_page()
    page.clock.install()
    sign_in(page, live_app.url)
    reads = []
    page.on("request", lambda r: reads.append(r.url) if "/api/system/jobs" in r.url else None)
    page.goto(f"{live_app.url}/system/jobs")
    page.wait_for_selector("[data-role=jobs-read-at]")
    first = len(reads)
    page.clock.fast_forward(31_000)
    for _ in range(100):
        if len(reads) > first:
            break
        page.wait_for_timeout(50)
    assert len(reads) > first
    page.route("**/api/system/jobs*", lambda r: r.fulfill(status=500, body=""))
    page.clock.fast_forward(31_000)
    page.wait_for_selector("[data-role=jobs-unread]")
    assert page.locator("tr[data-job]").count() > 0  # what was read before stays, said to be from then
    page.unroute("**/api/system/jobs*")
    page.click("[data-role=jobs-unread] button")
    page.wait_for_selector("[data-role=jobs-read-at]")


def test_jobs_at_phone_width_need_no_sideways_scroll(context, live_app):
    page = _page(context, live_app, "/system/jobs", "tr[data-job]")
    page.set_viewport_size({"width": 390, "height": 800})
    page.wait_for_timeout(100)
    wide = page.evaluate("""() => [...document.querySelectorAll('.table-wrap')]
        .filter(w => w.scrollWidth > w.clientWidth + 1 && getComputedStyle(w).overflowX !== 'visible').length""")
    assert wide == 0
    assert page.locator("td[data-label]").count() > 0


# ── Collection: loading, intervals in minutes, a retry (slip 8, 11, 14) ────────

def test_collection_says_it_is_loading(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    held, hold = [], {"on": True}
    page.route("**/api/system/collection**", lambda r: held.append(r) if hold["on"] else r.continue_())
    page.goto(live_app.url + "/system/collection")
    page.wait_for_selector("[data-role=collection-settings-loading]")
    page.wait_for_selector("[data-role=modes-loading]")
    hold["on"] = False
    for r in held:
        r.continue_()
    page.wait_for_selector("[data-role=collection-settings]")
    expect(page.locator("[data-role=collection-settings-loading]")).to_have_count(0)


def test_an_interval_is_said_in_minutes_at_its_box(context, live_app):
    page = _collection(context, live_app)
    box = page.locator("input[name=traffic_min]")
    assert "5" in page.inner_text("label:has(input[name=traffic_min]) .hint") and "1440" in page.inner_text("label:has(input[name=traffic_min]) .hint")
    box.fill("2.5")
    page.click("[data-role=collection-settings] button[type=submit]")
    _wait(page, "document.activeElement && document.activeElement.name === 'traffic_min'")
    assert "1440" in box.evaluate("b => b.validationMessage")
    assert live_app.ctx.settings.current().collection.traffic_interval_seconds == 600
    box.fill("１２")  # full width
    page.click("[data-role=collection-settings] button[type=submit]")
    page.wait_for_selector("[data-role=collection-settings] .form-ok")
    assert live_app.ctx.settings.current().collection.traffic_interval_seconds == 720
    # the server's own refusal is said in minutes, for that box
    page.route("**/api/system/collection", lambda r: r.fulfill(status=400, content_type="application/json", body=(
        '{"ok": false, "data": null, "error": {"code": "invalid_input", "field": "settings.traffic_interval_seconds",'
        ' "message_key": "err_v_min", "params": {"min": "300"}}}')) if r.request.method == "PUT" else r.continue_())
    box.fill("6")
    page.click("[data-role=collection-settings] button[type=submit]")
    page.wait_for_selector("#collection-settings-error")
    said = page.inner_text("#collection-settings-error")
    assert "300" not in said and "minutes" in said and "traffic" in said.lower()
    assert box.get_attribute("aria-invalid") == "true"


def test_how_far_collection_read_has_a_retry(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    failing = {"on": True}
    page.route("**/api/system/collection/data*", lambda r: r.abort() if failing["on"] else r.continue_())
    page.goto(live_app.url + "/system/collection")
    page.wait_for_selector("[data-role=modes-unread]")
    page.wait_for_load_state("networkidle")  # the status read too, which reads this again when it changes
    expect(page.locator("[data-role=modes-unread]")).to_be_visible()
    failing["on"] = False
    page.click("[data-role=modes-unread] button")
    page.wait_for_selector("[data-role=modes]")


# ── Logs, operator log, diagnostics (A57, A58, C17, slip 14, Diagnostics) ─────

def test_a_log_search_is_in_the_address_and_a_late_one_is_not_shown(context, live_app):
    page = _page(context, live_app, "/system/logs", "form")
    page.wait_for_selector("[data-role=log-lines], .muted")
    held = []
    page.route("**/api/system/logs/**", lambda r: held.append(r) if "slow" in (r.request.post_data or "") else r.continue_())
    page.fill("input[name=contains]", "slow")
    page.click("button:has-text('Search')")
    for _ in range(200):
        if held:
            break
        page.wait_for_timeout(20)
    assert held
    page.fill("input[name=contains]", "fast")
    page.click("button:has-text('Search')")
    _wait(page, "location.search.includes('contains=fast')")
    page.wait_for_selector("[data-role=log-lines], p.muted:has-text('No')")
    shown = page.inner_text("section.page")
    held[0].fulfill(status=200, content_type="application/json", body=(
        '{"ok": true, "data": {"lines": [{"ts": "2026-01-01T00:00:00Z", "level": "INFO", "module": "x", "message": "LATE"}],'
        ' "truncated": false}, "error": null}'))
    page.wait_for_timeout(300)
    assert "LATE" not in page.inner_text("section.page") and page.inner_text("section.page") == shown
    page.go_back()
    expect(page.locator("input[name=contains]")).to_have_value("slow")


def test_a_log_search_that_fails_does_not_show_the_lines_before(context, live_app):
    page = _page(context, live_app, "/system/logs", "form")
    page.wait_for_selector("[data-role=log-lines], p.muted")
    page.route("**/api/system/logs/**", lambda r: r.fulfill(status=500, body=""))
    page.select_option("select[name=level]", "ERROR")
    page.click("button:has-text('Search')")
    page.wait_for_selector("[data-role=logs-unread]")
    assert page.locator("[data-role=log-lines]").count() == 0
    page.unroute("**/api/system/logs/**")
    page.click("[data-role=logs-unread] button")
    expect(page.locator("[data-role=logs-unread]")).to_have_count(0)


def test_the_operator_log_text_box_follows_the_address(context, live_app):
    page = _page(context, live_app, "/system/operations", "[data-role=operator-log]")
    page.fill("input[name=text]", "first")
    page.press("input[name=text]", "Enter")
    _wait(page, "location.search.includes('text=first')")
    page.fill("input[name=text]", "second")
    page.press("input[name=text]", "Enter")
    _wait(page, "location.search.includes('text=second')")
    page.go_back()
    _wait(page, "location.search.includes('text=first')")
    expect(page.locator("input[name=text]")).to_have_value("first")


@pytest.mark.parametrize(("path", "ready", "box", "param"), [
    ("/system/operations", "[data-role=operator-log]", "input[name=text]", "text"),
    ("/system/logs", "input[name=contains]", "input[name=contains]", "contains"),
    ("/", "[data-role=alerts-home]", "input[type=search]", "text"),
])
def test_back_before_the_search_was_drawn_puts_the_box_back_too(context, live_app, path, ready, box, param):
    """Two moves drawn as one: the address was then what it was when it was last drawn, and the box kept the search
    taken back (CI, 2026-12-25)."""
    _pce(live_app.ctx, BASE)  # without one the alerts page is the steps to set one
    page = context.new_page()
    # React draws when its message to itself arrives: held back, the page is as slow as it likes to be
    page.add_init_script("""(() => {
        const post = MessagePort.prototype.postMessage, held = [];
        MessagePort.prototype.postMessage = function (...a) { if (window.__slow) held.push([this, a]); else post.apply(this, a); };
        window.__draw = () => { window.__slow = false; for (const [port, a] of held.splice(0)) post.apply(port, a); };
    })()""")
    sign_in(page, live_app.url)
    page.goto(live_app.url + path)
    page.wait_for_selector(ready)
    page.fill(box, "first")
    page.press(box, "Enter")
    _wait(page, f"location.search.includes('{param}=first')")
    page.wait_for_load_state("networkidle")
    page.fill(box, "second")
    page.evaluate("(box) => { window.__slow = true; document.querySelector(box).form.requestSubmit(); }", box)
    _wait(page, f"location.search.includes('{param}=second')")
    page.evaluate("history.back()")
    _wait(page, f"location.search.includes('{param}=first')")
    page.evaluate("window.__draw()")
    expect(page.locator(box)).to_have_value("first")


def test_an_operator_log_that_cannot_be_read_has_a_retry(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    page.route("**/api/system/operations*", lambda r: r.abort())
    page.goto(f"{live_app.url}/system/operations")
    page.wait_for_selector("[data-role=ops-unread]")
    page.unroute("**/api/system/operations*")
    page.click("[data-role=ops-unread] button")
    page.wait_for_selector("[data-role=ops-total]")


def test_diagnostics_say_aloud_how_the_download_went(context, live_app):
    page = _page(context, live_app, "/system/diagnostics", "[data-role=diagnostics]")
    page.route("**/system/diagnostics/export*", lambda r: r.fulfill(status=502, body="bad"))
    page.click("[data-role=diagnostics] button.btn-primary")
    page.wait_for_selector("[data-role=diagnostics] .form-error")
    _wait(page, "document.querySelector('[data-role=announcer]').textContent.trim().length > 0")
    assert page.inner_text("[data-role=diagnostics] .form-error") in page.inner_text("[data-role=announcer]")


# ── Security (A13, C30, keys B1, slip 2) ──────────────────────────────────────

def _security(context, live_app):
    return _page(context, live_app, "/system/security", "[data-role=session-limits]")


def test_session_limits_keep_what_is_typed_and_another_save_is_no_conflict(context, live_app):
    page = _security(context, live_app)
    idle = page.locator("input[name=idle_timeout_minutes]")
    idle.fill("")
    assert idle.input_value() == ""
    page.click("[data-role=session-limits] button[type=submit]")
    _wait(page, "document.activeElement && document.activeElement.name === 'idle_timeout_minutes'")
    idle.fill("４５")
    ctx = live_app.ctx  # somebody saves the addresses meanwhile
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["web"].update(allowed_ips=["127.0.0.1"]))
    page.click("[data-role=session-limits] button[type=submit]")
    page.wait_for_selector("[data-role=session-limits] .form-ok")
    cur = ctx.settings.current()
    assert cur.web.idle_timeout_minutes == 45 and cur.web.allowed_ips == ("127.0.0.1",)


def test_limits_somebody_else_set_are_asked_about_after_a_password_change_here(context, live_app):
    """The password's save has the page read its settings again: typed limits then went over somebody else's unasked."""
    page = _security(context, live_app)
    page.fill("input[name=idle_timeout_minutes]", "45")
    ctx = live_app.ctx
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["web"].update(idle_timeout_minutes=90))
    form = page.locator("form:has(input[autocomplete=new-password])")
    form.locator("input[autocomplete=current-password]").fill("illumio")
    form.locator("input[autocomplete=new-password] >> nth=0").fill("a-new-password-1")
    form.locator("input[autocomplete=new-password] >> nth=1").fill("a-new-password-1")
    form.locator("button[type=submit]").click()
    note = page.locator("[data-role=session-limits] [data-role=conflict]")
    note.wait_for()
    assert page.locator("input[name=idle_timeout_minutes]").input_value() == "45"
    assert ctx.settings.current().web.idle_timeout_minutes == 90
    note.locator("[data-role=conflict-mine]").click()
    page.wait_for_selector("[data-role=session-limits] .form-ok")
    assert ctx.settings.current().web.idle_timeout_minutes == 45


def test_addresses_with_full_width_separators_are_several(context, live_app):
    page = _security(context, live_app)
    page.fill("textarea[name=allowed_ips]", "127.0.0.1，10.0.0.0/8；192.168.0.0/16")
    page.click("form:has(textarea[name=allowed_ips]) button[type=submit]")
    page.wait_for_selector("form:has(textarea[name=allowed_ips]) .form-ok")
    assert live_app.ctx.settings.current().web.allowed_ips == ("127.0.0.1", "10.0.0.0/8", "192.168.0.0/16")


def test_a_changed_password_leaves_no_passwords_in_the_boxes(context, live_app):
    page = _security(context, live_app)
    form = page.locator("form:has(input[autocomplete=new-password])")
    form.locator("input[autocomplete=current-password]").fill("wrong-password-0")
    form.locator("input[autocomplete=new-password] >> nth=0").fill("a-new-password-1")
    form.locator("input[autocomplete=new-password] >> nth=1").fill("a-new-password-1")
    form.locator("button[type=submit]").click()
    form.locator(".form-error").wait_for()
    form.locator("input[autocomplete=current-password]").fill("illumio")
    form.locator("button[type=submit]").click()
    ok = page.locator("text=Password changed.")
    expect(ok).to_be_visible()
    for box in form.locator("input[type=password]").all():
        assert box.input_value() == ""
    assert form.locator(".form-error").count() == 0
    form.locator("input[autocomplete=new-password] >> nth=0").fill("x")
    expect(ok).to_have_count(0)


# ── Certificate (A19, A54, A55, B30, pending requests) ────────────────────────

TLS_FORM = "form:has(select[name=min_version])"


def _tls(context, live_app):
    return _page(context, live_app, "/system/tls", TLS_FORM)  # a selector the page had before too


def test_what_is_typed_while_a_certificate_save_is_under_way_stays(context, live_app):
    page = _tls(context, live_app)
    held = []
    page.route("**/api/system/tls", lambda r: held.append(r) if r.request.method == "PUT" else r.continue_())
    page.select_option("select[name=min_version]", "TLSv1.3")
    page.click(f"{TLS_FORM} button[type=submit]")
    for _ in range(200):
        if held:
            break
        page.wait_for_timeout(20)
    page.fill("input[name=validity_days]", "200")  # typed while the save is under way
    held[0].continue_()
    page.wait_for_selector(f"{TLS_FORM} .form-ok")
    expect(page.locator("input[name=validity_days]")).to_have_value("200")
    assert live_app.ctx.settings.current().web.tls.min_version == "TLSv1.3"


def test_renew_waits_for_the_settings_shown_to_be_saved(context, live_app):
    page = _tls(context, live_app)
    renew = page.locator(f"{TLS_FORM} button:has-text('Renew now')")
    expect(renew).to_be_enabled()
    page.fill("input[name=validity_days]", "100")
    expect(renew).to_be_disabled()
    page.wait_for_selector("[data-role=tls-renew-unsaved]")
    page.fill("input[name=validity_days]", "")
    assert page.locator("input[name=validity_days]").input_value() == ""  # not 0


def test_a_certificate_request_is_shown_only_for_the_fields_it_was_made_from(context, live_app):
    page = _tls(context, live_app)
    page.click("[data-role=tls-ca] summary")
    page.fill("input[name=cn]", "ops.example.com")
    page.fill("input[name=san_dns]", "ops.example.com，ops2.example.com")
    page.click("[data-role=tls-ca] button:has-text('Generate')")
    page.wait_for_selector("[data-role=tls-csr]")
    page.wait_for_selector("[data-role=tls-pending]")
    page.fill("input[name=o]", "Example")
    expect(page.locator("[data-role=tls-csr]")).to_have_count(0)
    page.route("**/api/system/tls/csr", lambda r: r.fulfill(status=500, body=""))
    page.click("[data-role=tls-ca] button:has-text('Generate')")
    page.wait_for_selector("[data-role=tls-ca] .form-error")
    expect(page.locator("[data-role=tls-csr]")).to_have_count(0)


# ── Lateral settings (C02, C03, A25, keys B1) ─────────────────────────────────

def _lateral(context, live_app):
    return _page(context, live_app, "/system/lateral", "[data-role=lateral-settings]")


def test_a_port_that_cannot_be_added_says_why(context, live_app):
    page = _lateral(context, live_app)
    form = page.locator("[data-role=lateral-settings]")
    add = form.get_by_role("button", name="Add port")
    error = form.locator("[data-role=lateral-port-error]")
    add.click()
    expect(error).to_be_visible()
    form.locator("input[name=new_port]").fill("0")
    add.click()
    expect(error).to_contain_text("65535")
    assert "0/TCP" not in form.locator("dd[data-ports=remote]").inner_text().split(", ")
    form.locator("input[name=new_port]").fill("４４４４")  # full width
    expect(error).to_have_count(0)
    add.click()
    expect(form.locator("dd[data-ports=remote]")).to_contain_text("4444/TCP")
    form.locator("input[name=new_port]").fill("4444")
    add.click()
    expect(error).to_contain_text("4444/TCP")


def test_program_names_keep_their_spaces(context, live_app):
    page = _lateral(context, live_app)
    box = page.locator("input[name^=expected_]").first
    box.fill("Remote Agent.exe; sshd")
    page.locator("textarea[name=suspicious_tools]").fill("Remote Utilities\npsexec.exe")
    page.click("[data-role=lateral-settings] button[type=submit]")
    page.wait_for_selector("[data-role=lateral-settings] .form-ok")
    lat = live_app.ctx.settings.current().lateral
    assert lat.expected_initiators[0].processes == ("remote agent.exe", "sshd")  # kept lower case by the server
    assert lat.suspicious_tools == ("Remote Utilities", "psexec.exe")


def test_a_threshold_keeps_what_is_typed_and_another_save_is_no_conflict(context, live_app):
    page = _lateral(context, live_app)
    page.locator("[data-role=thresholds-all] > summary").click()
    box = page.locator("input[name=fanout_targets]")
    box.fill("")
    assert box.input_value() == ""
    page.click("[data-role=lateral-settings] button[type=submit]")
    _wait(page, "document.activeElement && document.activeElement.name === 'fanout_targets'")
    box.fill("２５")
    ctx = live_app.ctx  # another threshold and another field saved elsewhere meanwhile
    assert ctx.settings.current().lateral.graph_hops != 5
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["lateral"].update(graph_hops=5, environment_label_key="zone"))
    page.click("[data-role=lateral-settings] button[type=submit]")
    page.wait_for_selector("[data-role=lateral-settings] .form-ok")
    assert page.locator("[data-role=conflict]").count() == 0
    lat = ctx.settings.current().lateral
    assert lat.detectors.fanout_targets == 25 and lat.graph_hops == 5 and lat.environment_label_key == "zone"


def test_lateral_settings_that_cannot_be_read_have_a_retry(context, live_app):
    page = context.new_page()
    sign_in(page, live_app.url)
    failing = {"on": True}
    page.route("**/api/system/lateral", lambda r: r.abort() if failing["on"] and r.request.method == "GET" else r.continue_())
    page.goto(f"{live_app.url}/system/lateral")
    page.wait_for_selector("[data-role=lateral-unread]")
    failing["on"] = False
    page.click("[data-role=lateral-unread] button")
    page.wait_for_selector("[data-role=lateral-settings]")


def test_a_refused_channel_field_takes_the_focus_and_names_its_message(context, live_app):
    page = _channels(context, live_app)
    hook = page.locator("[data-channel=webhook]")
    hook.locator("summary").first.click()
    hook.locator("input[name=webhook_url]").fill("not a url")
    hook.locator("summary").first.click()  # folded again: the refusal opens it
    page.click("[data-role=channels] button[type=submit]")
    _wait(page, "document.activeElement && document.activeElement.name === 'webhook_url'")
    box = hook.locator("input[name=webhook_url]")
    assert box.get_attribute("aria-invalid") == "true"
    said = page.locator(f"#{box.get_attribute('aria-describedby')}")
    expect(said).to_contain_text("https://")



# ── What the review of this batch asked to be shown (conflicts, other destinations, names, unsaved work) ──

def test_a_conflict_on_a_channel_names_it_and_shows_none_of_its_values(context, live_app):
    ctx = live_app.ctx
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["alerts"]["channels"]["smtp"].update(
        host="mail.example.com", username="ops", password="SMTP-PAGE-SECRET"))
    page = _channels(context, live_app)
    page.fill("input[name=smtp_sender]", "mine@example.com")
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["alerts"]["channels"]["smtp"].update(sender="theirs@example.com"))
    page.click("[data-role=channels] button[type=submit]")
    note = page.locator("[data-role=conflict]")
    note.wait_for()
    said = note.inner_text()
    assert "SMTP" in said or "mail" in said.lower()
    for leak in ("SMTP-PAGE-SECRET", "********", "theirs@example.com", "[object Object]", "{"):
        assert leak not in said


def test_a_conflict_on_a_destination_shows_none_of_its_values(context, live_app):
    page = _siem(context, live_app, _siem_dest(DEST, "splunk", transport="hec", port=8088, hec_token="HEC-PAGE-SECRET"))
    page.check("[data-name=splunk] input[name=siem_mask_pii]")
    ctx = live_app.ctx
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["siem"]["destinations"][0].update(format="cef"))
    page.click("[data-role=siem-settings] button[type=submit]")
    note = page.locator("[data-role=conflict]")
    note.wait_for()
    said = note.inner_text()
    assert "splunk" in said
    for leak in ("HEC-PAGE-SECRET", "********", "cef", "CEF", "[object Object]", "{"):
        assert leak not in said


def test_destinations_edited_or_added_elsewhere_survive_this_save(context, live_app):
    other, third = "c" * 32, "d" * 32
    page = _siem(context, live_app, _siem_dest(DEST, "first"), _siem_dest(other, "second"))
    page.fill("[data-name=first] input[name=siem_host]", "10.0.0.1")
    ctx = live_app.ctx

    def theirs(d):
        d["siem"]["destinations"][1]["host"] = "10.0.0.2"
        d["siem"]["destinations"].append(_siem_dest(third, "third"))
    ctx.settings.update(ctx.settings.current().revision, theirs)
    page.click("[data-role=siem-settings] button[type=submit]")
    page.wait_for_selector(SAVED)
    hosts = {d.name: d.host for d in ctx.settings.current().siem.destinations}
    assert hosts == {"first": "10.0.0.1", "second": "10.0.0.2", "third": "127.0.0.1"}
    expect(page.locator("[data-role=siem-destination]")).to_have_count(3)


def _add(page, name):
    page.click("[data-role=siem-add]")
    card = page.locator("[data-role=siem-destination]").last
    card.locator("input[name=siem_name]").fill(name)
    page.locator(f"[data-name={name}] input[name=siem_host]").fill("10.0.0.7")


def test_two_people_each_adding_a_destination_get_both(context, live_app):
    page = _siem(context, live_app, _siem_dest(DEST, "first"))
    _add(page, "mine")
    ctx = live_app.ctx
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["siem"]["destinations"].append(_siem_dest("d" * 32, "theirs")))
    page.click("[data-role=siem-settings] button[type=submit]")
    page.wait_for_selector(SAVED)
    assert {d.name for d in ctx.settings.current().siem.destinations} == {"first", "mine", "theirs"}
    assert page.locator("[data-role=conflict], [data-role=unsaved-bar]").count() == 0


@pytest.mark.parametrize(("answer", "left"), [("mine", {"first": "127.0.0.1", "second": "10.0.0.9"}), ("theirs", {"first": "127.0.0.1"})])
def test_a_destination_removed_while_it_is_edited_here_is_asked_about(context, live_app, answer, left):
    """Its edit went without a word: the save took the list without it."""
    page = _siem(context, live_app, _siem_dest(DEST, "first"), _siem_dest("c" * 32, "second"))
    page.fill("[data-name=second] input[name=siem_host]", "10.0.0.9")
    ctx = live_app.ctx
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["siem"]["destinations"].pop())
    page.click("[data-role=siem-settings] button[type=submit]")
    note = page.locator("[data-role=conflict]")
    note.wait_for()
    assert "second" in note.inner_text() and "removed" in note.inner_text()
    page.click("[data-role=siem-settings] button[type=submit]")  # no answer: the question takes the focus
    expect(page.locator("[data-role=conflict-mine]")).to_be_focused()
    page.click(f"[data-role=conflict-{answer}]")
    if answer == "mine":
        page.wait_for_selector(SAVED)
    expect(page.locator("[data-role=siem-destination]")).to_have_count(len(left))
    expect(page.locator("[data-role=unsaved-bar]")).to_have_count(0)
    assert {d.name: d.host for d in ctx.settings.current().siem.destinations} == left


def test_a_destination_added_while_a_save_is_under_way_stays(context, live_app):
    page = _siem(context, live_app, _siem_dest(DEST, "first"))
    page.fill("[data-name=first] input[name=siem_host]", "10.0.0.1")
    held = []
    page.route("**/api/siem/settings", lambda r: held.append(r) if r.request.method == "PUT" else r.continue_())
    page.click("[data-role=siem-settings] button[type=submit]")
    while not held:
        page.wait_for_timeout(20)
    _add(page, "later")
    held[0].continue_()
    page.wait_for_selector("[data-role=siem-settings] button[type=submit]:not([disabled])")
    assert page.locator("[data-name=later] input[name=siem_host]").input_value() == "10.0.0.7"
    page.unroute("**/api/siem/settings")
    page.click("[data-role=siem-settings] button[type=submit]")
    page.wait_for_selector(SAVED)
    assert {d.name for d in live_app.ctx.settings.current().siem.destinations} == {"first", "later"}


def test_a_siem_save_replaces_the_test_said_before_it(context, live_app):
    page = _siem(context, live_app, _siem_dest(DEST, "graylog"))
    card = page.locator("[data-name=graylog]")
    page.route("**/api/siem/test", lambda r: r.fulfill(status=200, content_type="application/json",
               body='{"ok": true, "data": {"ok": false, "error": "refused"}, "error": null}'))
    card.locator("[data-role=siem-test]").click()
    card.locator("[data-role=siem-test-result]").wait_for()
    page.click("[data-role=siem-settings] button[type=submit]")
    page.wait_for_selector(SAVED)
    expect(card.locator("[data-role=siem-test-result]")).to_have_count(0)
    card.locator("[data-role=siem-test]").click()
    card.locator("[data-role=siem-test-result]").wait_for()
    expect(page.locator(SAVED)).to_have_count(0)


def test_repeated_controls_carry_the_name_of_what_they_are_for(context, live_app):
    page = _channels(context, live_app)
    names = page.locator("[data-role=channels] input[type=checkbox][name$=_enabled]").evaluate_all("bs => bs.map(b => b.getAttribute('aria-label'))")
    assert len(set(names)) == len(names) == 5
    ctx = live_app.ctx
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["siem"].update(
        destinations=[_siem_dest(DEST, "graylog"), _siem_dest("c" * 32, "splunk")]))
    siem = context.new_page()
    siem.goto(f"{live_app.url}/siem")
    siem.wait_for_selector("[data-role=siem-test]")
    tests = siem.locator("[data-role=siem-test]").evaluate_all("bs => bs.map(b => b.getAttribute('aria-label'))")
    assert len(tests) == 2 and "graylog" in tests[0] and "splunk" in tests[1]


def test_a_certificate_request_being_typed_is_unsaved_work(context, live_app):
    page = _tls(context, live_app)
    page.click("[data-role=tls-ca] summary")
    assert page.locator("[data-role=unsaved-bar]").count() == 0
    page.fill("input[name=cn]", "ops.example.com")
    page.wait_for_selector("[data-role=unsaved-bar]")
    page.fill("input[name=cn]", "")
    expect(page.locator("[data-role=unsaved-bar]")).to_have_count(0)
    page.fill("textarea[name=cert_pem]", "-----BEGIN CERTIFICATE-----")
    page.wait_for_selector("[data-role=unsaved-bar]")


def test_a_request_field_that_cannot_be_used_is_named(context, live_app):
    page = _tls(context, live_app)
    page.click("[data-role=tls-ca] summary")
    page.fill("input[name=cn]", "ops.example.com")
    page.fill("input[name=c]", "T")
    page.click("[data-role=tls-ca] button:has-text('Generate')")
    page.wait_for_selector("#tls-ca-error")
    assert "Country" in page.inner_text("#tls-ca-error") or "country" in page.inner_text("#tls-ca-error")
    assert page.get_attribute("input[name=c]", "aria-invalid") == "true"


TYPE_AFTER_SUBMIT = """([form, box, text]) => {
    const input = document.querySelector(box);
    document.querySelector(form).requestSubmit();
    const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    set.call(input, text);  // typed on, before the address has taken the search
    input.dispatchEvent(new Event('input', { bubbles: true }));
}"""


def test_what_is_typed_right_after_a_search_stays_in_the_box(context, live_app):
    page = _page(context, live_app, "/system/operations", "[data-role=operator-log]")
    page.fill("input[name=text]", "first")
    page.evaluate(TYPE_AFTER_SUBMIT, ["form:has(input[name=text])", "input[name=text]", "firstly"])
    _wait(page, "location.search.includes('text=first')")
    page.wait_for_timeout(300)
    expect(page.locator("input[name=text]")).to_have_value("firstly")
    page.goto(f"{live_app.url}/system/logs")
    page.wait_for_selector("input[name=contains]")
    page.fill("input[name=contains]", "first")
    page.evaluate(TYPE_AFTER_SUBMIT, ["form:has(input[name=contains])", "input[name=contains]", "firstly"])
    _wait(page, "location.search.includes('contains=first')")
    page.wait_for_timeout(300)
    expect(page.locator("input[name=contains]")).to_have_value("firstly")
