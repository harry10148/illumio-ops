"""Every report type that reads traffic says where the period's records went (reports/method.py), read from the
document it builds, not from which function its builder calls."""
from datetime import timedelta

import pytest

from illumio_ops.domain.values import IngestSource, Language
from illumio_ops.i18n import translate
from illumio_ops.services.reports.registry import specs
from illumio_ops.store.flowdb import ingest_state
from tests.services.reports.test_counting_method import START, _connection
from tests.services.reports.test_traffic import _write
from tests.services.reports.test_visibility_section import _build, ctx  # noqa: F401 - the fixture

TRAFFIC_TYPES = sorted((t for t, s in specs().items() if s.needs_traffic or s.own_traffic), key=lambda t: t.value)


def _said(doc) -> tuple[str, ...]:
    return (*doc.data_quality, *doc.caveats)


@pytest.mark.parametrize("rt", TRAFFIC_TYPES, ids=lambda t: t.value)
def test_every_traffic_report_accounts_for_the_records(ctx, rt):  # noqa: F811 - the fixture
    _write(ctx, _connection())
    with ctx.flows().connect() as conn:
        ingest_state.add_coverage(conn, IngestSource.TRAFFIC, START - timedelta(days=7), START + timedelta(days=7))
        conn.commit()
    want = translate(Language.EN, "rpt_quality_records", {"records": "4", "counted": "1", "other_end": "1",
                                                           "copies": "1", "echoes": "1"})
    assert want in _said(_build(ctx, rt))


def test_the_types_read_are_the_ones_expected():
    assert {t.value for t in TRAFFIC_TYPES} >= {"traffic", "unmanaged_endpoints", "new_connections", "lateral_posture",
                                                 "weekly_overview", "custom", "readiness"}


def test_the_weekly_overview_says_its_new_connections_before_the_rejudged_days_are_the_old_count(ctx):  # noqa: F811
    """It reads the flows table, judged again, and the new-connection log, which keeps the old count before the first
    day judged again: a week reaching before that day says so, as the new-connections report does."""
    from illumio_ops.domain.values import ReportType
    from illumio_ops.services.reports import method
    from illumio_ops.store.flowdb.db import db_day
    from illumio_ops.store.flowdb.echo import counting_change

    _write(ctx, _connection())
    with ctx.flows().connect() as conn:
        ingest_state.add_coverage(conn, IngestSource.TRAFFIC, START - timedelta(days=7), START + timedelta(days=7))
        conn.execute("INSERT INTO counting_change (version, changed_at, settled_at, from_day) VALUES "
                     "('6.18.0', '2026-10-01T00:00:00.000+00:00', '2026-10-01T00:00:00.000+00:00', ?)",
                     (db_day(START + timedelta(days=2)),))
        conn.commit()
        ch = counting_change(conn)
    note, caveat = method.old_days_lines(ch, Language.EN)
    doc = _build(ctx, ReportType.WEEKLY_OVERVIEW)
    assert note in doc.data_quality and caveat in doc.caveats
