"""The alerts home page's data (UI redesign spec §4.1, §5.1): categories, unprocessed alerts, the count strip, the
detail's timeline, what the vendor's tools cannot show, and who can be quarantined."""
import json
from datetime import UTC, datetime, timedelta

from illumio_ops.domain.alert_devices import Device
from illumio_ops.domain.alerting import Confidence, Trigger
from illumio_ops.domain.values import AlertRuleType, Severity
from illumio_ops.services.alerts import views
from illumio_ops.services.alerts.views import AlertQuery
from illumio_ops.store import alerts as store
from illumio_ops.store.flowdb import analysis, workloads
from illumio_ops.store.flowdb.analysis import DetectionWrite
from tests.services.collect.conftest import configured_ctx

NOW = datetime.now(UTC).replace(microsecond=0)
WEB = "/orgs/1/workloads/web"
IDLE = "/orgs/1/workloads/idle"
GONE = "/orgs/1/workloads/gone"


def _wl(href, hostname, mode):
    return workloads.WorkloadRow(
        href=href, hostname=hostname, name=None, managed=1, enforcement_mode=mode, visibility_level=None, os_id=None,
        ven_version=None, ven_href=None, label_set=None, online=1, risk_exposure=None, risk_percent=None,
        risk_updated_at=None, fetched_at="x")


def _ctx(tmp_path):
    c = configured_ctx(tmp_path, mode="full")
    c.settings.update(c.settings.current().revision, lambda d: d["display"].update(language="en"))
    with c.flows().connect() as conn:
        workloads.replace_inventory(conn, [_wl(WEB, "web-01", "selective"), _wl(IDLE, "idle-01", "idle")])
        conn.commit()
    return c


def _detection(ctx, subject, detector="fanout", *, summary=None, first=NOW - timedelta(minutes=30)) -> int:
    with ctx.flows().connect() as conn:
        analysis.upsert_detections(conn, [DetectionWrite(
            detector=detector, fingerprint=f"{detector}|{subject}", subject_key=subject, severity="high",
            first_seen=first, last_seen=first + timedelta(minutes=20), critical_asset=False,
            summary_json=json.dumps(summary or {"targets": 12, "window_minutes": 60}), segment_json="{}",
            confidence_json="{}")], dedup={detector: timedelta(hours=1)}, late=False, at=NOW)
        conn.commit()
        return int(conn.execute("SELECT id FROM detections WHERE fingerprint = ?",
                                (f"{detector}|{subject}",)).fetchone()[0])


def _alert(ctx, *, rule_type=AlertRuleType.SYSTEM, severity=Severity.HIGH, at=None, grouped=None, params=None,
           facts=None, subject="disk_low", message_key="alert_system_disk_low"):
    at = at or NOW
    t = Trigger(rule_id="r" * 32, rule_type=rule_type, subject_key=subject, severity=severity, first_seen=at,
                last_seen=at, late=False, message_key=message_key,
                params=params or {"free": "1 GB", "warn": "10 GB"}, facts=facts or {}, evidence=None,
                confidence=Confidence(), grouped_annotation=grouped)
    pce = ctx.settings.current().pce
    with ctx.db() as conn:
        return store.insert_alert(conn, pce_url=pce.url, org_id=pce.org_id, rule_name="", pack_key=None, trigger=t,
                                  at=at, channels=[], hold=None)


def _with_host(ctx, alert_id, key=WEB, role="subject"):
    with ctx.db() as conn:
        store._write_devices(conn, alert_id, [Device(key, role)])


def test_grouped_alerts_merge_same_rule_host_and_display_hour(tmp_path):
    ctx = _ctx(tmp_path)
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["display"].update(timezone="Asia/Taipei"))
    at = datetime(2026, 1, 10, 0, 10, tzinfo=UTC)
    older = _alert(ctx, severity=Severity.LOW, at=at)
    newest = _alert(ctx, severity=Severity.CRITICAL, at=at + timedelta(minutes=35))
    _with_host(ctx, older)
    _with_host(ctx, newest)

    got = views.list_alerts(ctx, AlertQuery(group=True, days=3650), now=at + timedelta(days=1))
    assert got.total == 1
    [item] = got.items
    assert item.id == newest and item.group_size == 2
    assert item.group_ids == [newest, older] and not item.group_ids_truncated
    assert item.severity is Severity.CRITICAL
    assert [member.id for member in item.group_members] == [newest, older]


