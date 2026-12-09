"""The findings engine over the flow store (P5b-1 Task 2): 5.x B001–B009 and L001–L010, one period read."""
import ast
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from illumio_ops.domain.actions import ACTION_ORDER, group_actions
from illumio_ops.domain.filter import FilterSpec
from illumio_ops.domain.findings_rules import (
    ACTION_CODES,
    ACTION_SHORT_KEYS,
    BY_ID,
    RULES,
    RuleOutcome,
)
from illumio_ops.domain.flows import normalize_flow
from illumio_ops.domain.lateral import HostInfo
from illumio_ops.domain.values import DataOrigin, IngestSource, Language, Severity
from illumio_ops.i18n import dictionary
from illumio_ops.services.reports import findings
from illumio_ops.services.reports.common import (
    earlier_record,
    host_name,
    tr,
    traced_host_names,
)
from illumio_ops.store.flowdb import analysis, ingest_state, labels, workloads
from illumio_ops.store.flowdb.flows import upsert_flows
from tests.services.collect.conftest import configured_ctx, raw_flow

NOW = datetime(2026, 10, 27, 1, 0, tzinfo=UTC)
SPEC = FilterSpec(start=datetime(2026, 10, 20, tzinfo=UTC), end=datetime(2026, 10, 27, tzinfo=UTC))
_n = iter(range(1, 1_000_000))


def flow(*, src=None, dst="db", port=445, proto=6, decision="allowed", src_env="Dev", dst_env="Dev", src_app="Web",
         dst_app="DB", user=None, unmanaged_src=False, unmanaged_dst=False, bytes_=None, conns=1, dst_ip=None):
    i = next(_n)
    first = datetime(2026, 10, 22, 3, tzinfo=UTC) + timedelta(seconds=i)
    raw = raw_flow(i, first, first + timedelta(minutes=5), port=port, user=user)
    raw["service"]["proto"] = proto
    raw["policy_decision"] = decision
    raw["num_connections"] = conns
    src_name = src or f"s{i}"
    if unmanaged_src:
        raw["src"] = {"ip": f"10.9.{i // 250 % 250}.{i % 250}"}
    else:
        raw["src"]["workload"].update(href=f"/orgs/1/workloads/{src_name}", hostname=src_name,
                                      labels=[{"key": "env", "value": src_env}, {"key": "app", "value": src_app}])
    if unmanaged_dst:
        raw["dst"] = {"ip": dst_ip or f"203.0.113.{i % 250}"}
    else:
        raw["dst"]["workload"].update(href=f"/orgs/1/workloads/{dst}", hostname=dst,
                                      labels=[{"key": "env", "value": dst_env}, {"key": "app", "value": dst_app}])
        raw["dst"]["ip"] = f"10.0.2.{abs(hash(dst)) % 250}"
    if bytes_ is not None:
        raw["dst_bi"], raw["dst_bo"] = bytes_, 0
    return normalize_flow(raw)


def decided_and_not():
    """Stage 3b's sample of a period: allowed 10 connections (4 of them from an unmanaged source, 2 on SSH) and
    potentially blocked 30, none blocked; without a decision 50 between two addresses with no VEN and 10 from a
    managed host on SSH. 6 flows, 100 connections; 4 flows and 40 connections carry a decision."""
    return [flow(port=443, conns=4), flow(port=22, conns=2), flow(port=443, conns=4, unmanaged_src=True),
            flow(port=8080, decision="potentially_blocked", conns=30),
            flow(port=443, decision="unknown", unmanaged_src=True, unmanaged_dst=True, conns=50),
            flow(port=22, decision="unknown", conns=10)]


def moved_sample():
    """Stage 3b's sample for the tables that changed places: connections no rule covers on three services, flows
    that name the user who started them, and flows that name the process. 13 flows; 5 name a user, 3 a process."""
    flows = [flow(port=8080, decision="potentially_blocked", conns=7), flow(port=8080, decision="blocked", conns=2),
             flow(port=3306, decision="potentially_blocked", conns=5),
             flow(port=53, proto=17, decision="blocked", conns=1), flow(port=443, conns=9),
             *(flow(dst=f"t{i}", port=443, user="CORP\\alice") for i in range(3)),
             *(flow(dst=f"u{i}", port=443, user="CORP\\bob") for i in range(2)),
             flow(port=22, conns=4), flow(port=22, conns=6), flow(port=445, conns=3)]
    for f, process in zip(flows[-3:], ("sshd", "sshd", "System"), strict=True):
        object.__setattr__(f, "own_process", process)
    return flows


# The rows of the tables stage 3b moved, for moved_sample(), as the security risk report printed them before the
# move (read from its "Ports with gaps" and "Users and processes" chapters at 72cf320a): a table that changes
# chapter or report keeps its title, its columns and every row.
MOVED_PORT_GAPS = ("Uncovered connections by port / protocol", ["service", "n"],
                   (("8080/TCP", 9), ("3306/TCP", 5), ("53/UDP", 1)))
MOVED_USERS_SAID = ("38.5% of the flows this report covers carry the initiating user and 23.1% the initiating "
                    "process; these rankings cover only those. Users are ranked by account name: local accounts of the "
                    "same name on different hosts (root, SYSTEM) share one row.")
MOVED_USERS = ("Account names by distinct destinations (same-name local accounts on different hosts in one row)", ["user", "n"], (("corp\\alice", 3), ("corp\\bob", 2)))
MOVED_PROCESSES = ("Processes by connections", ["process", "n"], (("sshd", 10), ("System", 3)))


def as_moved(table):
    """A table as the MOVED_* constants hold one: (title, column keys, rows)."""
    return table.title, [c.key for c in table.columns], table.rows


# What the first page says of undecided_sample()'s flows: 5 of 9 flows, 69 of 109 connections.
UNDECIDED_EN = ("Flows without a decision: 55.6% of the flows this report covers (63.3% by connections). The shares by "
                "decision (Allowed, Potentially Blocked, Blocked) count only the flows with a decision; the rest are in "
                "“Traffic with no decision reported”.")
UNDECIDED_ZH = "本報表涵蓋的流量中有 55.6%（依連線數是 63.3%）沒有判定；各判定（Allowed、Potentially Blocked、Blocked）的比例只算有判定的，其餘見〈沒有回報判定的流量〉。"


def covered(ctx):
    """Traffic was collected over the whole sample period: a report of it has no collection gap to say."""
    with ctx.flows().connect() as conn:
        ingest_state.add_coverage(conn, IngestSource.TRAFFIC, SPEC.start, SPEC.end)
        conn.commit()


