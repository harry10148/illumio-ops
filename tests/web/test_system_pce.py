import responses

from illumio_ops.settings.secrets import MASK

from .conftest import LOCAL, login

BASE = "https://pce.example.com:8443"


def _put(client, body):
    from .conftest import csrf
    return client.put("/api/system/pce", json=body, environ_overrides=LOCAL, headers={"X-CSRFToken": csrf(client)})


def _form(**kw):
    base = {"url": BASE, "org_id": "1", "api_key": "api_key_value", "api_secret": "SECRETVALUE",
            "deployment_type": "on_prem", "console_url": None, "verify_tls": True}
    return base | kw


def _save(client, **kw):
    rev = client.get("/api/system/pce", environ_overrides=LOCAL).get_json()["data"]["revision"]
    form = _form(**kw)
    if "data_choice" in kw and "data_choice_target" not in kw:  # the answer to the question asked about this target
        form["data_choice_target"] = _target(form["url"], form["org_id"])
    return _put(client, form | {"revision": rev})


def _target(url, org):
    from illumio_ops.services.collect.guard import normalize_target
    u, o = normalize_target(url, org)
    return f"{u}#{o}"


def test_get_masks_secrets(client, ctx):
    login(client)
    assert _save(client).status_code == 200
    r = client.get("/api/system/pce", environ_overrides=LOCAL)
    data = r.get_json()["data"]
    assert data["api_key"] == MASK and data["api_secret"] == MASK
    assert b"SECRETVALUE" not in r.data and data["url"] == BASE
    assert data["revision"] == ctx.settings.current().revision


def test_put_masked_secret_keeps_existing(client, ctx):
    login(client)
    _save(client)
    assert _save(client, api_key=MASK, api_secret="", url=BASE + "/").status_code == 200
    pce = ctx.settings.current().pce
    assert pce.api_key == "api_key_value" and pce.api_secret == "SECRETVALUE"
    assert MASK not in ctx.paths.settings_file.read_text()


def test_put_stale_revision_returns_409(client, ctx):
    login(client)
    rev = client.get("/api/system/pce", environ_overrides=LOCAL).get_json()["data"]["revision"]
    assert _put(client, _form() | {"revision": rev}).status_code == 200
    r = _put(client, _form(org_id="2") | {"revision": rev})
    assert r.status_code == 409 and r.get_json()["error"]["code"] == "stale_revision"
    assert ctx.settings.current().pce.org_id == "1"


def test_put_invalid_url_returns_field_error(client, ctx):
    login(client)
    before = ctx.paths.settings_file.read_bytes()
    r = _save(client, url="pce.example.com")
    err = r.get_json()["error"]
    assert r.status_code == 400 and err["code"] == "invalid_settings" and err["field"] == "pce.url"
    assert ctx.paths.settings_file.read_bytes() == before


def test_put_does_not_touch_events_timeout(client, ctx):
    login(client)
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["pce"].update(events_timeout_seconds=90))
    _save(client)
    assert ctx.settings.current().pce.events_timeout_seconds == 90


def test_probe_unconfigured_returns_409(client):
    login(client)
    from .conftest import post
    r = post(client, "/api/system/pce/probe")
    assert r.status_code == 409 and r.get_json()["error"]["code"] == "pce_not_configured"


@responses.activate
def test_probe_writes_latest(client):
    responses.add_passthru("http://localhost")
    login(client)
    _save(client, deployment_type="saas")
    responses.add(responses.GET, f"{BASE}/api/v2/noop", status=401)
    from .conftest import post
    r = post(client, "/api/system/pce/probe")
    run = r.get_json()["data"]
    assert r.status_code == 200
    assert run["results"] == [{"name": "noop", "ok": False, "status": 401, "category": "auth_failed",
                               "detail_key": "probe_auth_failed", "notes": []}]
    latest = client.get("/api/system/pce/latest", environ_overrides=LOCAL).get_json()["data"]
    assert latest["run"]["results"] == run["results"] and latest["run"]["checked_at"] == run["checked_at"]


