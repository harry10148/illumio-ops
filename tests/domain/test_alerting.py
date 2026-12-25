"""Pure alert evaluation: thresholds, cooldown, throttle, and what each rule type fires on."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from illumio_ops.domain.alert_devices import Device
from illumio_ops.domain.alerting import (
    ChannelFact,
    DetectionFact,
    EndFact,
    EventFact,
    GapFact,
    IncrementFacts,
    IncrementTopFact,
    JobFact,
    ProbeFact,
    RuleState,
    SiemFact,
    SourceFact,
    SystemFacts,
    evaluate_bandwidth_rule,
    evaluate_event_rule,
    evaluate_lateral_rule,
    evaluate_system,
    evaluate_traffic_rule,
    evaluate_volume_rule,
    gate,
)
from illumio_ops.domain.alertrules import (
    BandwidthRule,
    EventRule,
    LateralRule,
    SystemRule,
    Throttle,
    TrafficRule,
    VolumeRule,
)
from illumio_ops.domain.filter import (
    EndpointFilter,
    FilterSpec,
    FlowCondition,
    LabelCond,
)
from illumio_ops.domain.segment import EventSegment, FlowSegment
from illumio_ops.domain.values import (
    DetectorKind,
    PolicyDecision,
    SegmentView,
    Severity,
    SystemCheck,
)

NOW = datetime(2026, 10, 26, 12, 0, tzinfo=UTC)
BASE = {"id": "b" * 32, "name": "r", "pack_key": None, "enabled": True, "notify": True, "severity": Severity.MEDIUM,
        "cooldown_minutes": 30, "throttle": None}
WINDOW = (NOW - timedelta(minutes=10), NOW)


def event_rule(**kw):
    d = {**BASE, "type": "event", "event_types": ("agent.tampering",), "status": "all", "event_severity": "all",
         "match_fields": {}, "threshold": "immediate", "threshold_count": 1, "window_minutes": 10} | kw
    return EventRule(**d)


def ev(i, *, host="/orgs/1/workloads/w1", minutes_ago=1, severity="warning", event_type="agent.tampering", actor=None):
    at = NOW - timedelta(minutes=minutes_ago)
    return EventFact(href=f"/orgs/1/events/{i}", event_type=event_type, status="success", severity=severity,
                     timestamp=at, host_key=host, hostname="h1" if host else None, actor=actor,
                     raw={"event_type": event_type, "status": "success", "severity": severity})


def inc(**kw):
    d = {"connections": 0, "bytes": None, "bytes_rows": 0, "rows": 0, "new_rows": 0, "max_mbps": None, "top": (),
         "gaps": (), "latency_seconds": 60} | kw
    return IncrementFacts(**d)


# ── gate ──

def test_cooldown_blocks_then_releases():
    r = event_rule(cooldown_minutes=30)
    first = gate(r, None, NOW)
    assert first.allowed and first.state.last_fired_at == NOW
    blocked = gate(r, first.state, NOW + timedelta(minutes=29))
    assert (blocked.allowed, blocked.reason, blocked.next_allowed_at) == (False, "cooldown", NOW + timedelta(minutes=30))
    assert gate(r, first.state, NOW + timedelta(minutes=30)).allowed


def test_zero_cooldown_never_blocks():
    r = event_rule(cooldown_minutes=0)
    s = gate(r, None, NOW).state
    assert gate(r, s, NOW).allowed


def test_throttle_period_longer_than_a_day_is_honoured():
    r = event_rule(cooldown_minutes=0, throttle=Throttle(count=2, period_minutes=3 * 1440))
    s = gate(r, None, NOW).state
    s = gate(r, s, NOW + timedelta(days=1)).state
    later = gate(r, s, NOW + timedelta(days=2))  # 5.x pruned at 24 h and would have let this through
    assert (later.allowed, later.reason) == (False, "throttle")
    assert gate(r, s, NOW + timedelta(days=3, seconds=1)).allowed


def test_throttle_next_allowed_at():
    r = event_rule(cooldown_minutes=0, throttle=Throttle(count=1, period_minutes=15))
    s = gate(r, None, NOW).state
    g = gate(r, s, NOW + timedelta(minutes=5))
    assert g.next_allowed_at == NOW + timedelta(minutes=15) and g.state.recent == (NOW,)


# ── events ──

def test_immediate_groups_by_host():
    r = event_rule(threshold_count=2)
    new = [ev(1), ev(2), ev(3, host="/orgs/1/workloads/w2"), ev(4, event_type="user.login")]
    [t] = evaluate_event_rule(r, new, 0, now=NOW)
    assert t.subject_key == "/orgs/1/workloads/w1" and t.facts["matches"] == 2
    assert isinstance(t.evidence, EventSegment) and t.evidence.filter.host_hrefs == ("/orgs/1/workloads/w1",)
    assert t.evidence.filter.event_types == ("agent.tampering",) and t.evidence.view is SegmentView.DETAIL


def test_immediate_without_host_groups_by_event_type():
    [t] = evaluate_event_rule(event_rule(), [ev(1, host=None)], 0, now=NOW)
    assert t.subject_key == "agent.tampering"


def test_count_needs_window_total_and_a_new_match():
    r = event_rule(threshold="count", threshold_count=5)
    [t] = evaluate_event_rule(r, [ev(1)], 5, now=NOW)
    assert t.subject_key == r.id and t.facts == {"matches": 5, "new_matches": 1, "threshold": 5, "window_minutes": 10}
    assert t.evidence.filter.start == NOW - timedelta(minutes=10) and t.evidence.filter.end == NOW
    assert evaluate_event_rule(r, [ev(1)], 4, now=NOW) == []


def test_count_without_new_match_does_not_fire():
    r = event_rule(threshold="count", threshold_count=5)
    assert evaluate_event_rule(r, [ev(1, event_type="user.login")], 9, now=NOW) == []


def test_severity_from_event_takes_highest():
    [t] = evaluate_event_rule(event_rule(severity=None), [ev(1, severity="info"), ev(2, severity="err")], 0, now=NOW)
    assert t.severity is Severity.HIGH
    [t] = evaluate_event_rule(event_rule(), [ev(1, severity="err")], 0, now=NOW)
    assert t.severity is Severity.MEDIUM  # the rule's own severity wins


def test_old_event_marked_late():
    [t] = evaluate_event_rule(event_rule(), [ev(1, minutes_ago=300)], 0, now=NOW)
    assert t.late
    [t] = evaluate_event_rule(event_rule(), [ev(1, minutes_ago=300), ev(2)], 0, now=NOW)
    assert not t.late


# ── flow rules ──

def traffic_rule(**kw):
    return TrafficRule(**({**BASE, "type": "traffic", "condition": FlowCondition(decisions=(PolicyDecision.BLOCKED,)),
                           "threshold_connections": 25, "window_minutes": 10} | kw))


def test_traffic_fires_on_window_growth_not_cumulative():
    [t] = [evaluate_traffic_rule(traffic_rule(), inc(connections=25, rows=3, new_rows=1), now=NOW, window=WINDOW)]
    assert t is not None and t.subject_key == traffic_rule().id and t.facts["connections"] == 25
    assert isinstance(t.evidence, FlowSegment) and t.evidence.filter == FilterSpec(
        start=WINDOW[0], end=WINDOW[1], decisions=(PolicyDecision.BLOCKED,))
    assert evaluate_traffic_rule(traffic_rule(), inc(connections=24, new_rows=1), now=NOW, window=WINDOW) is None


def test_traffic_needs_new_rows():
    assert evaluate_traffic_rule(traffic_rule(), inc(connections=99, new_rows=0), now=NOW, window=WINDOW) is None


def test_traffic_carries_gaps_in_confidence():
    gaps = ((NOW - timedelta(minutes=5), NOW, "ingest_failed"),)
    t = evaluate_traffic_rule(traffic_rule(), inc(connections=30, new_rows=2, gaps=gaps), now=NOW, window=WINDOW)
    assert t.confidence.incomplete_gaps == gaps and t.confidence.latency_seconds == 60


def test_volume_converts_mib():
    r = VolumeRule(**({**BASE, "type": "volume", "condition": FlowCondition(), "threshold_mb": 2.0,
                       "window_minutes": 60}))
    t = evaluate_volume_rule(r, inc(bytes=2 * 2**20, bytes_rows=1, rows=4, new_rows=1), now=NOW, window=WINDOW)
    assert t is not None and t.facts["mb"] == 2.0 and (t.confidence.covered, t.confidence.total) == (1, 4)
    assert evaluate_volume_rule(r, inc(bytes=2 * 2**20 - 1, bytes_rows=1, new_rows=1), now=NOW, window=WINDOW) is None


def test_bandwidth_reports_lower_bound_flag():
    r = BandwidthRule(**({**BASE, "type": "bandwidth", "condition": FlowCondition(), "threshold_mbps": 10.0,
                          "window_minutes": 60}))
    t = evaluate_bandwidth_rule(r, inc(max_mbps=12.5, bytes=1, bytes_rows=1, rows=1, new_rows=1), now=NOW, window=WINDOW)
    assert t.facts["mbps"] == 12.5 and t.params["lower_bound"] is True
    assert evaluate_bandwidth_rule(r, inc(max_mbps=9.9, bytes_rows=1, new_rows=1), now=NOW, window=WINDOW) is None


def test_no_byte_data_is_not_a_pass():
    r = VolumeRule(**({**BASE, "type": "volume", "condition": FlowCondition(), "threshold_mb": 0.001,
                       "window_minutes": 60}))
    assert evaluate_volume_rule(r, inc(bytes=None, bytes_rows=0, rows=50, new_rows=5), now=NOW, window=WINDOW) is None


# ── lateral ──

def det(**kw):
    seg = FlowSegment(filter=FilterSpec(start=NOW - timedelta(hours=1), end=NOW), view=SegmentView.DETAIL, limit=200)
    d = {"id": 1, "detector": DetectorKind.FANOUT, "fingerprint": "fanout|h1", "subject_key": "/orgs/1/workloads/h1",
         "subject_name": "h1", "severity": Severity.MEDIUM,
         "critical_asset": False, "late": False, "first_seen": NOW - timedelta(hours=1), "last_seen": NOW,
         "summary": {"targets": 12}, "segment": seg, "confidence": {}, "is_new": True, "severity_rose": False, "ends": ()} | kw
    return DetectionFact(**d)


def lateral_rule(**kw):
    return LateralRule(**({**BASE, "severity": None, "type": "lateral", "detectors": (DetectorKind.FANOUT,),
                           "min_severity": Severity.MEDIUM, "critical_assets_only": False, "exclude": None} | kw))


def test_lateral_only_new_or_risen():
    out = evaluate_lateral_rule(lateral_rule(), [det(), det(id=2, fingerprint="fanout|h2", is_new=False),
                                                 det(id=3, fingerprint="fanout|h3", is_new=False, severity_rose=True,
                                                     severity=Severity.HIGH)])
    assert [t.subject_key for t in out] == ["fanout|h1", "fanout|h3"]
    assert out[1].severity is Severity.HIGH  # severity None: as the detection
    assert out[0].message_key == "focus_title_fanout" and out[0].params["host"] == "h1" and out[0].params["targets"] == 12


def test_lateral_min_severity_and_critical_only():
    assert evaluate_lateral_rule(lateral_rule(min_severity=Severity.HIGH), [det()]) == []
    assert evaluate_lateral_rule(lateral_rule(critical_assets_only=True), [det()]) == []
    assert len(evaluate_lateral_rule(lateral_rule(critical_assets_only=True), [det(critical_asset=True)])) == 1
    assert evaluate_lateral_rule(lateral_rule(), [det(detector=DetectorKind.CROSS_ENV)]) == []
    [t] = evaluate_lateral_rule(lateral_rule(), [det(late=True)])
    assert t.late


# ── exclusion (user 2026-10-31: 「排除針對告警就好」; labels, Workloads, addresses, public) ──

def end(role, key, ip, labels=None):
    return EndFact(role=role, href=None if key.startswith("ip:") else key, ip=ip, labels=labels or {})


SCAN = (end("s", "ip:66.132.186.241", "66.132.186.241"), end("t", "ip:114.35.37.162", "114.35.37.162"))
EGRESS = (end("s", "/w/a", "10.0.0.1"), end("t", "ip:20.27.177.113", "20.27.177.113"))
MIXED = (end("s", "/w/a", "10.0.0.1"), end("t", "ip:8.8.8.8", "8.8.8.8"), end("t", "/w/b", "10.0.0.2", {"role": "db"}))
PUBLIC = EndpointFilter(public=True)


def test_exclusion_leaves_out_a_matching_source():
    assert evaluate_lateral_rule(lateral_rule(exclude=PUBLIC), [det(ends=SCAN)]) == []


def test_exclusion_leaves_out_a_detection_whose_every_target_matches():
    assert evaluate_lateral_rule(lateral_rule(exclude=PUBLIC), [det(ends=EGRESS)]) == []


def test_exclusion_keeps_a_detection_with_a_target_left():
    assert len(evaluate_lateral_rule(lateral_rule(exclude=PUBLIC), [det(ends=MIXED)])) == 1


def test_exclusion_by_label_address_and_workload():
    by_label = EndpointFilter(labels=(LabelCond(key="role", values=("db",)),))
    assert len(evaluate_lateral_rule(lateral_rule(exclude=by_label), [det(ends=MIXED)])) == 1  # 8.8.8.8 is left
    both = EndpointFilter(labels=(LabelCond(key="role", values=("db",)),), ips=("8.8.0.0/16",))
    assert evaluate_lateral_rule(lateral_rule(exclude=both), [det(ends=MIXED)]) == []
    assert evaluate_lateral_rule(lateral_rule(exclude=EndpointFilter(hrefs=("/w/a",))), [det(ends=MIXED)]) == []


def test_a_detection_with_several_sources_is_left_out_only_when_every_source_matches():
    # security review 2026-10-31: one stray public source of an account's fan-out must not silence the rest
    account = (end("s", "ip:8.8.8.8", "8.8.8.8"), end("s", "/w/a", "10.0.0.1"), end("t", "/w/b", "10.0.0.2"))
    assert len(evaluate_lateral_rule(lateral_rule(exclude=PUBLIC), [det(ends=account)])) == 1
    both = (end("s", "ip:8.8.8.8", "8.8.8.8"), end("s", "ip:1.1.1.1", "1.1.1.1"), end("t", "/w/b", "10.0.0.2"))
    assert evaluate_lateral_rule(lateral_rule(exclude=PUBLIC), [det(ends=both)]) == []


def test_exclusion_by_ip_list():
    ipl = EndpointFilter(ip_lists=("/l/9",))
    assert evaluate_lateral_rule(lateral_rule(exclude=ipl), [det(ends=EGRESS)], ip_lists={"/l/9": ("20.27.0.0/16",)}) == []
    assert len(evaluate_lateral_rule(lateral_rule(exclude=ipl), [det(ends=EGRESS)], ip_lists={})) == 1


def test_without_exclusion_or_without_ends_nothing_is_left_out():
    assert len(evaluate_lateral_rule(lateral_rule(), [det(ends=SCAN)])) == 1
    # stored before detections kept their ends: what they were about is unknown, so the rule cannot leave it out
    assert len(evaluate_lateral_rule(lateral_rule(exclude=PUBLIC), [det(ends=None)])) == 1


# ── system ──

def system_rule(check):
    return SystemRule(**({**BASE, "type": "system", "check": check}))


def facts(**kw):
    d = {"probe": None, "sources": (), "new_gaps": (), "jobs": (), "disk_free_bytes": None, "disk_warn_bytes": None} | kw
    return SystemFacts(**d)


def test_collection_failing_at_three():
    f = facts(sources=(SourceFact("traffic", 3, "timeout", NOW), SourceFact("events", 2, "x", NOW)))
    [t] = evaluate_system(system_rule(SystemCheck.COLLECTION_FAILING), f, now=NOW)
    assert t.subject_key == "collection_failing:traffic" and t.facts["failures"] == 3 and t.evidence is None


def test_data_loss_per_new_gap():
    g = (GapFact(7, "traffic", "truncated", NOW - timedelta(hours=1), NOW), GapFact(8, "events", "failed", NOW, NOW))
    out = evaluate_system(system_rule(SystemCheck.DATA_LOSS), facts(new_gaps=g), now=NOW)
    assert [t.subject_key for t in out] == ["data_loss:traffic:truncated", "data_loss:events:failed"]


def test_job_failing_at_three():
    jobs = (JobFact("collect_traffic", 3, "boom"), JobFact("pce_probe", 1, None))
    [t] = evaluate_system(system_rule(SystemCheck.JOB_FAILING), facts(jobs=jobs), now=NOW)
    assert t.subject_key == "job_failing:collect_traffic"


def test_disk_low():
    assert evaluate_system(system_rule(SystemCheck.DISK_LOW), facts(disk_free_bytes=5, disk_warn_bytes=10), now=NOW)
    assert not evaluate_system(system_rule(SystemCheck.DISK_LOW), facts(disk_free_bytes=10, disk_warn_bytes=10), now=NOW)


def test_pce_health_waits_for_a_second_failed_check_and_says_why():
    # lab 2026-11-08: the PCE reported critical for under two minutes, 2-3 times a day; each one was a HIGH alert
    rule = system_rule(SystemCheck.PCE_HEALTH)
    once = ProbeFact(NOW, ("health",), consecutive=1, category="critical", detail_key="probe_health_bad",
                     http_status=200, notes=("database_monitor is down",))
    assert not evaluate_system(rule, facts(probe=once), now=NOW)
    [t] = evaluate_system(rule, facts(probe=replace(once, consecutive=2)), now=NOW)
    assert t.params == {"failures": ["health"], "checked_at": NOW.isoformat(), "consecutive": 2,
                        "category": "critical", "detail_key": "probe_health_bad", "http_status": 200,
                        "notes": ["database_monitor is down"]}
    assert not evaluate_system(rule, facts(probe=ProbeFact(NOW, (), consecutive=0)), now=NOW)


def test_rule_state_is_hashable_value():
    assert RuleState(None, ()) == RuleState(None, ())


def test_event_without_host_names_its_actor_not_a_host():
    # NFR acceptance: a user's label change read "label.delete on <the user's email>".
    r = event_rule(event_types=("label.create",))
    [t] = evaluate_event_rule(r, [ev(1, host=None, event_type="label.create", actor="admin@example.com")], 0, now=NOW)
    assert t.message_key == "alert_event_immediate_actor"
    assert (t.params["hosts"], t.params["actors"]) == ([], ["admin@example.com"])
    [t] = evaluate_event_rule(r, [ev(2, host=None, event_type="label.create")], 0, now=NOW)
    assert t.message_key == "alert_event_immediate_none"
    [t] = evaluate_event_rule(event_rule(), [ev(3)], 0, now=NOW)
    assert t.message_key == "alert_event_immediate" and t.params["hosts"] == ["h1"]


def test_disk_low_summary_names_the_space():
    """The message asks for {free} and {warn}: the trigger must carry them, readable (review: shown raw)."""
    from illumio_ops.services.alerts.messages import AlertView, summary
    t = evaluate_system(system_rule(SystemCheck.DISK_LOW),
                        facts(disk_free_bytes=3 * 1024 ** 3, disk_warn_bytes=10 * 1024 ** 3), now=NOW)[0]
    assert t.facts == {"free_bytes": 3 * 1024 ** 3, "warn_bytes": 10 * 1024 ** 3}
    v = AlertView(**{f: None for f in AlertView.__dataclass_fields__} | {
        "message_key": t.message_key, "params": t.params, "facts": t.facts})
    from illumio_ops.domain.values import Language
    text = summary(v, Language.EN)
    assert "{" not in text and "3.0 GB" in text and "10.0 GB" in text


def test_data_loss_summary_says_when_in_the_readers_time():
    """It printed the stored codes and UTC times: 從 2026-12-18T02:29:56+00:00 … 的資料缺漏（failed）."""
    from dataclasses import replace
    from zoneinfo import ZoneInfo

    from illumio_ops.domain.values import Language
    from illumio_ops.services.alerts.messages import AlertView, summary
    v = AlertView(**{f: None for f in AlertView.__dataclass_fields__} | {
        "message_key": "alert_system_data_loss", "facts": {},
        "params": {"source": "events", "kind": "failed", "start": "2026-12-18T02:29:56+00:00",
                   "end": "2026-12-18T02:39:56+00:00"}})
    assert summary(v, Language.ZH_TW, (ZoneInfo("Asia/Taipei"), "Asia/Taipei")) == \
        "事件 從 2026-12-18 10:29 到 2026-12-18 10:39 Asia/Taipei 的資料缺漏（收集失敗）"
    assert "2026-12-18 02:29" in summary(v, Language.EN) and "02:39 UTC" in summary(v, Language.EN)  # no zone given
    back = replace(v, params={**v.params, "start": "2026-11-01T05:55:00+00:00", "end": "2026-11-01T06:05:00+00:00"})
    said = summary(back, Language.EN, (ZoneInfo("America/New_York"), "America/New_York"))
    assert "01:55 -0400" in said and "01:05 -0500" in said  # the clock went back in between


# ── the hosts an alert is about (purpose-led UI spec §8) ──

def test_an_event_alert_about_one_host_names_it():
    [t] = evaluate_event_rule(event_rule(), [ev(1)], 0, now=NOW)
    assert t.devices == (Device("/orgs/1/workloads/w1", "subject"),) and t.devices_more == 0


def test_a_count_threshold_alert_names_the_hosts_of_the_events_that_fired_it():
    r = event_rule(threshold="count", threshold_count=3)
    events = [ev(1, host="/orgs/1/workloads/w1"), ev(2, host="/orgs/1/workloads/w2"), ev(3, host="/orgs/1/workloads/w1"),
              ev(4, host=None)]
    [t] = evaluate_event_rule(r, events, 4, now=NOW)
    assert t.subject_key == r.id  # the rule fires as a whole, as before
    assert t.devices == (Device("/orgs/1/workloads/w1", "subject"), Device("/orgs/1/workloads/w2", "subject"))


def test_a_detection_alert_names_the_hosts_in_its_fingerprint():
    w = "/orgs/1/workloads/"
    d = det(detector=DetectorKind.CROSS_ENV, fingerprint=f"xenv|{w}a|{w}b|22|6", subject_key=w + "a")
    [t] = evaluate_lateral_rule(lateral_rule(detectors=("cross_env",)), [d])
    assert t.devices == (Device(w + "a", "source"), Device(w + "b", "destination"))


def test_a_traffic_alert_names_both_ends_of_its_top_connections_once():
    w = "/orgs/1/workloads/"
    top = (IncrementTopFact("a", "b", 22, 6, 20, None, src_key=w + "a", dst_key="ip:10.0.0.9"),
           IncrementTopFact("a", "c", 445, 6, 5, None, src_key=w + "a", dst_key=w + "c"),
           IncrementTopFact("x", "y", 80, 6, 1, None))  # an older fact without keys names nothing
    t = evaluate_traffic_rule(traffic_rule(), inc(connections=25, rows=3, new_rows=1, top=top), now=NOW, window=WINDOW)
    assert t.devices == (Device(w + "a", "source"), Device("ip:10.0.0.9", "destination"), Device(w + "c", "destination"))


def test_a_system_alert_names_no_host():
    f = facts(sources=(SourceFact("traffic", 3, "timeout", NOW),))
    [t] = evaluate_system(system_rule(SystemCheck.COLLECTION_FAILING), f, now=NOW)
    assert t.devices == ()


def test_more_hosts_than_an_alert_lists_are_counted():
    r = event_rule(threshold="count", threshold_count=3)
    [t] = evaluate_event_rule(r, [ev(i, host=f"/orgs/1/workloads/h{i}") for i in range(25)], 25, now=NOW)
    assert len(t.devices) == 20 and t.devices_more == 5


def test_an_event_about_several_hosts_names_them_all():
    """A system task's one event can name several workloads (the offline check): the alert lists each."""
    w = "/orgs/1/workloads/"
    e = replace(ev(1, host=None, event_type="system_task.agent_offline_check"), hosts=(w + "ftp", w + "game"))
    [t] = evaluate_event_rule(event_rule(event_types=("system_task.agent_offline_check",)), [e], 0, now=NOW)
    assert t.devices == (Device(w + "ftp", "subject"), Device(w + "game", "subject"))