def test_grouping_uses_display_zone_hour_boundary(tmp_path):
    ctx = _ctx(tmp_path)
    # 15:30 and 16:30 UTC are 23:30 and 00:30 in Taipei: the display clock crossed an hour and date boundary.
    first_at = datetime(2026, 1, 10, 15, 30, tzinfo=UTC)
    first = _alert(ctx, at=first_at)
    second = _alert(ctx, at=first_at + timedelta(hours=1))
    _with_host(ctx, first)
    _with_host(ctx, second)
    taipei = views.list_alerts(ctx, AlertQuery(group=True, days=3650), now=first_at + timedelta(days=1))
    assert taipei.total == 2
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["display"].update(timezone="UTC"))
    utc = views.list_alerts(ctx, AlertQuery(group=True, days=3650), now=first_at + timedelta(days=1))
    assert utc.total == 2


def test_grouping_converts_each_alert_through_dst_fallback(tmp_path):
    ctx = _ctx(tmp_path)
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["display"].update(timezone="America/New_York"))
    # These are distinct UTC hours but both display as 01:30, on either side of the fall-back transition.
    at = datetime(2026, 11, 1, 5, 30, tzinfo=UTC)
    first = _alert(ctx, at=at)
    second = _alert(ctx, at=at + timedelta(hours=1))
    _with_host(ctx, first)
    _with_host(ctx, second)
    got = views.list_alerts(ctx, AlertQuery(group=True, days=3650), now=at + timedelta(days=1))
    assert got.total == 1 and got.items[0].group_ids == [second, first]


def test_by_host_counts_every_alert_once_and_puts_the_most_severe_first(tmp_path):
    ctx = _ctx(tmp_path)
    at = datetime(2026, 1, 10, 1, 0, tzinfo=UTC)
    now = at + timedelta(days=1)
    db = "/orgs/1/workloads/db"
    for i in range(3):
        _with_host(ctx, _alert(ctx, severity=Severity.MEDIUM, at=at + timedelta(minutes=i)), role="source")
    _with_host(ctx, _alert(ctx, severity=Severity.HIGH, at=at), key=db)
    both = _alert(ctx, severity=Severity.LOW, at=at)  # its source is one host, what it is about another
    _with_host(ctx, both, role="source")
    _with_host(ctx, both, key=db)
    _alert(ctx, severity=Severity.CRITICAL, at=at)
    _with_host(ctx, _alert(ctx, severity=Severity.LOW, at=at), key="ip:10.0.0.5", role="destination")  # data staging

    got = views.list_hosts(ctx, AlertQuery(days=3650, new_after=at + timedelta(minutes=1)), now=now)
    assert [(r.key, r.severity, r.total, r.new) for r in got.items] == [
        (None, Severity.CRITICAL, 1, 0), (db, Severity.HIGH, 2, 0), (WEB, Severity.MEDIUM, 3, 1),
        ("ip:10.0.0.5", Severity.LOW, 1, 0)]
    assert got.items[1].levels == {Severity.HIGH: 1, Severity.LOW: 1}
    assert got.total == 4 and got.alerts_total == 7 == sum(r.total for r in got.items)
    for r in got.items:  # picking a row lists exactly the alerts it counts
        for group in (True, False):
            q = AlertQuery(days=3650, group=group, main_host=r.key or store.NO_HOST)
            assert views.list_alerts(ctx, q, now=now).alerts_total == r.total
    listed = views.list_alerts(ctx, AlertQuery(days=3650, new_after=at + timedelta(minutes=1)), now=now)
    assert (got.counts, got.new, got.new_matching) == (listed.counts, listed.new, listed.new_matching)
    # the same moment written in another zone finds the same alerts
    taipei = datetime.fromisoformat("2026-01-10T09:01:00+08:00")
    only_new = AlertQuery(days=3650, new_after=taipei, only_new=True)
    assert [(r.key, r.total) for r in views.list_hosts(ctx, only_new, now=now).items] == [(WEB, 1)]
    assert views.list_alerts(ctx, only_new, now=now).alerts_total == 1
    high = views.list_hosts(ctx, AlertQuery(days=3650, severity=Severity.HIGH), now=now)
    assert [(r.key, r.total) for r in high.items] == [(db, 1)]


