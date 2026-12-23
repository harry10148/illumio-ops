"""Where a destination starts (P7): when the SIEM page is saved, every enabled source of every enabled destination
gets its cursor at the newest record then — what is stored at that moment is history (spec §7), and nothing stored
after it is skipped, however long until the next run (Codex review: placing it at the first run skipped what came in
between). A source taken away, a destination turned off or removed, or SIEM turned off forgets its place."""
from __future__ import annotations

from loguru import logger

from illumio_ops.services.context import AppContext
from illumio_ops.services.siem.sources import SOURCES, cursor_sources, newest_id
from illumio_ops.store import alerts as alert_store
from illumio_ops.store import siem as store


def rewind_cursors(ctx: AppContext) -> None:
    """At a start: a flow store put back to an earlier copy (restore-previous.sh) gives ids again that a cursor has
    passed, and everything collected until they catch up would be skipped, by the SIEM and the alert rules. A cursor
    past the highest id its table ever gave goes back to that id."""
    with ctx.flows().connect() as conn:
        given = {r[0]: int(r[1]) for r in conn.execute("SELECT name, seq FROM sqlite_sequence")}
    tables = {"audit": "events", "detections": "detections", "detection_updates": "detection_rises",
              "new_connections": "new_connection_log"}
    with ctx.db() as conn:
        for (dest, source), cur in store.cursors(conn).items():
            top = given.get(tables.get(source, ""), 0)
            if source in tables and cur.last_id > top:
                store.start_cursor(conn, dest, source, pce_url=cur.pce_url, org_id=cur.org_id, last_id=top)
                logger.warning("SIEM {}: its place ({}) was past the flow store's newest ({}), which was put back to an "
                               "earlier copy; it goes on from there", source, cur.last_id, top)
        if alert_store.rewind_events(conn, given.get("events", 0)):
            logger.warning("the event alert rules go on from the flow store's newest event: it was put back to an earlier copy")


def place_new_cursors(ctx: AppContext) -> None:
    s = ctx.settings.current()
    pce = s.pce
    with ctx.db() as conn:
        have = store.cursors(conn)
    keep: dict[str, list[str]] = {}
    for d in s.siem.destinations:
        if not (s.siem.enabled and d.enabled):
            continue
        keep[d.id] = cursor_sources(d)
        for source in keep[d.id]:
            cur = have.get((d.id, source))
            if cur is None or (cur.pce_url, cur.org_id) != (pce.url, pce.org_id):
                last = cur.last_id if cur is not None and not SOURCES[source].pce_bound else newest_id(ctx, source)
                with ctx.db() as conn:
                    store.start_cursor(conn, d.id, source, pce_url=pce.url, org_id=pce.org_id, last_id=last)
    with ctx.db() as conn:
        for dest_id in {d for d, _ in have}:
            store.forget_destination(conn, dest_id, keep.get(dest_id, []))
