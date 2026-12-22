"""Settings › Lateral movement in a browser: pick labels, save, see the change kept; errors in words."""
from datetime import UTC, datetime

from playwright.sync_api import expect

from illumio_ops.store.flowdb import workloads
from illumio_ops.store.flowdb.labels import label_set_id
from tests.e2e.conftest import sign_in


def _inventory(ctx):
    with ctx.flows().connect() as conn:
        fin = label_set_id(conn, (("app", "Finance"), ("role", "DB")))
        workloads.replace_inventory(conn, [workloads.WorkloadRow(
            href="/orgs/1/workloads/w1", hostname="fin-db", name=None, managed=1, enforcement_mode="selective",
            visibility_level=None, os_id=None, ven_version=None, ven_href=None, label_set=fin, online=1,
            risk_exposure=None, risk_percent=None, risk_updated_at=None, fetched_at="x")])


def _open(page, base_url):
    sign_in(page, base_url)
    page.click(".sidenav .nav-item[data-nav='/system']")
    page.click(".subnav >> a[href=\"/system/lateral\"]")
    page.wait_for_selector("[data-role=lateral-settings]")


def _unfold(page, role):
    page.locator(f"[data-role={role}] > summary").click()


def test_critical_asset_picked_saved_and_kept(context, live_app):
    _inventory(live_app.ctx)
    page = context.new_page()
    _open(page, live_app.url)
    picker = page.locator("[data-picker=critical_assets]")
    expect(picker).to_contain_text("None set")
    picker.locator("select[name=critical_assets_key]").select_option("app")
    picker.locator("select[name=critical_assets_value]").select_option("Finance")
    picker.get_by_role("button", name="Add").click()
    form = page.locator("[data-role=lateral-settings]")
    form.get_by_role("button", name="Save").click()
    expect(form.locator(".form-ok")).to_have_text("Saved.")
    assert [(s.key, s.value) for s in live_app.ctx.settings.current().lateral.critical_assets] == [("app", "Finance")]
    page.reload()
    page.wait_for_selector("[data-role=lateral-settings]")
    expect(page.locator("[data-picker=critical_assets] .chip")).to_have_text(["app=Finance×"])


def test_invalid_value_is_said_in_words_and_ports_listed(context, live_app):
    page = context.new_page()
    _open(page, live_app.url)
    expect(page.locator("[data-role=admin-ports] tr[data-port='3389']").first).to_contain_text("Built in")
    expect(page.locator("[data-role=baseline]")).to_contain_text("of 30 days")
    form = page.locator("[data-role=lateral-settings]")
    expect(form.locator("[data-role=thresholds]")).to_contain_text("Every threshold is at its default.")
    _unfold(page, "thresholds-all")
    form.locator("input[name=graph_hops]").fill("9")
    _unfold(page, "thresholds-all")  # folded again: the refused one is opened by the page
    expect(form.locator("input[name=graph_hops]")).to_be_hidden()
    form.get_by_role("button", name="Save").click()
    alert = form.locator(".form-error")
    expect(alert).to_be_visible()
    expect(alert).to_have_attribute("data-field", "settings.graph_hops")
    expect(form.locator("input[name=graph_hops]")).to_be_visible()
    expect(form.locator("input[name=graph_hops]")).to_have_attribute("aria-invalid", "true")
    assert live_app.ctx.settings.current().lateral.graph_hops == 3


def test_observation_beyond_baseline_says_what_is_used(context, live_app):
    page = context.new_page()
    _open(page, live_app.url)
    form = page.locator("[data-role=lateral-settings]")
    _unfold(page, "thresholds-all")
    form.locator("input[name=observation_days]").fill("60")
    expect(form).to_contain_text("The graph uses 30 days")
    form.get_by_role("button", name="Save").click()
    expect(form.locator(".form-ok")).to_be_visible()
    page.reload()
    expect(page.locator("[data-role=observation-capped]")).to_be_visible()  # said with the thresholds folded


