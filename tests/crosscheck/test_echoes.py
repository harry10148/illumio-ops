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


def test_the_crosscheck_reads_the_rule_as_the_store_does():
    """Its own reading of domain/echo.py: the same records give the same echoes, mirror windows included."""
    import random

    from illumio_ops.domain.echo import EchoRow, echoes
    rng = random.Random(7)
    ips = ["10.0.0.5", "120.136.39.246", "10.0.0.9"]
    flows = []
    for _ in range(300):
        src, dst = rng.sample(ips, 2)
        at = T + timedelta(minutes=rng.randrange(0, 600))
        f = _flow(src, dst, rng.choice([53, 443, 5938, 4253, 11255, 51413]),
                  state=rng.choice(["snapshot", "snapshot", "timed out"]),
                  decision=rng.choice(["unknown", "unknown", "allowed"]))
        flows.append(Flow(**{**f.__dict__, "first": at, "last": at + timedelta(minutes=rng.randrange(0, 30))}))
    days = {(ip, p, 17): rng.randrange(0, 40) for ip in ips for p in (53, 443, 5938, 4253, 11255, 51413)}
    score = lambda ip, port, proto: days.get((ip, port, proto), 0)  # noqa: E731
    rows = [EchoRow(key=i, src_ip=f.src_ip, dst_ip=f.dst_ip, port=f.port, proto=f.proto, state=f.state,
                    decision=f.decision, first=f.first, last=f.last) for i, f in enumerate(flows)]
    store = echoes(rows, score)
    kept = without_echoes(flows, score)
    assert [i for i, f in enumerate(flows) if i not in store] == [flows.index(f) for f in kept]
    assert store  # the sample holds echoes at all
