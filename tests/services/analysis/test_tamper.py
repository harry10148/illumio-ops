"""Tamper analysis per host and the hourly summary; known causes are kept per PCE."""
import json
from dataclasses import replace
from datetime import timedelta

from illumio_ops.domain.events import normalize_event
from illumio_ops.domain.tamper import GUIDANCE_KEYS, TAMPER_ACTION_KEYS
from illumio_ops.domain.values import DataOrigin, Language, TamperPattern
from illumio_ops.i18n import dictionary
from illumio_ops.services.analysis.hourly import HOURLY_STEPS
from illumio_ops.services.analysis.tamper import (
    add_annotation,
    host_tamper,
    list_annotations,
    remove_annotation,
    tamper_summary,
)
from illumio_ops.store.flowdb import analysis, workloads
from illumio_ops.store.flowdb.events import upsert_events
from tests.services.collect.conftest import NOW, configured_ctx

HOST, VEN = "/orgs/1/workloads/dev", "/orgs/1/vens/v-dev"


def _tamper(i, at, *, signal=False):
    info = ({"event_classification": "signal", "events": [{"timestamp": at.strftime("%Y-%m-%dT%H:%M:%SZ"),
             "tamper_type": "firewall", "process_id": 77, "kernel_functions": ["nf_tables_newrule"],
             "process_name": "nft"}]} if signal else {"event_classification": "confirmed", "num_events": 1})
    return {"href": f"/orgs/1/events/t{i}", "event_type": "agent.tampering", "severity": "info",
            "timestamp": at.strftime("%Y-%m-%dT%H:%M:%SZ"), "created_by": {"ven": {"href": VEN, "hostname": "dev"}},
            "notifications": [{"info": info}]}


def _inventory(conn):
    workloads.replace_inventory(conn, [workloads.WorkloadRow(
        href=HOST, hostname="dev", name=None, managed=1, enforcement_mode="visibility_only", visibility_level=None,
        os_id="ubuntu-x86_64-noble", ven_version=None, ven_href=VEN, label_set=None, online=1, risk_exposure=None,
        risk_percent=None, risk_updated_at=None, fetched_at="x")])


def _ctx(tmp_path):
    ctx = configured_ctx(tmp_path)
    with ctx.flows().connect() as conn:
        _inventory(conn)
        start = NOW - timedelta(hours=3)
        raws = [_tamper(i, start + timedelta(minutes=10 * i), signal=i == 3) for i in range(12)]
        raws.append({"href": "/orgs/1/events/m1", "event_type": "workload.update", "severity": "info",
                     "timestamp": (start - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                     "created_by": {"ven": {"href": VEN, "hostname": "dev"}}})
        raws.append({"href": "/orgs/1/events/p1", "event_type": "sec_policy.create", "severity": "info",
                     "timestamp": (start + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                     "created_by": {"user": {"username": "admin"}}})
        upsert_events(conn, [normalize_event(r) for r in raws], origin=DataOrigin.INGEST, now=NOW)
    return ctx


def test_host_tamper_reads_events_pattern_timeline_and_guidance(tmp_path):
    t = host_tamper(_ctx(tmp_path), HOST, now=NOW)
    assert t.pattern.kind is TamperPattern.REGULAR_CYCLE and len(t.readings) == 12
    signal = [r for r in t.readings if r.has_process_info]
    assert len(signal) == 1 and signal[0].process == "nft"
    assert [e.event_type for e in t.timeline] == ["workload.update", "sec_policy.create"]
    assert any(c.text == "nft -s list ruleset" for c in t.guidance)


def test_annotations_scoped_to_current_pce(tmp_path):
    ctx = _ctx(tmp_path)
    aid = add_annotation(ctx, host_href=HOST, pattern=TamperPattern.REGULAR_CYCLE, process=None,
                         reason="NetBird, known", by="illumio")
    assert [(a.id, a.reason) for a in list_annotations(ctx)] == [(aid, "NetBird, known")]
    t = host_tamper(ctx, HOST, now=NOW)
    assert t.explained == {aid: 12}
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["pce"].update({"org_id": "2"}))
    assert list_annotations(ctx) == []  # another PCE: its hosts are not these
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["pce"].update({"org_id": "1"}))
    remove_annotation(ctx, aid)
    assert list_annotations(ctx) == []


