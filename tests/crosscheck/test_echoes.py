"""The crosscheck leaves out echoes as the store does (domain/echo.py), by its own reading of the definition."""
from datetime import UTC, datetime, timedelta

from illumio_ops.crosscheck.kpis import Flow, without_echoes

T = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
DAYS = {("120.136.39.246", 53, 17): 30}


def _flow(src, dst, port, *, state="snapshot", decision="unknown", direction="inbound"):
    return Flow(direction=direction, src_ip=src, dst_ip=dst, src_href=None, dst_href=None, src_managed=False,
                dst_managed=False, port=port, proto=17, decision=decision, first=T, last=T + timedelta(minutes=1),
                connections=1, draft=None, state=state)


def test_the_mirror_of_a_dns_query_is_left_out():
    fwd = _flow("10.0.0.5", "120.136.39.246", 53, state="timed out", decision="potentially_blocked",
                direction="outbound")
    echo = _flow("120.136.39.246", "10.0.0.5", 5938)
    assert without_echoes([fwd, echo], lambda ip, port, proto: DAYS.get((ip, port, proto), 1)) == [fwd]


def test_a_store_without_port_days_leaves_everything_in():
    fwd = _flow("10.0.0.5", "120.136.39.246", 53, direction="outbound")
    echo = _flow("120.136.39.246", "10.0.0.5", 5938)
    assert without_echoes([fwd, echo], lambda ip, port, proto: 0) == [fwd, echo]