def test_no_host_alerts_never_merge(tmp_path):
    ctx = _ctx(tmp_path)
    at = datetime(2026, 1, 10, 1, 0, tzinfo=UTC)
    _alert(ctx, at=at)
    _alert(ctx, at=at + timedelta(minutes=2))
    assert views.list_alerts(ctx, AlertQuery(group=True, days=3650), now=at + timedelta(days=1)).total == 2


def test_group_paging_counts_groups(tmp_path):
    ctx = _ctx(tmp_path)
    at = datetime(2026, 1, 10, 1, 0, tzinfo=UTC)
    for hour in range(51):
        alert_id = _alert(ctx, at=at - timedelta(hours=hour))
        _with_host(ctx, alert_id, key=f"host:{hour}")
    first = views.list_alerts(ctx, AlertQuery(group=True, days=3650, page=1), now=at + timedelta(days=1))
    second = views.list_alerts(ctx, AlertQuery(group=True, days=3650, page=2), now=at + timedelta(days=1))
    assert first.total == 51 and len(first.items) == 50 and len(second.items) == 1


def test_severity_filter_is_applied_before_grouping_and_counts_stay_period_totals(tmp_path):
    ctx = _ctx(tmp_path)
    at = datetime(2026, 1, 10, 1, 0, tzinfo=UTC)
    low = _alert(ctx, severity=Severity.LOW, at=at)
    high = _alert(ctx, severity=Severity.HIGH, at=at + timedelta(minutes=10))
    _with_host(ctx, low)
    _with_host(ctx, high)
    all_alerts = views.list_alerts(ctx, AlertQuery(group=True, days=3650), now=at + timedelta(days=1))
    filtered = views.list_alerts(ctx, AlertQuery(group=True, days=3650, severity=Severity.HIGH),
                                 now=at + timedelta(days=1))
    assert all_alerts.total == 1 and all_alerts.items[0].group_size == 2
    assert filtered.total == 1 and filtered.items[0].group_size == 1 and filtered.items[0].id == high
    assert filtered.counts == all_alerts.counts


def test_group_false_preserves_alert_rows(tmp_path):
    ctx = _ctx(tmp_path)
    at = datetime(2026, 1, 10, 1, 0, tzinfo=UTC)
    first = _alert(ctx, at=at)
    second = _alert(ctx, at=at + timedelta(minutes=2))
    _with_host(ctx, first)
    _with_host(ctx, second)
    got = views.list_alerts(ctx, AlertQuery(days=3650), now=at + timedelta(days=1))
    assert got.total == 2 and [item.id for item in got.items] == [second, first]
    assert all(item.group_size == 1 and item.group_ids == [item.id] for item in got.items)


def _lateral(ctx, detector, *, det_id=None, summary=None, at=None):
    params = {**(summary or {}), "detector": detector, "host": "web-01"}
    subject = f"{detector}|x"
    if det_id:
        with ctx.flows().connect() as conn:
            subject = conn.execute("SELECT fingerprint FROM detections WHERE id = ?", (det_id,)).fetchone()[0]
    return _alert(ctx, rule_type=AlertRuleType.LATERAL, params=params, at=at,
                  facts={"detection_id": det_id} if det_id else {}, subject=subject)


def test_filter_by_category(tmp_path):
    ctx = _ctx(tmp_path)
    _lateral(ctx, "fanout")
    anomaly = _lateral(ctx, "direction_reversal")
    _alert(ctx)
    got = views.list_alerts(ctx, AlertQuery(category="anomaly"), now=NOW)
    assert [i.id for i in got.items] == [anomaly] and got.items[0].category == "anomaly"
    assert views.list_alerts(ctx, AlertQuery(category="lateral"), now=NOW).total == 1
    assert views.list_alerts(ctx, AlertQuery(category="system"), now=NOW).total == 1