# ── how a reported state stands now ──

def _pce(failing=0, since=NOW):
    return ProbeFact(NOW, ("noop",) if failing else (), consecutive=failing, since=since)


def test_how_each_state_stands():
    from illumio_ops.domain.alerting import system_state
    late = NOW + timedelta(minutes=16)

    def stands(subject, now=NOW, **kw):
        return system_state(subject, facts(**kw), now=now)
    assert stands("pce_health") == "unknown"                                   # no fresh check
    assert stands("pce_health", probe=_pce(3)) == "on"
    hourly = {"probe": _pce(), "sources": (SourceFact("inventory", 1, "x", None),)}  # not waited for
    assert stands("pce_health", **hourly) == "unknown"                         # one good check is not the end of it
    assert stands("pce_health", now=NOW + timedelta(minutes=5), **hourly) == "over"
    behind = {"probe": _pce(), "sources": (SourceFact("events", 2, "x", None),)}
    assert stands("pce_health", now=NOW + timedelta(minutes=5), **behind) == "unknown"
    assert stands("pce_health", now=late, **behind) == "over"
    assert stands("collection_failing:events", sources=(SourceFact("events", 1, "x", None),)) == "on"
    assert stands("collection_failing:events", sources=(SourceFact("events", 0, None, None),)) == "over"
    assert stands("collection_failing:traffic", sources=()) == "gone"          # the mode does not collect it any more
    assert stands("job_failing:a", jobs=(JobFact("a", 1, "x"),)) == "on" and stands("job_failing:a", jobs=(JobFact("a", 0, None),)) == "over"
    assert stands("job_failing:a:stuck", jobs=(JobFact("a", 0, None, 200),)) == "on"
    assert stands("job_failing:a:stuck", jobs=(JobFact("a", 1, "x", 0),)) == "over"
    assert [stands("disk_low", disk_free_bytes=n, disk_warn_bytes=100) for n in (99, 105, 111)] == ["on", "on", "over"]
    siem = SiemFact("d1", "soc", pending=5, warn=10, dlq_full=False, failing=False, error=None)
    assert stands("siem_backlog:d1", siem=(siem,)) == "over" and stands("siem_backlog:d2", siem=(siem,)) == "gone"
    assert stands("siem_backlog:d1", siem=(replace(siem, failing=True),)) == "on"
    line = (ChannelFact("line", 3, "x", None),)
    assert stands("channel_failing:line", channels=line, channels_on=("line",)) == "on"
    assert stands("channel_failing:line", channels_on=("line",)) == "over" and stands("channel_failing:line") == "gone"


