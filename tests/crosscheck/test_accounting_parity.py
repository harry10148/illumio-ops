"""The report's record accounting (store/flowdb/echo.accounting) and the crosscheck's own reading of the same raw records
(crosscheck/kpis.py: without_echoes, pair) put every record in the same part: counted, the other end's VEN record, a
NetFlow repeat, an echo."""
import random
from datetime import UTC, datetime, timedelta

import pytest

from illumio_ops.crosscheck.kpis import pair, parse_flow, without_echoes
from illumio_ops.domain.flows import normalize_flow
from illumio_ops.domain.values import DataOrigin
from illumio_ops.store.flowdb import echo as echo_store
from illumio_ops.store.flowdb.db import FlowDb
from illumio_ops.store.flowdb.flows import judge_echo_backlog, upsert_flows

T = datetime(2026, 12, 7, 2, 0, tzinfo=UTC)
IPS = ["10.0.0.5", "10.0.0.9", "120.136.39.246", "8.8.4.4"]
PORTS = [53, 443, 5938, 11255, 51413, 33970]


def _raw(rng, i):
    src, dst = rng.sample(IPS, 2) if rng.random() > 0.03 else [rng.choice(IPS)] * 2
    ct = rng.choice(["flowlink", "flowlink", "flowlink", "server", "endpoint", None])
    snapshot = ct == "flowlink" or rng.random() < 0.2
    first = T + timedelta(seconds=i * 7 + rng.randrange(0, 5))  # distinct first times: no two share a record key
    last = first + timedelta(minutes=rng.randrange(0, 25))
    return {
        "src": {"ip": src}, "dst": {"ip": dst},
        "service": {"port": rng.choice(PORTS), "proto": rng.choice([6, 17]),
                    **({"process_name": "svc"} if ct in ("server", "endpoint") and rng.random() < 0.6 else {})},
        "policy_decision": "unknown" if ct == "flowlink" else rng.choice(["allowed", "potentially_blocked", "blocked"]),
        "flow_direction": rng.choice(["outbound", "inbound"]), "state": "snapshot" if snapshot else "closed",
        "timestamp_range": {"first_detected": first.strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "last_detected": last.strftime("%Y-%m-%dT%H:%M:%SZ")},
        "num_connections": 1, **({"client_type": ct} if ct else {}),
    }


@pytest.mark.parametrize("seed", [3, 5, 8])
def test_the_store_and_the_crosscheck_account_for_records_alike(tmp_path, seed):
    rng = random.Random(seed)
    raws = [_raw(rng, i) for i in range(600)]
    with FlowDb(tmp_path / "flows.sqlite").connect() as conn:
        upsert_flows(conn, [normalize_flow(r) for r in raws], origin=DataOrigin.INGEST, now=T + timedelta(days=1))
        echo_store.enqueue(conn, ["2026-12-07"])  # judged with the day's whole history, as the crosscheck reads it
        judge_echo_backlog(conn, seconds=None)
        conn.commit()
        acc = echo_store.accounting(conn, T - timedelta(days=1), T + timedelta(days=2))
        score = echo_store.recurrence(conn)
        assert conn.execute("SELECT COUNT(*) FROM flows").fetchone()[0] == len(raws)  # nothing merged by key
        flows = [f for f in (parse_flow(r) for r in raws) if f is not None]
        kept = without_echoes(flows, score)
    pairs = pair(kept)
    other_end = sum(1 for _, q in pairs if q is not None and not q.ingest)
    theirs = {"counted": len(pairs), "other_end": other_end, "copies": len(kept) - len(pairs) - other_end,
              "echoes": len(flows) - len(kept)}
    mine = {"counted": acc.counted, "other_end": acc.other_end, "copies": acc.copies, "echoes": acc.echoes}
    assert mine == theirs
    assert acc.unaccounted == 0 and acc.records == len(raws)
    assert all(mine.values())  # every part is exercised