def test_unprocessed_filter_excludes_grouped(tmp_path):
    ctx = _ctx(tmp_path)
    open_ = _alert(ctx)
    _alert(ctx, grouped=3)
    got = views.list_alerts(ctx, AlertQuery(unprocessed=True), now=NOW)
    assert [i.id for i in got.items] == [open_]


def test_counts_ignore_category_and_severity_filters(tmp_path):
    ctx = _ctx(tmp_path)
    _alert(ctx, severity=Severity.CRITICAL)
    _alert(ctx, severity=Severity.HIGH)
    _alert(ctx, severity=Severity.MEDIUM, grouped=1)
    _alert(ctx, severity=Severity.LOW, at=NOW - timedelta(days=9))  # outside the 7 days
    c = views.list_alerts(ctx, AlertQuery(category="event", severity=Severity.HIGH), now=NOW).counts
    assert (c.critical, c.high, c.medium, c.low, c.grouped) == (1, 1, 1, 0, 1)


def test_ends_from_params(tmp_path):
    ctx = _ctx(tmp_path)
    _lateral(ctx, "data_staging", summary={"sources": 6, "target": "file-03"})
    [item] = views.list_alerts(ctx, AlertQuery(), now=NOW).items
    assert (item.src, item.dst) == ("web-01", "file-03")


def test_detail_timeline_orders_by_time(tmp_path):
    ctx = _ctx(tmp_path)
    earlier = _detection(ctx, WEB, "blocked_surge", first=NOW - timedelta(hours=3))
    det = _detection(ctx, WEB, "fanout", first=NOW - timedelta(minutes=30))
    assert earlier != det
    alert = _lateral(ctx, "fanout", det_id=det, at=NOW)
    d = views.alert_detail(ctx, alert)
    assert d is not None
    kinds = [e.kind for e in d.timeline]
    assert kinds == ["detection", "detection", "alert"]
    assert [e.at for e in d.timeline] == sorted(e.at for e in d.timeline)
    assert "Blocked" in d.timeline[0].text or "blocked" in d.timeline[0].text.lower()


def test_timeline_says_a_repeated_thing_once(tmp_path):
    """Sixteen of one detection filled the timeline of one .106 alert and hid the rest."""
    ctx = _ctx(tmp_path)
    for h in (9, 6, 2):
        _detection(ctx, WEB, "blocked_surge", first=NOW - timedelta(hours=h))
    alert = _lateral(ctx, "fanout", det_id=_detection(ctx, WEB, "fanout", first=NOW - timedelta(hours=3)), at=NOW)
    d = views.alert_detail(ctx, alert)
    assert d is not None
    assert [(e.kind, e.count) for e in d.timeline] == [("detection", 3), ("detection", 1), ("alert", 1)]
    assert (d.timeline[0].at, d.timeline[0].until) == (NOW - timedelta(hours=9), NOW - timedelta(hours=2))
    assert d.timeline[1].until is None


def test_detail_beyond_vendor_from_detection_summary(tmp_path):
    ctx = _ctx(tmp_path)
    alert = _lateral(ctx, "peer_deviation",
                     summary={"group": "app=pay", "group_size": 12, "starters": 1, "process": "psexesvc.exe"})
    d = views.alert_detail(ctx, alert)
    assert d is not None and len(d.beyond_vendor) == 2
    assert "app=pay" in d.beyond_vendor[0] and "psexesvc.exe" in d.beyond_vendor[1]
    assert all("{" not in s for s in d.beyond_vendor)
    plain = views.alert_detail(ctx, _alert(ctx))
    assert plain is not None and plain.beyond_vendor == []