def test_a_pce_that_does_not_answer_is_said_once_not_for_each_collection():
    failing = (SourceFact("traffic", 5, "refused", NOW),)
    rule = system_rule(SystemCheck.COLLECTION_FAILING)
    down = facts(probe=_pce(5), sources=failing, pce_told=True)
    assert not evaluate_system(rule, down, now=NOW)
    # no rule reports the PCE, or it only records, or its alert has not come yet: somebody has to be told
    assert evaluate_system(rule, replace(down, pce_told=False), now=NOW)


def test_what_is_missing_after_an_outage():
    from illumio_ops.domain.alerting import recovery
    hour = timedelta(hours=1)

    def whole(subject="pce_health", sources=("events", "traffic"), read=NOW + hour, **gap):
        g = {"id": 1, "source": "traffic", "kind": "failed", "start": NOW - hour, "end": NOW} | gap
        f = facts(probe=_pce(), sources=tuple(SourceFact(s, 0, None, read) for s in sources), missing=(GapFact(**g),))
        return recovery(subject, f, began=NOW - hour, now=NOW + hour).whole
    assert whole() is False and whole(kind="truncated") is False  # a read cut at the PCE's limit is not all of it either
    assert whole(start=NOW - 9 * hour, end=NOW - 5 * hour) is True  # another time's
    # no gap on record, but not read since the PCE was back (or never): not known, and nothing is claimed
    assert whole(start=NOW - 9 * hour, end=NOW - 5 * hour, read=NOW - 2 * hour) is None
    assert whole(start=NOW - 9 * hour, end=NOW - 5 * hour, read=None) is None and whole(read=None) is False
    assert whole(source="events", subject="collection_failing:traffic") is True
    assert whole(sources=("events",)) is True                      # this mode does not collect traffic
    assert whole(subject="disk_low") is None and whole(subject="collection_failing:inventory") is None
