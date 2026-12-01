"""Large, data-dependent SQL filters must stay below SQLite's expression-depth limit."""
import sqlite3
from datetime import UTC, datetime

from illumio_ops.domain.filter import FilterSpec, PortProto
from illumio_ops.services import flowsource
from illumio_ops.services.flowsource_anomaly import _port_clause, peer_destinations
from illumio_ops.services.reports.reads import port_clause
from tests.services.collect.conftest import configured_ctx


T0 = datetime(2026, 10, 20, tzinfo=UTC)
T1 = datetime(2026, 10, 25, tzinfo=UTC)


def _pairs(n=1100):
    return [(1000 + i, 6 if i % 2 == 0 else 17) for i in range(n)]


def _assert_port_sql(conn, clause, params, pairs):
    conn.execute("CREATE TABLE ports (port INTEGER, proto INTEGER)")
    conn.executemany("INSERT INTO ports VALUES (?, ?)", pairs + [(9999, 6)])
    assert conn.execute(f"SELECT port, proto FROM ports f WHERE {clause}", params).fetchall() == pairs


def test_flowsource_ports_sql_many_pairs_executes():
    conn = sqlite3.connect(":memory:")
    pairs = _pairs()
    clause, params = flowsource._ports_sql(pairs)
    _assert_port_sql(conn, clause, params, pairs)


def test_anomaly_port_clause_many_pairs_executes():
    conn = sqlite3.connect(":memory:")
    pairs = _pairs()
    clause, params = _port_clause(pairs)
    _assert_port_sql(conn, clause, params, pairs)


def test_report_port_clause_many_pairs_executes():
    conn = sqlite3.connect(":memory:")
    pairs = _pairs()
    clause, params = port_clause(pairs)
    _assert_port_sql(conn, clause, params, pairs)


def test_where_any_many_specs_executes():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE flows (is_primary, last_detected, first_detected)")
    spec = FilterSpec(start=T0, end=T1)
    where, params = flowsource._where_any(conn, [spec] * 1100)
    assert conn.execute(f"SELECT 1 FROM flows f WHERE {where}", params).fetchall() == []


def test_peer_destinations_many_port_filters_executes(tmp_path):
    ctx = configured_ctx(tmp_path)
    pairs = _pairs()
    with ctx.flows().connect() as conn:
        conn.executemany("INSERT INTO connection_baseline (src_key, dst_key, port, proto, first_seen, last_seen) "
                         "VALUES (?, ?, ?, ?, ?, ?)", [
            ("src", f"dst-{i}", port, proto, "2026-10-24T11:00:00.000+00:00", "2026-10-24T11:00:00.000+00:00")
            for i, (port, proto) in enumerate(pairs)])
    filters = [PortProto(port=port, proto=proto) for port, proto in pairs]
    assert peer_destinations(ctx, ["src"], ports=filters, before=T1) == {
        ("src", f"dst-{i}") for i in range(len(pairs))}