def test_latest_is_empty_before_any_probe(client):
    login(client)
    assert client.get("/api/system/pce/latest", environ_overrides=LOCAL).get_json()["data"] == {"run": None}


def test_pce_endpoints_require_login(client):
    assert client.get("/api/system/pce", environ_overrides=LOCAL).status_code == 401


def test_changing_the_pce_address_requires_reentering_credentials(client, ctx):
    login(client)
    _save(client)
    r = _save(client, url="https://attacker.example.com:8443", api_key=MASK, api_secret=MASK)
    err = r.get_json()["error"]
    assert r.status_code == 400 and err["code"] == "credentials_required" and err["field"] == "api_key"
    assert ctx.settings.current().pce.url == BASE
    ok = _save(client, url="https://new-pce.example.com:8443", api_key="k2", api_secret="s2")
    assert ok.status_code == 200 and ctx.settings.current().pce.api_secret == "s2"


def test_weakening_tls_check_requires_reentering_credentials(client, ctx):
    login(client)
    _save(client)
    r = _save(client, verify_tls=False, api_key=MASK, api_secret=MASK)
    assert r.status_code == 400 and r.get_json()["error"]["code"] == "credentials_required"
    assert ctx.settings.current().pce.verify_tls is True
    assert _save(client, verify_tls="/etc/pki/ca.pem", api_key=MASK, api_secret=MASK).status_code == 400


def test_other_edits_keep_saved_credentials(client, ctx):
    login(client)
    _save(client)
    assert _save(client, deployment_type="saas", api_key=MASK, api_secret=MASK).status_code == 200
    assert ctx.settings.current().pce.api_secret == "SECRETVALUE"


def test_saving_an_unreadable_ca_bundle_is_refused(client, ctx):
    login(client)
    _save(client)
    r = _save(client, verify_tls="/nonexistent/ca.pem", api_key="k", api_secret="s")
    err = r.get_json()["error"]
    assert r.status_code == 400 and err["code"] == "ca_bundle_unreadable" and err["field"] == "verify_tls"


@responses.activate
def test_switching_pce_forgets_the_previous_probe(client, ctx):
    responses.add_passthru("http://localhost")
    login(client)
    _save(client, deployment_type="saas")
    responses.add(responses.GET, f"{BASE}/api/v2/noop", status=204)
    from .conftest import post
    post(client, "/api/system/pce/probe")
    assert client.get("/api/system/pce/latest", environ_overrides=LOCAL).get_json()["data"]["run"] is not None
    _save(client, deployment_type="saas", api_key=MASK, api_secret=MASK)  # same PCE: keep it
    assert client.get("/api/system/pce/latest", environ_overrides=LOCAL).get_json()["data"]["run"] is not None
    _save(client, url="https://other-pce.example.com:8443", api_key="k2", api_secret="s2")
    assert client.get("/api/system/pce/latest", environ_overrides=LOCAL).get_json()["data"]["run"] is None


def _bind(ctx, url=BASE, org="1"):
    from datetime import UTC, datetime

    from illumio_ops.store.flowdb import binding
    with ctx.flows().connect() as conn:
        binding.bind(conn, url, org, datetime.now(UTC))


def _bound(ctx):
    from illumio_ops.store.flowdb import binding
    with ctx.flows().connect() as conn:
        return binding.current(conn)


def test_pce_update_same_target_does_not_reset(client, ctx):
    login(client)
    _save(client)
    _bind(ctx)
    r = _save(client, url=BASE + "/", api_key=MASK, api_secret=MASK, console_url="https://console.example.com")
    assert r.status_code == 200 and r.get_json()["data"]["reset"] is None
    assert _bound(ctx) is not None


def test_pce_update_new_org_resets(client, ctx):
    login(client)
    _save(client)
    _bind(ctx)
    r = _save(client, org_id="2", data_choice="clear")
    assert r.status_code == 200
    reset = r.get_json()["data"]["reset"]
    assert reset is not None and "flows" in reset["cleared"]
    assert _bound(ctx) is None and ctx.settings.current().pce.org_id == "2"