def undecided_sample(ctx):
    """Stage 3b's sample install for the chapter of undecided flows. 9 flows, 109 connections; 4 flows (40
    connections) carry a decision. Without one: 1 flow (50 connections) between two addresses with no VEN, and 4
    flows (19 connections) with a VEN on an end — from left-1 (a workload the inventory does not hold), idle-1 (in
    Idle now), sel-1 (Selective now; its flow row says Idle, the mode of some other day) and from db to idle-1.
    The inventory: idle-1 Idle, sel-1 Selective, db Full."""
    with ctx.flows().connect() as conn:
        workloads.replace_inventory(conn, [workloads.WorkloadRow(
            href=f"/orgs/1/workloads/{name}", hostname=name, name=None, managed=1, enforcement_mode=mode,
            visibility_level=None, os_id=None, ven_version=None, ven_href=None,
            label_set=labels.label_set_id(conn, (("app", app), ("env", "Dev"))), online=1, risk_exposure=None,
            risk_percent=None, risk_updated_at=None, fetched_at="x")
            for name, mode, app in (("idle-1", "idle", "Web"), ("sel-1", "selective", "Web"), ("db", "full", "DB"))])
        conn.commit()
    stale = flow(src="sel-1", port=8443, decision="unknown", conns=2)
    object.__setattr__(stale, "src_mode", "idle")
    _write(ctx, [flow(port=443, conns=4), flow(port=22, conns=2), flow(port=443, conns=4, unmanaged_src=True),
                 flow(port=8080, decision="potentially_blocked", conns=30),
                 flow(port=443, decision="unknown", unmanaged_src=True, unmanaged_dst=True, conns=50),
                 flow(src="left-1", port=22, decision="unknown", conns=10),
                 flow(src="idle-1", port=8443, decision="unknown", conns=3), stale,
                 flow(src="db", dst="idle-1", port=9000, decision="unknown", conns=4, src_app="DB", dst_app="Web")])


@pytest.fixture
def ctx(tmp_path):
    return configured_ctx(tmp_path)


def _write(ctx, flows):
    with ctx.flows().connect() as conn:
        upsert_flows(conn, flows, origin=DataOrigin.INGEST, now=NOW)


def run(ctx, *, lang=Language.EN, **thresholds):
    t = ctx.settings.current().reports.rule_thresholds.model_copy(update=thresholds)
    return {o.rule_id: o for o in findings.run_rules(ctx, SPEC, t, lang, now=NOW)}


@pytest.mark.parametrize(("lang", "expected"), [
    (Language.ZH_TW, "Fortigate（已移除；當時 10.9.8.7）"),
    (Language.EN, "Fortigate (removed; was 10.9.8.7)"),
])
def test_removed_host_finding_uses_name_and_address_from_period(ctx, lang, expected):
    record = flow(dst="removed-router", src_env="Dev", dst_env="Prod")
    object.__setattr__(record, "dst_href", "/orgs/1/workloads/removed-router")
    object.__setattr__(record, "dst_hostname", "Fortigate")
    object.__setattr__(record, "dst_ip", "10.9.8.7")
    _write(ctx, [record])
    outcome = run(ctx, lang=lang)["B001"]
    assert expected in outcome.params["top_destinations"]


def test_removed_host_without_period_record_keeps_existing_text(ctx):
    key = "/orgs/1/workloads/removed-router"
    assert traced_host_names(ctx, {key}, datetime(2026, 11, 1, tzinfo=UTC),
                              datetime(2026, 11, 2, tzinfo=UTC), Language.EN) == {}
    assert host_name({}, key, Language.EN) == "Removed workload …router"


def test_unmanaged_workload_named_by_its_hostname_not_removed(ctx):
    """An unmanaged Workload (an object made in the PCE for a device with no VEN: wg, Fortigate on .106) is not in
    the inventory, which holds managed Workloads only; it is not removed. 6.19.1 called it "removed workload
    …c6c684" while the PCE still held it (.106 2026-12-09)."""
    record = flow(dst="wg")
    object.__setattr__(record, "dst_managed", False)
    object.__setattr__(record, "dst_ip", "192.168.20.99")
    _write(ctx, [record])
    key = "/orgs/1/workloads/wg"
    assert traced_host_names(ctx, {key}, SPEC.start, SPEC.end, Language.ZH_TW) == {key: "wg"}
    said = " ".join(str(v) for o in run(ctx, lang=Language.ZH_TW).values() for v in o.params.values())
    assert "wg" in said and "已移除的主機 …wg" not in said and "wg（已移除" not in said


@pytest.mark.parametrize(("lang", "expected"), [
    (Language.ZH_TW, "ca（舊紀錄，現在有同名主機；當時 172.16.15.101）"),
    (Language.EN, "ca (earlier record; a host has that name now; was 172.16.15.101)"),
])
def test_removed_workload_whose_host_is_managed_again(ctx, lang, expected):
    """A host paired again gets a new Workload href: the old one is removed but the machine is not (ca, game on
    .106). "ca (removed; was …)" read as a machine gone, beside the ca the report also names."""
    with ctx.flows().connect() as conn:
        workloads.replace_inventory(conn, [workloads.WorkloadRow(
            href="/orgs/1/workloads/ca-new", hostname="ca", name=None, managed=1, enforcement_mode="selective",
            visibility_level=None, os_id=None, ven_version=None, ven_href=None,
            label_set=labels.label_set_id(conn, (("app", "CA"), ("env", "Prod"))), online=1, risk_exposure=None,
            risk_percent=None, risk_updated_at=None, fetched_at="x")])
        conn.commit()
    record = flow(src="ca-old")
    object.__setattr__(record, "src_hostname", "ca")
    object.__setattr__(record, "src_ip", "172.16.15.101")
    _write(ctx, [record])
    key = "/orgs/1/workloads/ca-old"
    assert traced_host_names(ctx, {key}, SPEC.start, SPEC.end, lang) == {key: expected}


def test_l006_names_removed_host_from_exposure_window(ctx):
    """L006's hosts come from the exposure graph, which reads 30 days back: a host gone before the period starts
    is named from the graph's window (.106 6.19.1: "removed workload …80103b")."""
    before = flow(src="macbook", port=22)
    when = SPEC.start - timedelta(days=5)
    object.__setattr__(before, "first_detected", when)
    object.__setattr__(before, "last_detected", when)
    object.__setattr__(before, "src_ip", "192.168.20.103")
    _write(ctx, [before, flow(port=443)])
    with ctx.flows().connect() as conn:
        analysis.write_result(conn, "exposure", params={"observation_days": 30}, at=NOW, result={
            "hosts": [{"key": "/orgs/1/workloads/macbook", "reach_now": 9}]})
        conn.commit()
    o = run(ctx)["L006"]
    assert "macbook (removed; was 192.168.20.103) (9)" in o.params["top_hosts"]