def test_detail_quarantine_eligibility(tmp_path):
    ctx = _ctx(tmp_path)
    managed = views.alert_detail(ctx, _lateral(ctx, "fanout", det_id=_detection(ctx, WEB)))
    assert managed is not None and managed.quarantine.eligible and managed.quarantine.key == WEB
    idle = views.alert_detail(ctx, _lateral(ctx, "new_process", det_id=_detection(ctx, IDLE, "new_process")))
    assert idle is not None and idle.quarantine.eligible and idle.quarantine.no_enforcement
    unmanaged = views.alert_detail(ctx, _lateral(ctx, "cross_env", det_id=_detection(ctx, "ip:10.0.0.9", "cross_env")))
    assert unmanaged is not None and not unmanaged.quarantine.eligible
    assert unmanaged.quarantine.reason == "unmanaged"
    gone = views.alert_detail(ctx, _lateral(ctx, "pivot_chain", det_id=_detection(ctx, GONE, "pivot_chain")))
    assert gone is not None and gone.quarantine.reason == "not_in_inventory"
    account = views.alert_detail(ctx, _lateral(ctx, "account_fanout",
                                               det_id=_detection(ctx, "CORP\\svc", "account_fanout")))
    assert account is not None and account.quarantine.reason == "no_subject"
    system = views.alert_detail(ctx, _alert(ctx))
    assert system is not None and system.quarantine.reason == "no_subject" and not system.quarantine.eligible


def test_language_follows_settings(tmp_path):
    ctx = _ctx(tmp_path)
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["display"].update(language="zh_TW"))
    d = views.alert_detail(ctx, _lateral(ctx, "new_process", summary={"process": "x.exe"}))
    assert d is not None and d.beyond_vendor and "x.exe" in d.beyond_vendor[0]


# ── review fixes (Codex, plan A final review) ───────────────────────────────

def test_detail_ignores_a_reused_detection_id(tmp_path):
    """The flow store rebuilt after a PCE switch reuses detection ids: an old alert must not adopt another host's."""
    ctx = _ctx(tmp_path)
    other = _detection(ctx, IDLE, "fanout")
    alert = _alert(ctx, rule_type=AlertRuleType.LATERAL, params={"detector": "fanout", "host": "web-01"},
                   facts={"detection_id": other}, subject=f"fanout|{WEB}")  # the alert was about web, not idle
    d = views.alert_detail(ctx, alert)
    assert d is not None and d.quarantine.reason == "no_subject" and [e.kind for e in d.timeline] == ["alert"]