def test_rejected_save_does_not_reset(client, ctx):
    login(client)
    _save(client)
    _bind(ctx)
    rev = client.get("/api/system/pce", environ_overrides=LOCAL).get_json()["data"]["revision"]
    assert _put(client, _form(org_id="2") | {"revision": rev - 1}).status_code == 409
    assert _bound(ctx) is not None


def test_a_switch_that_must_wait_for_a_reader_says_so_in_words(client, ctx, monkeypatch):
    from illumio_ops.store.flowdb import db as flowdb
    monkeypatch.setattr(flowdb, "RESET_WAIT_SECONDS", 0.2)
    login(client)
    _save(client)
    _bind(ctx)
    reader = ctx.flows().connect()  # a lock-free read still open on the old file
    r = _save(client, org_id="2", data_choice="clear")
    reader.close()
    body = r.get_json()
    assert r.status_code == 503 and body["error"]["code"] == "pce_switch_pending"
    assert ctx.settings.current().pce.org_id == "2" and _bound(ctx) is not None  # saved; cleared later


# ── optional write key (P5c-2: Rule Hit Count enable) ────────────────────────

def test_write_key_saved_masked_and_kept(client, ctx):
    login(client)
    assert _save(client, write_api_key="wk", write_api_secret="WRITESECRET").status_code == 200
    r = client.get("/api/system/pce", environ_overrides=LOCAL)
    data = r.get_json()["data"]
    assert data["write_api_key"] == MASK and data["write_api_secret"] == MASK and b"WRITESECRET" not in r.data
    assert _save(client, api_key=MASK, api_secret=MASK, write_api_key=MASK, write_api_secret="").status_code == 200
    pce = ctx.settings.current().pce
    assert (pce.write_api_key, pce.write_api_secret) == ("wk", "WRITESECRET")


def test_write_key_absent_reads_empty(client):
    login(client)
    _save(client)
    data = client.get("/api/system/pce", environ_overrides=LOCAL).get_json()["data"]
    assert data["write_api_key"] == "" and data["write_api_secret"] == ""


def test_write_key_cleared(client, ctx):
    login(client)
    _save(client, write_api_key="wk", write_api_secret="WRITESECRET")
    assert _save(client, api_key=MASK, api_secret=MASK, clear_write_key=True).status_code == 200
    pce = ctx.settings.current().pce
    assert (pce.write_api_key, pce.write_api_secret) == ("", "")


def test_moving_pce_requires_reentering_or_clearing_write_key(client, ctx):
    login(client)
    _save(client, write_api_key="wk", write_api_secret="WRITESECRET")
    moved = "https://new-pce.example.com:8443"
    r = _save(client, url=moved, api_key="k2", api_secret="s2", write_api_key=MASK, write_api_secret=MASK)
    err = r.get_json()["error"]
    assert r.status_code == 400 and err["code"] == "credentials_required" and err["field"] == "write_api_key"
    assert ctx.settings.current().pce.url == BASE
    ok = _save(client, url=moved, api_key="k2", api_secret="s2", clear_write_key=True)
    assert ok.status_code == 200 and ctx.settings.current().pce.write_api_secret == ""


def test_events_timeout_is_edited_on_the_pce_page(client, ctx):
    """Spec §6.5 管理 lists the events timeout; 5.x/v6 kept it in the file only (parity 2026-11-06)."""
    login(client)
    assert client.get("/api/system/pce", environ_overrides=LOCAL).get_json()["data"]["events_timeout_seconds"] is None
    r = _save(client, events_timeout_seconds=120)
    assert r.status_code == 200 and r.get_json()["data"]["events_timeout_seconds"] == 120
    assert ctx.settings.current().pce.events_timeout_seconds == 120
    assert _save(client, events_timeout_seconds=None).status_code == 200  # blank: the default again
    assert ctx.settings.current().pce.events_timeout_seconds is None
    r = _save(client, events_timeout_seconds=3)
    assert r.status_code == 400 and r.get_json()["error"]["field"] == "pce.events_timeout_seconds"