def test_l006_says_how_many_are_earlier_records_of_a_host(ctx):
    """6.19.3 acceptance, .106: "39 hosts" counted ca under five earlier Workload records and its address beside
    the ca the inventory holds; the finding says how many such records it counts, and that one machine may be
    counted twice. It does not merge them: that they are one machine is not known."""
    with ctx.flows().connect() as conn:
        workloads.replace_inventory(conn, [workloads.WorkloadRow(
            href="/orgs/1/workloads/ca-new", hostname="ca", name=None, managed=1, enforcement_mode="selective",
            visibility_level=None, os_id=None, ven_version=None, ven_href=None,
            label_set=labels.label_set_id(conn, (("app", "CA"), ("env", "Prod"))), online=1, risk_exposure=None,
            risk_percent=None, risk_updated_at=None, fetched_at="x")])
        analysis.write_result(conn, "exposure", params={}, at=NOW, result={"hosts": [
            {"key": "/orgs/1/workloads/ca-old", "reach_now": 9}, {"key": "/orgs/1/workloads/ca-new", "reach_now": 8},
            {"key": "/orgs/1/workloads/x", "reach_now": 1}]})
        conn.commit()
    record = flow(src="ca-old", port=22)
    object.__setattr__(record, "src_hostname", "ca")
    object.__setattr__(record, "src_ip", "172.16.15.101")
    _write(ctx, [record])
    o = run(ctx)["L006"]
    assert (o.desc_key, o.params["n_hosts"], o.params["n_earlier"]) == ("rpt_rule_l006_desc_earlier", 2, 1)
    assert "其中 1 筆是較早的紀錄" in tr(Language.ZH_TW, o.desc_key, **o.params)


def test_l006_does_not_count_an_address_on_the_internet_as_a_host(ctx):
    """.135 preview of 6.19.4: six internet addresses that connected in on a management port reached 34 hosts each;
    the blast radius is what taking over a host of the estate reaches, and they are not such hosts."""
    _write(ctx, [flow(port=443)])
    with ctx.flows().connect() as conn:
        analysis.write_result(conn, "exposure", params={}, at=NOW, result={"hosts": [
            {"key": "ip:157.20.182.17", "reach_now": 34}, {"key": "/orgs/1/workloads/hub", "reach_now": 9},
            {"key": "ip:10.0.0.9", "reach_now": 7}]})
        conn.commit()
    o = run(ctx)["L006"]
    assert o.params["n_hosts"] == 2 and "157.20.182.17" not in o.params["top_hosts"]


def test_an_address_a_managed_host_holds_now_is_an_earlier_record():
    def host(name):
        return HostInfo(key="/orgs/1/workloads/ca", href="/orgs/1/workloads/ca", hostname=name, managed=True,
                        labels={}, enforcement_mode=None, visibility_level=None, os_id=None, ven_href=None,
                        critical=False, admin_group=False)
    assert earlier_record("ip:172.16.15.101", set(), {"172.16.15.101": host("ca")})
    assert not earlier_record("ip:172.16.15.102", set(), {"172.16.15.101": host("ca")})
    assert not earlier_record("/orgs/1/workloads/ca", set(), {"172.16.15.101": host("ca")})
    assert earlier_record("/orgs/1/workloads/ca-old", {"/orgs/1/workloads/ca-old"}, {})


def test_b001_cross_env_advice_names_the_cross_env_flows(ctx):
    """The advice on cross-environment flows names their ports and destinations, not the whole batch's: it listed
    all 305 flows' ports after "these 30 cross-environment flows" (6.19.1 reader test, .106)."""
    _write(ctx, [flow(port=445, dst="prod-db", src_env="Dev", dst_env="Prod", decision="potentially_blocked"),
                 *(flow(port=3389, dst="dev-app", decision="potentially_blocked") for _ in range(3))])
    o = run(ctx)["B001"]
    assert o.rec_key == "rpt_rule_b001_rec_pb_cross_env" and o.params["n_cross_env"] == 1
    assert "445" in o.params["cross_ports"] and "3389" not in o.params["cross_ports"]
    assert "prod-db" in o.params["cross_destinations"] and "dev-app" not in o.params["cross_destinations"]
    assert "3389" in o.params["named_ports"]  # the description still gives the whole batch's


def test_b001_cross_env_without_ip_heuristic(ctx):
    _write(ctx, [flow(port=445, src_env="Dev", dst_env="Prod"), flow(port=445)])
    o = run(ctx)["B001"]
    assert o.severity is Severity.CRITICAL and o.params["n_cross_env"] == 1 and o.params["n_total"] == 2


def test_b001_allowed_same_env_high_and_pb_medium(tmp_path):
    a = configured_ctx(tmp_path / "a")
    _write(a, [flow(port=3389)])
    assert run(a)["B001"].severity is Severity.HIGH
    b = configured_ctx(tmp_path / "b")
    _write(b, [flow(port=3389, decision="potentially_blocked")])
    assert run(b)["B001"].severity is Severity.MEDIUM


def test_b001_blocked_and_udp_reply_ignored(ctx):
    _write(ctx, [flow(port=445, decision="blocked"), flow(port=445, proto=17)])
    assert "B001" not in run(ctx)


def test_b002_high_remote_access_allowed(ctx):
    _write(ctx, [flow(port=5900)])
    assert run(ctx)["B002"].severity is Severity.HIGH


def test_b003_medium_port_pb(ctx):
    _write(ctx, [flow(port=22, decision="potentially_blocked"), flow(port=80)])
    o = run(ctx)["B003"]
    assert o.severity is Severity.MEDIUM and o.params["n_flows"] == 1


def test_b004_unmanaged_sources(ctx):
    _write(ctx, [flow(port=443, unmanaged_src=True) for _ in range(3)])
    assert run(ctx, unmanaged_connection=2)["B004"].params["n_flows"] == 3
    assert "B004" not in run(ctx, unmanaged_connection=3)


def test_b005_low_policy_coverage(ctx):
    _write(ctx, [flow(port=443, decision="potentially_blocked") for _ in range(3)] + [flow(port=443)])
    o = run(ctx)["B005"]
    assert o.severity is Severity.MEDIUM and o.params["coverage_pct"] == "25.0"


