"""Echoes: an ingested record mirroring another with its ends swapped, told by a VEN's record of the connection or,
without one, by which end's port recurs."""
from datetime import UTC, datetime, timedelta

from illumio_ops.domain.echo import EchoRow, echoes, service_score

T = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
DAYS = {("120.136.39.246", 53, 17): 30, ("10.0.0.5", 5938, 17): 1, ("10.0.0.5", 4253, 17): 1,
        ("10.0.0.9", 11255, 17): 20, ("8.8.4.4", 51413, 17): 3}
TOPS: dict = {}


def _days(ip, port, proto):
    d = DAYS.get((ip, port, proto), 1)
    return service_score(d, TOPS.get((ip, proto), 40), port)


def _row(key, src, dst, port, *, proto=17, ingest=True, blocked=False, at=T):
    return EchoRow(key=key, src_ip=src, dst_ip=dst, port=port, proto=proto, ingest=ingest, blocked=blocked,
                   first=at, last=at + timedelta(minutes=1))


def test_the_dns_servers_records_to_the_hosts_client_ports_are_echoes():
    rows = [_row("fwd", "10.0.0.5", "120.136.39.246", 53, ingest=False),
            _row("e1", "120.136.39.246", "10.0.0.5", 5938), _row("e2", "120.136.39.246", "10.0.0.5", 4253)]
    assert echoes(rows, _days) == {"e1", "e2"}


def test_a_listening_port_that_recurs_more_keeps_its_record():
    # A BitTorrent host: peers reach its listening port, it reaches theirs; the side whose port recurs is the service.
    rows = [_row("in", "8.8.4.4", "10.0.0.9", 11255), _row("out", "10.0.0.9", "8.8.4.4", 51413)]
    assert echoes(rows, _days) == {"out"}


def test_neither_recurring_more_keeps_both():
    rows = [_row("a", "10.1.1.1", "10.2.2.2", 3389), _row("b", "10.2.2.2", "10.1.1.1", 5901)]
    assert echoes(rows, _days) == set()


def test_a_vens_record_is_never_an_echo_nor_one_of_an_address_to_itself():
    # lab .106: an idle VEN's snapshots of pce.lab.local to itself, a proxy's, an SSH server's were judged echoes
    rows = [_row("fwd", "10.0.0.5", "120.136.39.246", 53, ingest=False),
            _row("ven", "120.136.39.246", "10.0.0.5", 5938, ingest=False),
            _row("self-a", "10.0.0.7", "10.0.0.7", 8443), _row("self-b", "10.0.0.7", "10.0.0.7", 53)]
    assert echoes(rows, _days) == set()


def test_an_ingested_copy_of_a_vens_connection_is_no_echo():
    # the gateway exported what the VEN reported: the copy is the connection's (domain/flows.py), whatever scores more
    rows = [_row("ven", "10.0.0.5", "120.136.39.246", 5938, ingest=False),
            _row("copy", "10.0.0.5", "120.136.39.246", 5938),
            _row("back", "120.136.39.246", "10.0.0.5", 53)]
    assert "copy" not in echoes(rows, _days)


def test_the_other_way_of_a_vens_connection_is_an_echo_whatever_scores_more():
    # the VEN saw 10.0.0.5 open 8.8.4.4:51413; the ingested record the other way is its reply, though 11255 recurs
    rows = [_row("ven", "10.0.0.9", "8.8.4.4", 51413, ingest=False), _row("reply", "8.8.4.4", "10.0.0.9", 11255)]
    assert echoes(rows, _days) == {"reply"}
    rows[0] = _row("ven", "10.0.0.9", "8.8.4.4", 51413, ingest=False, at=T + timedelta(hours=2))
    assert echoes(rows, _days) == set()  # not at the same time: the ports decide, and 11255 is the service


def test_a_connection_a_ven_reported_blocked_proves_no_reply():
    # blocked: no reply ever came back, so an ingested record the other way is a connection of its own
    rows = [_row("ven", "10.0.0.9", "8.8.4.4", 51413, ingest=False, blocked=True),
            _row("other", "8.8.4.4", "10.0.0.9", 11255)]
    assert echoes(rows, _days) == set()


def test_a_long_lived_client_port_loses_a_tie_to_a_port_below_the_ephemeral_ones():
    # lab .106: a tunnel client's UDP 33970, its busiest port every day, against the tunnel server's 7844, the
    # server's busiest on the days it was reached: alike against their hosts, the client port is the ephemeral one
    DAYS.update({("192.168.20.32", 33970, 17): 31, ("198.41.192.57", 7844, 17): 13})
    TOPS.update({("192.168.20.32", 17): 31, ("198.41.192.57", 17): 13})
    try:
        rows = [_row("out", "192.168.20.32", "198.41.192.57", 7844), _row("reply", "198.41.192.57", "192.168.20.32", 33970)]
        assert echoes(rows, _days) == {"reply"}
    finally:
        for k in [("192.168.20.32", 33970, 17), ("198.41.192.57", 7844, 17)]:
            DAYS.pop(k)
        TOPS.clear()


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


def test_a_port_scores_against_its_hosts_busiest_port_then_below_the_ephemeral_ones_then_by_days():
    assert service_score(2, 2, 443) > service_score(10, 37, 14438)  # a server's one port over a gateway's client port
    assert service_score(2, 2, 51820) > service_score(10, 37, 443)  # the share decides before the port's range
    assert service_score(13, 13, 7844) > service_score(31, 31, 33970)  # alike: below the ephemeral ports first
    assert service_score(37, 37, 443) > service_score(1, 1, 443)  # alike in both: the one seen on more days
    assert service_score(0, 0, 40000) == 0


def test_the_mirror_is_a_record_of_its_own_not_a_ports_span():
    # the server's port seen hours before and after, never while the candidate was: no mirror
    rows = [_row("before", "10.0.0.5", "120.136.39.246", 53, at=T - timedelta(hours=5)),
            _row("after", "10.0.0.5", "120.136.39.246", 53, at=T + timedelta(hours=5)),
            _row("e1", "120.136.39.246", "10.0.0.5", 5938)]
    assert echoes(rows, _days) == set()
    rows.append(_row("during", "10.0.0.5", "120.136.39.246", 53, at=T + timedelta(minutes=5)))
    assert echoes(rows, _days) == {"e1"}