# ── the same PCE at a new address (decision D3, parity 2026-11-06) ─────────────

NEW = "https://pce-new.example.com:8443"
WL = "/orgs/1/workloads/0b5f2c1e-1111-4222-8333-444455556666"


def _stored_workload(ctx, href=WL):
    from illumio_ops.store.flowdb import workloads
    row = workloads.WorkloadRow(href=href, hostname="db01", name=None, managed=1, enforcement_mode="visibility_only",
                                visibility_level=None, os_id=None, ven_version=None, ven_href=None, label_set=None,
                                online=1, risk_exposure=None, risk_percent=None, risk_updated_at=None,
                                fetched_at="2026-11-06T00:00:00+00:00")
    with ctx.flows().connect() as conn:
        workloads.replace_inventory(conn, [row])


def _alert_and_schedule(ctx, url):
    from datetime import UTC, datetime

    from illumio_ops.store import rule_schedules
    from tests.web.test_shell_status import _alert
    _alert(ctx, at=datetime.now(UTC), pce_url=url)
    with ctx.db() as conn:
        rule_schedules.create(conn, pce_url=url, org_id="1", href="/orgs/1/sec_policy/active/rule_sets/5",
                              is_ruleset=True, name="rs", ruleset_name="rs", summary="", plan_json="{}", paused=False,
                              pce_status="active", by="t", at=datetime.now(UTC))
        conn.commit()


def _workload_count(ctx):
    with ctx.flows().connect() as conn:
        return conn.execute("SELECT count(*) FROM workloads").fetchone()[0]


def test_a_new_address_of_a_bound_store_asks_what_to_do(client, ctx):
    login(client)
    _save(client)
    _bind(ctx)
    r = _save(client, url=NEW, api_key="k2", api_secret="s2")
    err = r.get_json()["error"]
    assert r.status_code == 409 and err["code"] == "pce_target_needs_choice"
    assert err["params"] == {"old": BASE, "new": NEW, "target": _target(NEW, "1")}
    assert ctx.settings.current().pce.url == BASE and _bound(ctx) is not None


@responses.activate
def test_same_pce_at_a_new_address_keeps_the_data_once_verified(client, ctx):
    responses.add_passthru("http://localhost")
    login(client)
    _save(client)
    _bind(ctx)
    _stored_workload(ctx)
    _alert_and_schedule(ctx, BASE)
    responses.add(responses.GET, f"{NEW}/api/v2{WL}", json={"href": WL, "hostname": "db01"})
    r = _save(client, url=NEW, api_key="k2", api_secret="s2", data_choice="keep")
    assert r.status_code == 200, r.get_json()
    data = r.get_json()["data"]
    assert data["reset"] is None and data["kept_data"] is True
    assert ctx.settings.current().pce.url == NEW
    assert _bound(ctx).pce_url == NEW and _workload_count(ctx) == 1
    from illumio_ops.services import shell
    from illumio_ops.store import rule_schedules
    assert shell.status(ctx).new_alerts == 1  # the alert history follows the PCE
    with ctx.db() as conn:
        assert len(rule_schedules.list_for(conn, pce_url=NEW, org_id="1")) == 1


@responses.activate
def test_another_pce_at_the_new_address_is_refused_and_nothing_changes(client, ctx):
    responses.add_passthru("http://localhost")
    login(client)
    _save(client)
    _bind(ctx)
    _stored_workload(ctx)
    responses.add(responses.GET, f"{NEW}/api/v2{WL}", status=404)
    r = _save(client, url=NEW, api_key="k2", api_secret="s2", data_choice="keep")
    err = r.get_json()["error"]
    assert r.status_code == 409 and err["code"] == "pce_not_the_same"
    assert ctx.settings.current().pce.url == BASE and _bound(ctx).pce_url == BASE and _workload_count(ctx) == 1