def test_b005_says_the_share_by_connections_too(ctx):
    """6.19.1: the report's other numbers are by connections and one record can hold many, so the finding gives
    both shares (.106: 0.2% of the records, 16.9% of the connections, and a reader saw a contradiction)."""
    _write(ctx, [flow(port=443, decision="potentially_blocked") for _ in range(3)] + [flow(port=443, conns=9)])
    o = run(ctx)["B005"]
    assert o.params["coverage_pct"] == "25.0" and o.params["coverage_conn_pct"] == "75.0"
    for lang in Language:
        assert "75.0%" in tr(lang, o.desc_key, **o.params)


def test_b005_does_not_say_the_two_shares_differ_when_they_do_not(ctx):
    """6.19.3 acceptance, .135: "0.0% ... by connections 0.0% (so the two shares differ)" read as two different
    shares rounded alike."""
    _write(ctx, [flow(port=443, decision="potentially_blocked") for _ in range(3)])
    o = run(ctx)["B005"]
    said = tr(Language.EN, o.desc_key, **o.params)
    assert o.params["coverage_pct"] == o.params["coverage_conn_pct"] == "0.0"
    assert "differ" not in said and said.endswith("by connections it is 0.0% too.")


def test_b006_fanout_on_management_ports(ctx):
    _write(ctx, [flow(src="jump", dst=f"t{i}", port=22) for i in range(4)])
    o = run(ctx, lateral_outbound_dst=3)["B006"]
    assert o.severity is Severity.HIGH and "jump" in o.params["top_sources"]
    assert "B006" not in run(ctx, lateral_outbound_dst=4)


def test_b007_user_destinations(ctx):
    _write(ctx, [flow(dst=f"t{i}", port=22, user="CORP\\alice") for i in range(3)])
    assert run(ctx, user_destination=2)["B007"].severity is Severity.HIGH


def test_b007_counts_an_account_on_the_ports_it_signs_in_over(ctx):
    """Lab .106, 2026-12-02..12-08: on every port, _mdnsresponder's mDNS and a Mac root's AirPlay and SSDP were an
    account reaching many hosts, with HR records and rotated credentials to follow up."""
    _write(ctx, [*(flow(src="mac", dst=f"t{i}", port=5353, proto=17, user="_mdnsresponder") for i in range(3)),
                 *(flow(src="mac", dst=f"t{i}", port=443, user="CORP\\alice") for i in range(3))])
    assert "B007" not in run(ctx, user_destination=2)


def test_b007_counts_a_local_account_per_host(ctx):
    """Two hosts' root are two accounts; a domain account is one wherever it connects from."""
    _write(ctx, [*(flow(src="h1", dst=f"t{i}", port=22, user="root") for i in range(2)),
                 *(flow(src="h2", dst=f"u{i}", port=22, user="root") for i in range(2)),
                 *(flow(src="h1", dst=f"v{i}", port=22, user="NT AUTHORITY\\SYSTEM") for i in range(2)),
                 *(flow(src="h2", dst=f"w{i}", port=22, user="NT AUTHORITY\\SYSTEM") for i in range(2))])
    assert "B007" not in run(ctx, user_destination=2)
    _write(ctx, [flow(src="h3", dst=f"x{i}", port=22, user="CORP\\bob") for i in range(2)] +
           [flow(src="h4", dst=f"y{i}", port=22, user="corp\\BOB") for i in range(2)] +
           [flow(src="h1", dst="t9", port=22, user="root")])
    o = run(ctx, user_destination=2)["B007"]
    assert o.params["top_users"].startswith("corp\\bob (4), local account root on h1 (")  # h1: not in the inventory
    assert o.params["top_users"].endswith(") (3)")
    assert findings.as_findings([o], Language.EN)[0].action_focus.endswith(": start with corp\\bob, first in this finding's ranking (not a sign it was attacked).")


def test_b008_byte_outliers_need_byte_data(ctx):
    _write(ctx, [flow(dst=f"t{i}", port=443, bytes_=1000) for i in range(20)] +
           [flow(dst="big", port=443, bytes_=50 * 1024 * 1024)])
    o = run(ctx)["B008"]
    assert o.severity is Severity.MEDIUM and o.params["n_outliers"] == 1 and "big" in o.params["top_pairs"]


def test_b009_cross_env_volume(ctx):
    _write(ctx, [flow(port=443, src_env="Dev", dst_env="Prod") for _ in range(3)])
    assert run(ctx, cross_env_connection=2)["B009"].severity is Severity.LOW


def test_l001_cleartext(ctx):
    _write(ctx, [flow(port=23, decision="blocked")])
    assert run(ctx)["L001"].severity is Severity.MEDIUM


def test_l003_db_from_many_apps(ctx):
    _write(ctx, [flow(dst="sql", port=1433, src_app=f"A{i}") for i in range(3)])
    assert run(ctx, db_unique_src_app=2)["L003"].severity is Severity.HIGH


def test_l004_db_across_env(ctx):
    _write(ctx, [flow(dst="sql", port=5432, src_env="Dev", dst_env="Prod")])
    assert run(ctx)["L004"].severity is Severity.HIGH


def test_l005_identity_from_many_apps(ctx):
    _write(ctx, [flow(dst="dc", port=389, src_app=f"A{i}", decision="potentially_blocked") for i in range(4)])
    assert run(ctx)["L005"].severity is Severity.MEDIUM


def test_l006_reads_exposure(ctx):
    _write(ctx, [flow(port=443)])
    with ctx.flows().connect() as conn:
        analysis.write_result(conn, "exposure", params={}, at=NOW, result={
            "hosts": [{"key": "/orgs/1/workloads/hub", "reach_now": 9}, {"key": "/orgs/1/workloads/x", "reach_now": 1}]})
        conn.commit()
    o = run(ctx)["L006"]
    assert o.severity is Severity.HIGH and o.params["n_hosts"] == 1


def test_l007_unmanaged_to_critical(ctx):
    _write(ctx, [flow(port=445, unmanaged_src=True) for _ in range(2)])
    assert run(ctx, unmanaged_critical=2)["L007"].severity is Severity.HIGH


def test_l008_pb_lateral(ctx):
    _write(ctx, [flow(port=22, decision="potentially_blocked") for _ in range(2)])
    o = run(ctx, pb_lateral=2)["L008"]
    assert o.severity is Severity.HIGH
    # the most is an app label's hosts, said so ("the most is infra" read as a host: 6.19.2 reader test, .135)
    assert findings.as_findings([o], Language.EN)[0].action_focus == (
        "Potentially Blocked Flows on Lateral Ports (a Path It Could Spread On, Not an Attack Seen): start with the destination app DB, first in this finding's ranking (not a sign it was attacked).")


