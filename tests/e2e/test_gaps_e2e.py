"""What a page says it has no data for: the minutes since the last collection are not a gap, a late collection is."""
from datetime import UTC, datetime, timedelta

import pytest
from playwright.sync_api import expect

from illumio_ops.domain.values import DataOrigin
from illumio_ops.store.flowdb import ingest_state
from illumio_ops.store.flowdb.db import db_time
from illumio_ops.store.flowdb.flows import upsert_flows
from tests.e2e.conftest import sign_in
from tests.services.reports.test_findings import flow

DB = "/orgs/1/workloads/db"


def _collected_until(live_app, minutes_ago: int, *, missed: bool = False) -> None:
    now = datetime.now(UTC)
    with live_app.ctx.flows().connect() as conn:
        upsert_flows(conn, [flow(src="adm", dst="db", port=3389)], origin=DataOrigin.INGEST, now=now)
        conn.execute("UPDATE flows SET first_detected = ?, last_detected = ?",
                     (db_time(now - timedelta(hours=5)), db_time(now - timedelta(hours=4))))
        until = now - timedelta(minutes=minutes_ago)
        if missed:  # ten minutes nobody read, three hours ago
            ingest_state.add_coverage(conn, "traffic", now - timedelta(days=3), now - timedelta(hours=3))
            ingest_state.add_coverage(conn, "traffic", now - timedelta(hours=2, minutes=50), until)
        else:
            ingest_state.add_coverage(conn, "traffic", now - timedelta(days=3), until)
        ingest_state.add_coverage(conn, "events", now - timedelta(days=3), now - timedelta(minutes=9))
        conn.commit()


@pytest.mark.parametrize(("minutes", "missed", "said"), [(9, False, 0), (75, False, 1), (9, True, 1)])
def test_only_what_is_missing_is_called_missing(context, live_app, minutes, missed, said):
    _collected_until(live_app, minutes, missed=missed)
    page = context.new_page()
    sign_in(page, live_app.url)
    page.goto(f"{live_app.url}/investigate")
    page.wait_for_selector("[data-role=coverage]")
    expect(page.locator("[data-role=wb-gaps]")).to_have_count(said)
    if said:
        page.locator("[data-role=wb-gaps] summary").click()
        expect(page.locator("[data-role=wb-gaps] li")).to_have_count(1)  # the last nine minutes are not in the list either
    page.goto(f"{live_app.url}/hosts?key={DB}")
    page.wait_for_selector("[data-section=src_host]")
    page.wait_for_load_state("networkidle")
    expect(page.locator("main").get_by_text("no collected data")).to_have_count(said)