def test_keep_with_nothing_to_compare_is_refused(client, ctx):
    login(client)
    _save(client)
    _bind(ctx)
    r = _save(client, url=NEW, api_key="k2", api_secret="s2", data_choice="keep")
    assert r.status_code == 409 and r.get_json()["error"]["code"] == "pce_same_unverifiable"
    assert ctx.settings.current().pce.url == BASE


def test_keep_is_not_offered_for_another_org(client, ctx):
    login(client)
    _save(client)
    _bind(ctx)
    r = _save(client, url=NEW, org_id="2", api_key="k2", api_secret="s2", data_choice="keep")
    assert r.status_code == 400 and r.get_json()["error"]["code"] == "pce_keep_needs_same_org"


def test_clear_choice_clears_as_before(client, ctx):
    login(client)
    _save(client)
    _bind(ctx)
    _stored_workload(ctx)
    r = _save(client, url=NEW, api_key="k2", api_secret="s2", data_choice="clear")
    assert r.status_code == 200 and r.get_json()["data"]["reset"] is not None
    assert _bound(ctx) is None and _workload_count(ctx) == 0


@responses.activate
def test_a_new_address_that_refuses_the_key_cannot_be_verified(client, ctx):
    responses.add_passthru("http://localhost")
    login(client)
    _save(client)
    _bind(ctx)
    _stored_workload(ctx)
    responses.add(responses.GET, f"{NEW}/api/v2{WL}", status=401)
    r = _save(client, url=NEW, api_key="k2", api_secret="s2", data_choice="keep")
    err = r.get_json()["error"]
    assert r.status_code == 409 and err["code"] == "pce_same_unverifiable" and err["params"] == {"reason": "HTTP 401"}
    assert ctx.settings.current().pce.url == BASE


def test_keep_for_an_unbound_store_at_a_new_address_is_not_called_another_org(client, ctx):
    login(client)
    _save(client)  # nothing collected: no choice is asked, the address simply changes
    r = _save(client, url=NEW, api_key="k2", api_secret="s2", data_choice="keep")
    assert r.status_code == 200 and ctx.settings.current().pce.url == NEW


# ── what was confirmed is what is saved (6.31.0 review A01, A02) ─────────────

def test_another_org_of_a_bound_store_is_asked_before_anything_is_cleared(client, ctx):
    login(client)
    _save(client)
    _bind(ctx)
    _stored_workload(ctx)
    r = _save(client, org_id="2")
    err = r.get_json()["error"]
    assert r.status_code == 409 and err["code"] == "pce_other_org_needs_clear" and err["field"] == "org_id"
    assert err["params"]["old_org"] == "1" and err["params"]["new_org"] == "2"
    assert ctx.settings.current().pce.org_id == "1" and _bound(ctx) is not None and _workload_count(ctx) == 1


def test_another_org_of_a_store_never_bound_is_saved_without_asking(client, ctx):
    login(client)
    _save(client)
    assert _save(client, org_id="2").status_code == 200 and ctx.settings.current().pce.org_id == "2"


def test_a_clear_confirmed_for_one_address_is_asked_again_for_another(client, ctx):
    login(client)
    _save(client)
    _bind(ctx)
    _stored_workload(ctx)
    other = "https://third.example.com:8443"
    r = _save(client, url=other, api_key="k2", api_secret="s2", data_choice="clear", data_choice_target=_target(NEW, "1"))
    err = r.get_json()["error"]
    assert r.status_code == 409 and err["code"] == "pce_target_needs_choice"
    assert err["params"]["new"] == other and err["params"]["target"] == _target(other, "1")
    assert ctx.settings.current().pce.url == BASE and _workload_count(ctx) == 1


def test_a_clear_confirmed_for_one_org_is_asked_again_for_another(client, ctx):
    login(client)
    _save(client)
    _bind(ctx)
    r = _save(client, org_id="3", data_choice="clear", data_choice_target=_target(BASE, "2"))
    assert r.status_code == 409 and r.get_json()["error"]["params"]["new_org"] == "3"
    assert ctx.settings.current().pce.org_id == "1" and _bound(ctx) is not None