def test_l009_exfil_bytes(ctx):
    _write(ctx, [flow(port=443, unmanaged_dst=True, bytes_=2 * 1024 * 1024)])
    assert run(ctx, exfil_mb=1)["L009"].severity is Severity.HIGH
    assert "L009" not in run(ctx, exfil_mb=3)


def test_l010_cross_env_management(ctx):
    _write(ctx, [flow(port=22, src_env="Dev", dst_env="Prod") for _ in range(2)])
    assert run(ctx, cross_env_lateral=2)["L010"].severity is Severity.CRITICAL


def test_nothing_fires_on_quiet_traffic(ctx):
    _write(ctx, [flow(port=443)])
    with ctx.flows().connect() as conn:  # an exposure graph with no far-reaching host (without one L006 is unknown)
        analysis.write_result(conn, "exposure", params={}, at=NOW, result={"hosts": []})
        conn.commit()
    assert run(ctx) == {}


def test_rule_error_is_reported_not_fatal(ctx, monkeypatch):
    _write(ctx, [flow(port=5900)])

    def boom(*a, **k):
        raise RuntimeError("bad rule")
    monkeypatch.setitem(findings.RULE_FUNCTIONS, "B001", boom)
    got = run(ctx)
    assert got["B001"].error == "RuntimeError: bad rule" and got["B002"].severity is Severity.HIGH


def test_rules_share_one_period_read(ctx, monkeypatch):
    _write(ctx, [flow(port=445), flow(port=5900)])
    seen: list[str] = []
    real = findings.reads.reading

    class Spy:
        def __init__(self, ctx_):
            self.cm = real(ctx_)

        def __enter__(self):
            conn = self.cm.__enter__()
            conn.set_trace_callback(seen.append)
            return conn

        def __exit__(self, *exc):
            return self.cm.__exit__(*exc)
    monkeypatch.setattr(findings.reads, "reading", Spy)
    run(ctx)
    assert sum(" FROM flows " in s for s in seen) == 1


def test_thresholds_from_settings(ctx):
    ctx.settings.update(ctx.settings.current().revision,
                        lambda d: d["reports"]["rule_thresholds"].update(unmanaged_connection=1))
    _write(ctx, [flow(port=443, unmanaged_src=True) for _ in range(2)])
    got = {o.rule_id for o in findings.run_rules(ctx, SPEC, ctx.settings.current().reports.rule_thresholds,
                                                 Language.EN, now=NOW)}
    assert "B004" in got


def test_l006_scoped_to_the_filtered_flows(ctx):
    """A filtered report (one app) lists only exposure hosts that appear in its own flows."""
    _write(ctx, [flow(src="hub", port=443)])
    with ctx.flows().connect() as conn:
        analysis.write_result(conn, "exposure", params={}, at=NOW, result={
            "hosts": [{"key": "/orgs/1/workloads/hub", "reach_now": 9}, {"key": "/orgs/1/workloads/far", "reach_now": 9}]})
        conn.commit()
    t = ctx.settings.current().reports.rule_thresholds
    whole = {o.rule_id: o for o in findings.run_rules(ctx, SPEC, t, Language.EN, now=NOW)}
    scoped = {o.rule_id: o for o in findings.run_rules(ctx, SPEC, t, Language.EN, now=NOW, scoped=True)}
    assert whole["L006"].params["n_hosts"] == 2 and scoped["L006"].params["n_hosts"] == 1


def test_l006_not_evaluated_without_exposure(ctx):
    """Review #7: with no exposure graph (lightweight mode, or before the first hourly run) L006 vanished as if
    no host reached too far; it says it was not evaluated."""
    _write(ctx, [flow(port=22)])
    o = run(ctx)["L006"]
    assert o.severity is None and o.error


def test_mitre_techniques_per_rule():
    """5.x mitre_map: ransomware, lateral and exfiltration rules carry ATT&CK techniques; governance rules (B005,
    B009, L008) carry none rather than a misleading one."""
    from illumio_ops.domain.findings_rules import BY_ID, RULES
    assert [t for t, _ in BY_ID["B001"].techniques] == ["T1486", "T1021.002"]
    assert [t for t, _ in BY_ID["L010"].techniques] == ["T1021", "T1570"]
    assert {r.rule_id for r in RULES if not r.techniques} == {"B005", "B009", "L008"}


def test_findings_carry_mitre_techniques(ctx):
    _write(ctx, [flow(port=445, src_env="Dev", dst_env="Prod")])
    outcomes = list(run(ctx).values())
    found = {f.title: f for f in findings.as_findings(outcomes, Language.EN)}
    b001 = found[tr(Language.EN, BY_ID["B001"].name_key)]
    assert ("T1486", "Data Encrypted for Impact") in b001.techniques
    table = findings.outcomes_table(outcomes, Language.EN, title="Findings")
    col = [c.key for c in table.columns].index("mitre")
    row = next(r for r in table.rows if r[0] == "B001")
    assert row[col] == "T1486 Data Encrypted for Impact, T1021.002 SMB/Windows Admin Shares"


# ── stage 3a: every rule that fired is a finding, with the fact, the reason and the thing to do ──────────────

_REC = re.compile(r"^rpt_rule_([bl]\d{3})_rec(?:_\w+)?$")
_ALL_FIRE = {"unmanaged_connection": 1, "min_policy_coverage_pct": 100, "lateral_outbound_dst": 1,
             "user_destination": 1, "cross_env_connection": 1, "discovery_protocol": 1, "db_unique_src_app": 1,
             "identity_unique_src_app": 1, "blast_radius": 1, "unmanaged_critical": 1, "pb_lateral": 1, "exfil_mb": 1,
             "cross_env_lateral": 1}


def _rec_literals() -> set[tuple[str, str]]:
    """(rule, recommendation key) for every recommendation key the engine's source spells out."""
    tree = ast.parse(Path(findings.__file__).read_text(encoding="utf-8"))
    return {(m[1].upper(), n.value) for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and (m := _REC.match(n.value))}


def _unregistered(table) -> list[tuple[str, str]]:
    return sorted(_rec_literals() - set(table))


def test_every_recommendation_has_an_action_code():
    assert len(_rec_literals()) >= 24 and _unregistered(ACTION_CODES) == []
    assert set(ACTION_CODES) == _rec_literals()  # and none is registered that the engine cannot return
    # the check itself: a table one entry short is caught
    short = {k: v for k, v in ACTION_CODES.items() if k != ("B006", "rpt_rule_b006_rec_pb")}
    assert _unregistered(short) == [("B006", "rpt_rule_b006_rec_pb")]