def test_the_same_cause_noted_twice_is_one(tmp_path):
    """Pressed twice, it was two, and removing one left the tampering explained by the other."""
    ctx = _ctx(tmp_path)
    first = add_annotation(ctx, host_href=HOST, pattern=None, process="nft", reason="NetBird", by="a")
    assert add_annotation(ctx, host_href=HOST, pattern=None, process="nft", reason="NetBird client", by="b") == first
    assert [a.reason for a in list_annotations(ctx)] == ["NetBird client"]
    other = add_annotation(ctx, host_href=HOST, pattern=None, process=None, reason="NetBird", by="a")
    assert other != first
    with ctx.db() as conn:  # as stored before 6.31.0
        conn.execute("INSERT INTO tamper_annotations (pce_url, org_id, host_href, pattern, process, reason, created_at, created_by) "
                     "SELECT pce_url, org_id, host_href, pattern, process, reason, created_at, created_by FROM tamper_annotations "
                     "WHERE id = ?", (first,))
    remove_annotation(ctx, first)
    assert [a.id for a in list_annotations(ctx)] == [other]


def test_summary_written_by_hourly_step(tmp_path):
    assert [name for name, _ in HOURLY_STEPS][:3] == ["exposure", "ransomware", "tamper"]
    ctx = _ctx(tmp_path)
    tamper_summary(ctx, NOW)
    with ctx.flows().connect() as conn:
        res = json.loads(analysis.read_result(conn, "tamper")["result_json"])
    [h] = res["hosts"]
    assert (h["href"], h["hostname"], h["n_60d"], h["n_7d"], h["pattern"]) == (HOST, "dev", 12, 12, "regular_cycle")
    assert h["unexplained_7d"] == 12 and h["has_signal"] is True and res["unmatched"] == 0


def test_every_guidance_key_in_both_languages():
    for lang in (Language.EN, Language.ZH_TW):
        d = dictionary(lang)
        assert all(k in d for k in [*GUIDANCE_KEYS.values(), *TAMPER_ACTION_KEYS.values()])


def test_host_tamper_finds_events_of_a_re_paired_ven(tmp_path):
    # Final review #11: the detail read only the current VEN's events while the summary used the hostname fallback.
    ctx = _ctx(tmp_path)
    with ctx.flows().connect() as conn:
        workloads.replace_inventory(conn, [replace(workloads.all_workloads(conn)[0], ven_href="/orgs/1/vens/v-new")])
    assert len(host_tamper(ctx, HOST, now=NOW).readings) == 12


def test_tamper_summary_for_a_switched_pce_writes_nothing(tmp_path, monkeypatch):
    # Final review #1: the generation was read at write time, so the old PCE's summary landed in the new store.
    import pytest

    from illumio_ops.services.analysis import tamper as tamper_service
    from illumio_ops.store.flowdb.db import StaleGeneration
    ctx = _ctx(tmp_path)
    real = tamper_service.tamper_events

    def switch_meanwhile(c, **kw):
        found = real(c, **kw)
        c.flows().reset()
        return found
    monkeypatch.setattr(tamper_service, "tamper_events", switch_meanwhile)
    with pytest.raises(StaleGeneration):
        tamper_summary(ctx, NOW)
    with ctx.flows().connect() as conn:
        assert analysis.read_result(conn, "tamper") is None


def test_summary_counts_events_and_unexplained_in_the_same_unit(tmp_path):
    # 2026-11-10 report review: a host read "3 events in 7 days, 18 unexplained" - one counted distinct times,
    # the other every process inside each event. Both count events.
    ctx = configured_ctx(tmp_path)
    at = NOW - timedelta(hours=5)
    stamp = at.strftime("%Y-%m-%dT%H:%M:%SZ")
    sub = {"timestamp": stamp, "tamper_type": "firewall", "process_id": 77, "kernel_functions": ["nf_tables_newrule"]}
    raws = []
    for i in range(3):  # two of the three share a timestamp
        when = (at + timedelta(minutes=30 * (i // 2))).strftime("%Y-%m-%dT%H:%M:%SZ")
        raws.append({"href": f"/orgs/1/events/s{i}", "event_type": "agent.tampering", "severity": "info", "timestamp": when,
                     "created_by": {"ven": {"href": VEN, "hostname": "dev"}},
                     "notifications": [{"info": {"event_classification": "signal",
                                                 "events": [{**sub, "process_name": f"p{n}"} for n in range(6)]}}]})
    with ctx.flows().connect() as conn:
        _inventory(conn)
        upsert_events(conn, [normalize_event(r) for r in raws], origin=DataOrigin.INGEST, now=NOW)
    add_annotation(ctx, host_href=None, pattern=None, process="p0", reason="known", by="t")
    tamper_summary(ctx, NOW)
    with ctx.flows().connect() as conn:
        [h] = json.loads(analysis.read_result(conn, "tamper")["result_json"])["hosts"]
    # p0 is a known cause, but every event also holds five processes nothing explains
    assert (h["n_60d"], h["n_7d"], h["unexplained_7d"]) == (3, 3, 3)