def test_anomaly_settings_and_port_class_saved_and_kept(context, live_app):
    page = context.new_page()
    _open(page, live_app.url)
    expect(page.locator("[data-role=admin-ports] tr[data-port='389'] [data-class=directory]").first).to_have_text(
        "Directory / authentication")
    form = page.locator("[data-role=lateral-settings]")
    form.locator("input[name=new_port]").fill("1521")
    form.locator("select[name=new_category]").select_option("database")
    form.get_by_role("button", name="Add port").click()
    anomaly = form.locator("[data-role=anomaly-settings]")
    anomaly.locator("input[name=peer_group_keys]").fill("app, env")
    anomaly.locator("input[name=directory_server_ips]").fill("10.0.0.5")
    anomaly.locator("textarea[name=suspicious_tools]").fill("PsExec.exe, nc")
    expect(form.locator("dd[data-ports=database]")).to_contain_text("1521/TCP")  # said before it is saved
    _unfold(page, "thresholds-all")
    form.locator("input[name=peer_min_group]").fill("4")
    form.get_by_role("button", name="Save").click()
    expect(form.locator(".form-ok")).to_have_text("Saved.")
    lat = live_app.ctx.settings.current().lateral
    assert lat.peer_group_keys == ("app", "env") and lat.directory_server_ips == ("10.0.0.5",)
    assert lat.suspicious_tools == ("psexec.exe", "nc") and lat.detectors.peer_min_group == 4
    assert [(p.port, p.category) for p in lat.extra_admin_ports] == [(1521, "database")]
    page.reload()
    page.wait_for_selector("[data-role=lateral-settings]")
    expect(page.locator("input[name=peer_group_keys]")).to_have_value("app, env")
    expect(page.locator("[data-role=thresholds-changed] li")).to_have_text(["Peer deviation: smallest group: 4 (default 5)"])
    expect(page.locator("[data-role=admin-ports] tr[data-port='1521'] [data-class=database]")).to_have_text("Database")


def test_ports_shown_follow_the_form_before_it_is_saved(context, live_app):
    from illumio_ops.store.flowdb import ransomware

    with live_app.ctx.flows().connect() as conn:
        ransomware.upsert_services(conn, "/orgs/1/workloads/w1", [
            {"name": "Tool", "port": 7777, "proto": 6, "severity": "high", "category": "admin"}],
            source_updated_at=None, at=datetime.now(UTC))
        conn.commit()
    page = context.new_page()
    _open(page, live_app.url)
    form = page.locator("[data-role=lateral-settings]")
    remote, database = form.locator("dd[data-ports=remote]"), form.locator("dd[data-ports=database]")
    save = form.get_by_role("button", name="Save")

    def add(category):
        form.locator("input[name=new_port]").fill("1521")
        form.locator("select[name=new_category]").select_option(category)
        form.get_by_role("button", name="Add port").click()

    add("remote")
    _unfold(page, "ports-list")
    form.locator("tr[data-port='22'] button").click()
    save.click()
    expect(form.locator(".form-ok")).to_be_visible()
    # a saved removal put back, a saved port given another class, the PCE's ports left out
    expect(remote).not_to_contain_text("22/TCP,")
    form.get_by_role("button", name="Put back 22/TCP").click()
    expect(remote).to_contain_text("22/TCP,")
    expect(remote).to_contain_text("1521/TCP")
    form.locator("tr[data-port='1521'] button").click()
    add("database")
    expect(database).to_contain_text("1521/TCP")
    expect(remote).not_to_contain_text("1521/TCP")
    expect(remote).to_contain_text("7777/TCP")
    form.locator("input[name=include_pce_admin_services]").uncheck()
    expect(remote).not_to_contain_text("7777/TCP")


def test_a_port_added_and_built_in_counts_once_and_goes_with_one_click(context, live_app):
    page = context.new_page()
    _open(page, live_app.url)
    form = page.locator("[data-role=lateral-settings]")

    def add():
        form.locator("input[name=new_port]").fill("23")
        form.locator("select[name=new_category]").select_option("database")
        form.get_by_role("button", name="Add port").click()

    add()
    remote, database = form.locator("dd[data-ports=remote]"), form.locator("dd[data-ports=database]")
    expect(remote).to_contain_text("23/TCP")
    expect(database).not_to_contain_text("23/TCP")  # the detectors take the built-in class
    _unfold(page, "ports-list")
    expect(form.locator("tr[data-port='23']")).to_have_count(2)
    form.locator("tr[data-port='23'] button").first.click()
    expect(form.locator("tr[data-port='23']")).to_have_count(0)
    form.get_by_role("button", name="Save").click()
    expect(form.locator(".form-ok")).to_be_visible()
    lat = live_app.ctx.settings.current().lateral
    assert [(p.port, p.proto) for p in lat.removed_admin_ports] == [(23, 6)] and lat.extra_admin_ports == ()
    add()  # a removed port added by hand is no longer removed
    form.get_by_role("button", name="Save").click()
    expect(form.locator(".form-ok")).to_be_visible()
    lat = live_app.ctx.settings.current().lateral
    assert lat.removed_admin_ports == () and [p.port for p in lat.extra_admin_ports] == [23]