def test_action_codes_are_registered_and_worded_in_both_languages():
    codes = set(ACTION_CODES.values())
    assert codes <= set(ACTION_ORDER) and set(ACTION_SHORT_KEYS) == codes
    for code in codes:
        assert ACTION_SHORT_KEYS[code] == f"rpt_act_{code}"
        for lang in Language:
            assert dictionary(lang)[ACTION_SHORT_KEYS[code]].strip()


def test_every_rule_says_why_it_matters():
    from tests.i18n.test_terminology import BANNED, _words
    assert len(RULES) == 19
    for r in RULES:
        assert r.why_key == f"rpt_rule_{r.rule_id.lower()}_why"
        for lang in Language:
            assert dictionary(lang)[r.why_key].strip()
        zh = dictionary(Language.ZH_TW)[r.why_key]
        assert not [p for p in BANNED if re.search(p, _words(zh))], r.rule_id


def test_rule_info_keeps_its_techniques_beside_the_new_key():
    assert BY_ID["B001"].techniques[0] == ("T1486", "Data Encrypted for Impact") and BY_ID["B005"].techniques == ()


def _all_rule_flows():
    return [flow(port=445, src_env="Dev", dst_env="Prod"), flow(port=5900), flow(port=22, decision="potentially_blocked"),
            flow(port=1433, unmanaged_src=True), flow(port=443, unmanaged_src=True),
            flow(src="jump", dst="t1", port=22), flow(src="jump", dst="t2", port=22),
            flow(dst="t1", port=22, user="CORP\\alice"), flow(dst="t2", port=22, user="CORP\\alice"),
            flow(port=23, decision="blocked"), flow(port=137, proto=17), flow(port=1433, src_app="A", src_env="Prod"),
            flow(port=1433), flow(port=389, src_app="A"), flow(port=389, src_app="B"),
            flow(port=443, unmanaged_dst=True, bytes_=2 * 1024 * 1024),
            *(flow(dst=f"p{i}", port=443, bytes_=1000) for i in range(20)),
            flow(dst="big", port=443, bytes_=50 * 1024 * 1024)]


@pytest.mark.parametrize("lang", list(Language))
def test_every_rule_that_fired_is_a_finding(ctx, lang):
    _write(ctx, _all_rule_flows())
    with ctx.flows().connect() as conn:
        analysis.write_result(conn, "exposure", params={}, at=NOW, result={
            "hosts": [{"key": "/orgs/1/workloads/hub", "reach_now": 9}]})
        conn.commit()
    outcomes = list(run(ctx, **_ALL_FIRE).values())
    assert {o.rule_id for o in outcomes if o.severity is not None} == {r.rule_id for r in RULES}
    found = findings.as_findings(outcomes, lang)
    assert [f.title for f in found] == [tr(lang, BY_ID[o.rule_id].name_key) for o in outcomes]  # all 19, same order
    for f in found:
        assert f.what and f.why and f.action and f.action_code in ACTION_ORDER and f.action_short
        assert f.what != f.why and "{" not in f.what + f.why + f.action + f.action_short + f.action_focus
    assert sum(len(a.findings) for a in group_actions(found)) == len(found)
    by = {o.rule_id: f for o, f in zip(outcomes, found, strict=True)}
    # the rules with no "who" carry no focus sentence; the others name the first row of their ranking
    assert not any(by[r].action_focus for r in ("B005", "L001", "L002", "L005"))
    assert all(by[r.rule_id].action_focus for r in RULES if r.rule_id not in ("B005", "L001", "L002", "L005"))


def test_findings_say_the_fact_apart_from_the_reason(ctx):
    _write(ctx, [flow(port=5900)])
    (f,) = findings.as_findings(list(run(ctx).values()), Language.EN)  # L006 (no exposure graph) is no finding
    assert f.what.startswith("1 allowed flows from 1 sources on secondary remote-access ports.")
    assert f.why == "Among these ports, TeamViewer and VNC let someone operate a host remotely."
    assert f.action.startswith("1) Verify each allowed flow") and f.action_code == "narrow_rules"
    assert f.action_short == ("Let only the sources that need them reach these ports: narrow the rules that allow "
                              "them, and block what no rule allows.")


def test_b001_action_follows_the_recommendation_the_data_chose(tmp_path):
    def code(name, flows):
        c = configured_ctx(tmp_path / name)
        _write(c, flows)
        found = {f.title: f for f in findings.as_findings(list(run(c).values()), Language.EN)}
        return found[tr(Language.EN, BY_ID["B001"].name_key)].action_code
    assert code("cross", [flow(port=445, src_env="Dev", dst_env="Prod")]) == "cross_env_rules"
    assert code("same", [flow(port=445)]) == "narrow_rules"
    assert code("pb", [flow(port=445, decision="potentially_blocked")]) == "enforce"
    assert code("cross_pb", [flow(port=445, decision="potentially_blocked", src_env="Dev", dst_env="Prod")]) == "enforce"


def test_focus_is_the_first_row_not_cut_out_of_the_joined_text(ctx):
    """A host name may hold a comma: the focus is the ranking's first row, never the joined text split on ', '."""
    with ctx.flows().connect() as conn:
        workloads.replace_inventory(conn, [workloads.WorkloadRow(
            href="/orgs/1/workloads/dbp", hostname="db, primary", name=None, managed=1, enforcement_mode="selective",
            visibility_level=None, os_id=None, ven_version=None, ven_href=None, label_set=None, online=1,
            risk_exposure=None, risk_percent=None, risk_updated_at=None, fetched_at="x")])
        conn.commit()
    _write(ctx, [flow(dst="dbp", port=445), flow(dst="dbp", port=445), flow(dst="other", port=445)])
    o = run(ctx)["B001"]
    assert o.params["top_destinations"].startswith("db, primary (2), ") and o.focus == "db, primary"
    assert o.params["top_destinations"].split(", ")[0] == "db"  # what cutting the text would have given
    (f,) = [f for f in findings.as_findings([o], Language.EN) if f.action_code]
    assert f.action_focus == "Unblocked Connections on Ports Ransomware Often Uses (a Path It Could Spread On, Not an Attack Seen): start with db, primary, first in this finding's ranking (not a sign it was attacked)."
    zh = findings.as_findings([o], Language.ZH_TW)[0]
    assert zh.action_focus == "勒索軟體常利用的 port 上有沒被擋的連線（可擴散的路徑，不代表已遭攻擊）：先從 db, primary 看起（它在這項發現的排行最前面，不代表它已被入侵）。"


