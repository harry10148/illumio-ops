"""Echoes: a snapshot record mirroring another with its ends swapped is told by which end's port recurs."""
from datetime import UTC, datetime, timedelta

from illumio_ops.domain.echo import EchoRow, echoes, service_score

T = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
DAYS = {("120.136.39.246", 53, 17): 30, ("10.0.0.5", 5938, 17): 1, ("10.0.0.5", 4253, 17): 1,
        ("10.0.0.9", 11255, 17): 20, ("8.8.4.4", 51413, 17): 3}


def _days(ip, port, proto):
    return DAYS.get((ip, port, proto), 1)


def _row(key, src, dst, port, *, proto=17, state="snapshot", decision="unknown", at=T):
    return EchoRow(key=key, src_ip=src, dst_ip=dst, port=port, proto=proto, state=state, decision=decision,
                   first=at, last=at + timedelta(minutes=1))


def test_the_dns_servers_records_to_the_hosts_client_ports_are_echoes():
    rows = [_row("fwd", "10.0.0.5", "120.136.39.246", 53, state="timed out", decision="potentially_blocked"),
            _row("e1", "120.136.39.246", "10.0.0.5", 5938), _row("e2", "120.136.39.246", "10.0.0.5", 4253)]
    assert echoes(rows, _days) == {"e1", "e2"}


def test_a_listening_port_that_recurs_more_keeps_its_record():
    # A BitTorrent host: peers reach its listening port, it reaches theirs; the side whose port recurs is the service.
    rows = [_row("in", "8.8.4.4", "10.0.0.9", 11255), _row("out", "10.0.0.9", "8.8.4.4", 51413)]
    assert echoes(rows, _days) == {"out"}


def test_neither_recurring_more_keeps_both():
    rows = [_row("a", "10.1.1.1", "10.2.2.2", 3389), _row("b", "10.2.2.2", "10.1.1.1", 50123)]
    assert echoes(rows, _days) == set()


def test_a_record_with_a_decision_or_a_state_is_never_an_echo():
    rows = [_row("fwd", "10.0.0.5", "120.136.39.246", 53),
            _row("decided", "120.136.39.246", "10.0.0.5", 5938, decision="allowed"),
            _row("closed", "120.136.39.246", "10.0.0.5", 4253, state="closed")]
    assert echoes(rows, _days) == set()


def test_a_mirror_more_than_a_day_away_does_not_count():
    rows = [_row("fwd", "10.0.0.5", "120.136.39.246", 53, at=T - timedelta(days=3)),
            _row("e1", "120.136.39.246", "10.0.0.5", 5938)]
    assert echoes(rows, _days) == set()


def test_a_mirror_on_another_protocol_does_not_count():
    rows = [_row("fwd", "10.0.0.5", "120.136.39.246", 53, proto=6), _row("e1", "120.136.39.246", "10.0.0.5", 5938)]
    assert echoes(rows, _days) == set()


def test_icmp_is_never_an_echo():
    # ICMP has no port: the PCE says 0 or 1, which is no client port
    rows = [_row("fwd", "10.0.0.5", "120.136.39.246", 53), _row("ping", "120.136.39.246", "10.0.0.5", 0, proto=1),
            _row("ping6", "120.136.39.246", "10.0.0.5", 0, proto=58)]
    assert echoes(rows, _days) == set()


def test_a_port_scores_against_its_hosts_busiest_port_then_by_days():
    assert service_score(2, 2) > service_score(10, 37)   # a server's one port over a gateway's reused client port
    assert service_score(37, 37) > service_score(1, 1)   # alike, the one seen on more days
    assert service_score(0, 0) == 0


def test_the_mirror_is_a_record_of_its_own_not_a_ports_span():
    # the server's port seen hours before and after, never while the candidate was: no mirror
    rows = [_row("before", "10.0.0.5", "120.136.39.246", 53, at=T - timedelta(hours=5)),
            _row("after", "10.0.0.5", "120.136.39.246", 53, at=T + timedelta(hours=5)),
            _row("e1", "120.136.39.246", "10.0.0.5", 5938)]
    assert echoes(rows, _days) == set()
    rows.append(_row("during", "10.0.0.5", "120.136.39.246", 53, at=T + timedelta(minutes=5)))
    assert echoes(rows, _days) == {"e1"}
