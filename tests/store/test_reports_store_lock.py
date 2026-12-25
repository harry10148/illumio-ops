"""The reports job looks for forgotten schedules every 30 seconds (store/reports.py)."""
import sqlite3

from illumio_ops.store import reports as store
from illumio_ops.store.db import connect, migrate


def test_nothing_to_forget_takes_no_write_lock(tmp_path):
    path = tmp_path / "app.sqlite"
    conn = connect(path)
    migrate(conn)
    conn.execute("INSERT INTO report_schedule_state (schedule_id, last_due) VALUES ('kept', '2026-01-01T00:00:00+00:00')")
    conn.commit()
    writer = sqlite3.connect(path)
    writer.execute("BEGIN IMMEDIATE")  # another job's write, on a slow disk
    conn.execute("PRAGMA busy_timeout=50")
    store.forget_schedules_except(conn, ["kept"])
    writer.rollback()
    store.forget_schedules_except(conn, [])
    assert conn.execute("SELECT COUNT(*) FROM report_schedule_state").fetchone()[0] == 0
    conn.close()
    writer.close()