def test_focus_costs_no_second_ranking_query(ctx, monkeypatch):
    _write(ctx, [flow(dst="a", port=445), flow(dst="b", port=5900)])
    seen: list[str] = []
    real = findings.reads.reading

    class Spy:
        def __init__(self, ctx_):
            self.cm = real(ctx_)

        def __enter__(self):
            conn = self.cm.__enter__()
            conn.set_trace_callback(seen.append)
            return conn

        def __exit__(self, *exc):
            return self.cm.__exit__(*exc)
    monkeypatch.setattr(findings.reads, "reading", Spy)
    got = run(ctx)
    # Removed hosts carry their recorded period name and address in the focus and joined text.
    assert got["B001"].focus.startswith("a (removed; was ") and got["B002"].focus.startswith("b (removed; was ")
    assert got["B001"].params["top_destinations"] == f"{got['B001'].focus} (1)"
    ranking = [s for s in seen if "GROUP BY dst_key ORDER BY n DESC" in s]
    assert len(ranking) == 2  # one per rule that fired (B001, B002): the same read gives the text and the focus


def test_l008_focus_empty_when_most_goes_to_hosts_without_an_app(ctx):
    _write(ctx, [flow(port=22, decision="potentially_blocked", dst_app="") for _ in range(3)] +
           [flow(port=22, decision="potentially_blocked", dst_app="DB")])
    o = run(ctx, pb_lateral=2)["L008"]
    assert o.params["top_apps"].startswith("— (3)") and o.focus == ""
    assert findings.as_findings([o], Language.EN)[0].action_focus == ""


def _section_args():
    return {"title": "Rules not evaluated", "intro": "intro", "table_title": "could not be evaluated"}


def test_unevaluated_section_nothing_when_every_rule_was_evaluated(ctx):
    _write(ctx, [flow(port=5900)])
    with ctx.flows().connect() as conn:  # an exposure graph with no far-reaching host: L006 evaluated, did not fire
        analysis.write_result(conn, "exposure", params={}, at=NOW, result={"hosts": []})
        conn.commit()
    outcomes = list(run(ctx).values())
    assert [o.rule_id for o in outcomes] == ["B002"]
    assert findings.unevaluated_section(outcomes, Language.EN, **_section_args()) == ()
    assert findings.unevaluated_section([], Language.EN, **_section_args()) == ()  # nothing fired, all evaluated


def test_unevaluated_section_lists_only_the_rule_that_could_not_run(ctx):
    _write(ctx, [flow(port=5900)])  # no exposure graph (lightweight mode): L006 is unknown, B002 fired
    outcomes = list(run(ctx).values())
    assert {o.rule_id for o in outcomes} == {"B002", "L006"}
    (section,) = findings.unevaluated_section(outcomes, Language.EN, **_section_args())
    (table,) = section.blocks
    assert section.id == "findings" and [r[0] for r in table.rows] == ["L006"] and table.total_rows == 1
    assert "Not evaluated" in table.rows[0] and "exposure graph has not been computed" in " ".join(table.rows[0])


def test_closing_table_title_fits_an_xlsx_sheet_name():
    """Excel caps a sheet name at 31 characters; a longer title is shortened (with the whole title above the table).
    The closing table's own title is kept within the cap so its sheet is not one of those."""
    for lang in Language:
        assert len(tr(lang, "rpt_rules_tbl_unevaluated")) <= 31


def test_unevaluated_section_says_the_rules_did_not_run():
    for lang, said in ((Language.EN, "The rules were not evaluated"), (Language.ZH_TW, "規則未評估")):
        (section,) = findings.unevaluated_section([], lang, **_section_args(), evaluated=False)
        (table,) = section.blocks
        assert table.rows == () and said in table.empty_text


def test_a_rule_not_evaluated_is_never_a_finding():
    broken = RuleOutcome("B001", None, "", "", {}, error="RuntimeError: bad rule")
    assert findings.as_findings([broken], Language.EN) == ()


# ── stage 3b: a rule counts the flows the PCE gave a decision for; "did it happen" rules read every flow ─────────

def _not_blocked_rule_flows(decision):
    """One flow set that fires B001, B006, L002, L005 and L007 when its flows are not blocked."""
    return [flow(port=445, decision=decision),
            *(flow(src="jump", dst=f"t{i}", port=22, decision=decision) for i in range(4)),
            flow(port=137, proto=17, decision=decision),
            *(flow(dst="dc", port=389, src_app=f"A{i}", decision=decision) for i in range(4)),
            *(flow(port=1433, unmanaged_src=True, decision=decision) for _ in range(2))]


_NOT_BLOCKED = {"lateral_outbound_dst": 3, "discovery_protocol": 1, "identity_unique_src_app": 3,
                "unmanaged_critical": 2}


def test_flows_without_a_decision_do_not_count_as_not_blocked(tmp_path):
    """B001, B006, L002, L005 and L007 counted every flow whose decision was not "blocked" — the ones the PCE gave
    no decision for among them. They count the allowed and the potentially blocked."""
    fired = {"B001", "B006", "L002", "L005", "L007"}
    seen = configured_ctx(tmp_path / "pb")
    _write(seen, _not_blocked_rule_flows("potentially_blocked"))
    assert fired <= set(run(seen, **_NOT_BLOCKED))  # the same flows with a decision fire all five
    undecided = configured_ctx(tmp_path / "unknown")
    _write(undecided, _not_blocked_rule_flows("unknown"))
    assert not fired & set(run(undecided, **_NOT_BLOCKED))


def test_b001_total_is_the_allowed_and_the_potentially_blocked(ctx):
    _write(ctx, [flow(port=445), flow(port=445, decision="potentially_blocked"), flow(port=445, decision="unknown")])
    p = run(ctx)["B001"].params
    assert (p["n_total"], p["n_allowed"], p["n_pb"]) == (2, 1, 1)  # the total was 3, more than its two parts


def test_b004_counts_decided_flows_from_unmanaged_sources(ctx):
    _write(ctx, [flow(port=443, unmanaged_src=True) for _ in range(3)] +
           [flow(port=443, unmanaged_src=True, unmanaged_dst=True, decision="unknown") for _ in range(5)])
    o = run(ctx, unmanaged_connection=2)["B004"]
    assert o.params["n_flows"] == 3
    assert "B004" not in run(ctx, unmanaged_connection=3)  # the 5 without a decision do not take it over
    (f,) = [x for x in findings.as_findings([o], Language.EN)]
    assert f.what.startswith("3 flows with a decision came from unmanaged sources")
    assert findings.as_findings([o], Language.ZH_TW)[0].what.startswith("有判定的流量中有 3 筆來自非受管來源")