def test_timeline_finds_events_through_the_ven(tmp_path):
    from illumio_ops.domain.events import normalize_event
    from illumio_ops.domain.values import DataOrigin
    from illumio_ops.store.flowdb.events import upsert_events
    ctx = _ctx(tmp_path)
    with ctx.flows().connect() as conn:
        rows = [w for w in workloads.all_workloads(conn)]
        workloads.replace_inventory(conn, [r if r.href != WEB else r.__class__(**{**r.__dict__, "ven_href": "/orgs/1/vens/v1"})
                                           for r in rows])
        upsert_events(conn, [normalize_event({
            "href": "/orgs/1/events/t1", "event_type": "agent.tampering", "status": "success", "severity": "warning",
            "timestamp": (NOW - timedelta(minutes=40)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "created_by": {"ven": {"href": "/orgs/1/vens/v1", "hostname": "web-01"}},
            "resource_changes": [], "notifications": []})], origin=DataOrigin.INGEST, now=NOW)
        conn.commit()
    det = _detection(ctx, WEB, "fanout")
    d = views.alert_detail(ctx, _lateral(ctx, "fanout", det_id=det, at=NOW))
    assert d is not None and "event" in [e.kind for e in d.timeline]


def test_hrefs_in_alert_params_are_shown_as_names(tmp_path):
    """Acceptance on .106: a host the evaluation had no name for was written into the alert as its href."""
    ctx = _ctx(tmp_path)
    alert = _alert(ctx, rule_type=AlertRuleType.LATERAL, subject="new_pair_port|x",
                   message_key="focus_title_new_pair_port", params={"detector": "new_pair_port", "host": WEB, "target": IDLE, "port": 445, "proto": 6})
    [item] = views.list_alerts(ctx, AlertQuery(), now=NOW).items
    assert (item.src, item.dst) == ("web-01", "idle-01")
    d = views.alert_detail(ctx, alert)
    assert d is not None and "/orgs/" not in d.summary and "/orgs/" not in item.summary


# ── the timeline's words, and the search (6.30.0) ────────────────────────────────────────────────────────────

def test_the_timeline_says_when_the_connections_began_and_when_the_last_of_them_was(tmp_path):
    """The start alone, called "Detection", read as an alert that came 69 minutes late."""
    ctx = _ctx(tmp_path)
    det = _detection(ctx, WEB, "fanout", first=NOW - timedelta(minutes=69))
    alert = _lateral(ctx, "fanout", det_id=det, at=NOW)
    with ctx.db() as conn:
        conn.execute("UPDATE alerts SET first_seen = ?, last_seen = ? WHERE id = ?",
                     ((NOW - timedelta(minutes=69)).isoformat(), (NOW - timedelta(minutes=7)).isoformat(), alert))
        conn.commit()
    d = views.alert_detail(ctx, alert)
    assert d is not None  # one line each, in order
    assert [(e.at, e.text.split(":")[0]) for e in d.timeline] == [
        (NOW - timedelta(minutes=69), "The traffic behind this alert begins"), (NOW - timedelta(minutes=7), "The traffic behind this alert ends"),
        (NOW, "Alert")]


def test_an_earlier_detection_of_the_same_kind_is_not_the_alerts_first_connection(tmp_path):
    ctx = _ctx(tmp_path)
    _detection(ctx, WEB, "fanout", first=NOW - timedelta(hours=20))
    _detection(ctx, WEB, "fanout", first=NOW - timedelta(minutes=30))
    with ctx.flows().connect() as conn:
        det = conn.execute("SELECT MAX(id) FROM detections").fetchone()[0]
    alert = _lateral(ctx, "fanout", det_id=det, at=NOW)
    with ctx.db() as conn:
        conn.execute("UPDATE alerts SET first_seen = ? WHERE id = ?", ((NOW - timedelta(minutes=30)).isoformat(), alert))
        conn.commit()
    d = views.alert_detail(ctx, alert)
    assert d is not None
    assert [(e.at, e.text.split(":")[0]) for e in d.timeline][:2] == [
        (NOW - timedelta(hours=20), "Also detected on the same host or account"),
        (NOW - timedelta(minutes=30), "The traffic behind this alert begins")]


def test_the_search_finds_what_a_row_shows(tmp_path):
    ctx = _ctx(tmp_path)
    acct = _lateral(ctx, "account_fanout", summary={"account": "CORP\\svc_app", "targets": 10, "port": 445})
    program = _lateral(ctx, "suspicious_tool", summary={"process": "psexesvc.exe", "note": "/orgs/1/workloads/psx-9"})
    hosted = _alert(ctx)
    _with_host(ctx, hosted, IDLE)
    addressed = _alert(ctx)
    _with_host(ctx, addressed, "ip:10.20.30.40")
    ruled = _alert(ctx)
    named = _alert(ctx)
    with ctx.db() as conn:
        conn.execute("UPDATE alerts SET pack_key = 'rule_system_disk_low' WHERE id = ?", (ruled,))
        conn.execute("UPDATE alerts SET rule_name = '夜間 RDP' WHERE id = ?", (named,))
        conn.commit()

    def found(text, **kw):
        return sorted(i.id for i in views.list_alerts(ctx, AlertQuery(text=text, **kw), now=NOW).items)
    assert found("SVC_APP") == found("corp\\svc") == found("445") == [acct]
    assert found("psexe") == [program] and found("psx-9") == []  # an href is not shown, so it is not searched
    assert found("idle-0") == [hosted] and found("10.20.30") == [addressed]
    assert found("ip") == [] and found("ip:") == []  # how an address is stored, not what is shown
    assert found("disk space LOW") == [ruled] and found("夜間 rdp") == [named]
    assert found(" ") == sorted([acct, program, hosted, addressed, ruled, named]) and found("%") == []
    got = views.list_alerts(ctx, AlertQuery(text="svc_app", group=True, new_after=NOW - timedelta(days=1)), now=NOW)
    assert (got.total, got.alerts_total, got.new_matching, got.counts.high) == (1, 1, 1, 6)  # the counts are the period's
    hosts = views.list_hosts(ctx, AlertQuery(text="idle-01"), now=NOW)
    assert [(h.key, h.total) for h in hosts.items] == [(IDLE, 1)]