def test_b005_coverage_is_a_share_of_the_decided_flows(ctx):
    _write(ctx, [flow(port=443)] + [flow(port=443, decision="potentially_blocked") for _ in range(3)] +
           [flow(port=443, decision="unknown") for _ in range(6)])
    o = run(ctx)["B005"]
    assert o.params["coverage_pct"] == "25.0" and o.params["n_flows"] == 4  # 1 of 4, not 1 of 10
    assert findings.as_findings([o], Language.EN)[0].what.startswith(
        "By flow records, only 25.0% of 4 flow records with a decision")
    assert findings.as_findings([o], Language.ZH_TW)[0].what.startswith(
        "依流量紀錄筆數計算，4 筆有判定的流量紀錄中只有 25.0%")


def test_b005_does_not_fire_without_a_decided_flow(ctx):
    _write(ctx, [flow(port=443, decision="unknown") for _ in range(6)])
    assert "B005" not in run(ctx)  # a share of nothing is not 0% coverage


def test_rules_about_what_happened_read_flows_without_a_decision_too(ctx):
    """B007 (one account, many destinations), B008 (byte outliers), B009 (across environments) and L001 (cleartext
    protocols) ask whether something happened, not what the policy decided: unchanged."""
    _write(ctx, [flow(dst=f"t{i}", port=22, user="CORP\\alice", decision="unknown") for i in range(3)] +
           [flow(port=23, decision="unknown")] +
           [flow(port=9000, src_env="Dev", dst_env="Prod", decision="unknown") for _ in range(3)] +
           [flow(dst=f"q{i}", port=8443, bytes_=1000, decision="unknown") for i in range(20)] +
           [flow(dst="big", port=8443, bytes_=50 * 1024 * 1024, decision="unknown")])
    got = run(ctx, user_destination=2, cross_env_connection=2)
    assert got["B007"].severity is Severity.HIGH and got["B008"].params["n_outliers"] == 1
    assert got["B009"].params["n_flows"] == 3 and got["L001"].params["n_flows"] == 1


def test_a_multicast_address_is_said_to_be_no_host(ctx):
    """6.19.0 reader test (.135): 239.255.255.250 led a list of destination hosts to move to Full. A multicast
    address is a group of devices, and a report says so wherever it names one; any other address stays as it is."""
    from illumio_ops.services.hosts import display_names
    said = "239.255.255.250 (multicast: a group of devices, not one host)"
    assert host_name({}, "ip:239.255.255.250", Language.EN) == said
    assert host_name({}, "ip:ff02::fb", Language.ZH_TW) == "ff02::fb（多播位址：送給一群設備，不是一台主機）"
    assert host_name({}, "ip:10.0.0.5", Language.EN) == "10.0.0.5"
    assert display_names(ctx, {"ip:239.255.255.250", "ip:10.0.0.5"}, lang=Language.EN) == {
        "ip:239.255.255.250": said, "ip:10.0.0.5": "10.0.0.5"}


# ── 6.19.3: the rules that read a port as a service, or count the hosts a host could move on to, keep to
# destinations inside the estate (a public address no workload holds: the far end picks the port) ─────────────────

def _to(public, i=0, **kw):
    return flow(unmanaged_dst=True, dst_ip=f"47.93.146.{i + 1}", **kw) if public else flow(dst=f"t{i}", **kw)


_PORT_READ = {
    "B001": lambda p: [_to(p, port=445)],
    "B002": lambda p: [_to(p, port=5938)],
    "B003": lambda p: [_to(p, port=22, decision="potentially_blocked")],
    "B006": lambda p: [_to(p, i, src="jump", port=22) for i in range(3)],
    "B007": lambda p: [_to(p, i, port=22, user="CORP\\alice") for i in range(3)],
    "L001": lambda p: [_to(p, port=23)],
    "L002": lambda p: [_to(p, port=5353, proto=17)],
    "L003": lambda p: [_to(p, port=3306, src_app=a) for a in ("A", "B", "C")],
    "L005": lambda p: [_to(p, port=88, src_app=a) for a in ("A", "B", "C")],
    "L007": lambda p: [_to(p, port=3306, unmanaged_src=True)],
    "L008": lambda p: [_to(p, port=22, decision="potentially_blocked")],
}


@pytest.mark.parametrize("rule", sorted(_PORT_READ))
def test_a_rule_reading_ports_or_counting_reachable_hosts_leaves_the_internet_out(tmp_path, rule):
    """Lab .106, 2026-12-02..12-08: B007 said one account reached 111,954 hosts, nearly all a BitTorrent client's
    peers; port 88 to a cloud server read as sign-in traffic. The same flows to hosts inside the estate fire."""
    fired = {}
    for public in (False, True):
        ctx = configured_ctx(tmp_path / str(public))
        _write(ctx, _PORT_READ[rule](public))
        fired[public] = rule in run(ctx, **_ALL_FIRE)
    assert fired == {False: True, True: False}


def test_a_port_list_cut_at_its_top_says_what_it_left_out(ctx):
    """6.19.2 reader test, .106: "these 305 flows' ports" listed five ports adding up to 304."""
    _write(ctx, [*(flow(dst=f"t{i}", port=port) for i, port in enumerate((445, 445, 3389, 135, 5985, 5986))),
                 flow(dst="t9", port=3389, proto=17)])
    o = run(ctx)["B001"]
    assert o.params["named_ports"].endswith(", 1 more port(s) (1)")


@pytest.mark.parametrize(("ports", "why"), [
    ([(1900, 17)], ("These protocols announce the devices and services on the local network, so anyone there can "
                    "list what to target without scanning.")),
    ([(1900, 17), (5353, 17), (137, 17)], ("Among them, NetBIOS, mDNS can be used to impersonate host names and "
                                           "capture account hashes, without any authentication.")),
])
def test_why_discovery_traffic_matters_names_only_the_protocols_seen(ctx, ports, why):
    """6.19.2 reader test, .135: only SSDP (1900/UDP) was seen, the finding explained NetBIOS, LLMNR and mDNS."""
    _write(ctx, [flow(dst=f"t{i}", port=port, proto=proto) for i, (port, proto) in enumerate(ports)])
    outcomes = list(run(ctx, discovery_protocol=1).values())
    finding = next(f for f in findings.as_findings(outcomes, Language.EN) if f.title == tr(
        Language.EN, BY_ID["L002"].name_key))
    assert finding.why == why
