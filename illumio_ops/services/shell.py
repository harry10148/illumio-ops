"""What every page's frame shows (UI redesign spec §3, §5): the mode in the interface's words, how collection is
going, the alerts nobody has marked as known, and whether the optional write key is set."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel

import illumio_ops
from illumio_ops.domain.alerting import FAILURES_TO_REPORT
from illumio_ops.domain.values import ChannelKind, CollectionMode
from illumio_ops.services.alerts.channels import enabled_channels
from illumio_ops.services.context import AppContext
from illumio_ops.store import alerts as alert_store
from illumio_ops.store import pauses
from illumio_ops.store.flowdb import ingest_state
from illumio_ops.store.job_health import list_health

TRAFFIC_JOB = "collect_traffic"
COLLECT_JOBS = (TRAFFIC_JOB, "collect_events", "collect_inventory")

Collection = Literal["ok", "degraded", "failing", "not_started", "no_pce", "off"]


class ShellStatus(BaseModel):
    mode: Literal["basic", "advanced"]  # basic: lightweight; advanced: alert or full (spec §5)
    collection_mode: CollectionMode
    collection: Collection
    new_alerts: int  # fired since the alerts page was last opened (purpose-led UI spec §6.1)
    write_key: bool
    pce_configured: bool     # the address, organization, API key and secret are set: until then nothing can be collected
    channels_on: bool        # at least one notification channel is turned on
    paused_until: datetime | None  # a maintenance window runs: alerts are recorded, not sent, until then
    pause_keeps_critical: bool     # and critical ones are sent all the same
    channels_failing: list[ChannelKind]  # enabled channels that did not take the last messages
    channels_partial: list[ChannelKind]  # enabled channels whose last message a recipient did not get
    version: str  # the product version (5.x showed it in /api/status)


def _collection(ctx: AppContext, mode: CollectionMode) -> Collection:
    """From each collector's latest cycle as its ingest state records it (a PCE refusal is recorded there and the job
    still ends without error) and from the job's own last run (an error the collector did not catch): none ran yet,
    all fine, some failing, or all failing. A run that ended well and left no state read nothing: without a PCE the jobs
    end at once, and a new install said "collection is fine" in green before it had one (6.30.0). Lightweight mode does not collect traffic, so a traffic run left from before
    a switch says nothing."""
    s = ctx.settings.current()
    if not s.pce.configured:
        return "no_pce"
    if not s.collection.enabled:  # what the last cycles did says nothing of now
        return "off"
    jobs = [j for j in COLLECT_JOBS if not (mode is CollectionMode.LIGHTWEIGHT and j == TRAFFIC_JOB)]
    with ctx.db() as conn:
        health = {h.job_id: h for h in list_health(conn) if h.job_id in jobs}
    with ctx.flows().connect() as conn:
        states = ingest_state.all_states(conn)
    seen, failing = 0, 0
    for job in jobs:
        h = health.get(job)
        st = states.get(job.removeprefix("collect_"))
        ran = (h is not None and h.last_ok is False) or (st is not None and (st.last_ok_at or st.last_error))
        if not ran:
            continue
        seen += 1
        if (h is not None and h.last_ok is False) or (st is not None and st.consecutive_failures > 0):
            failing += 1
    if seen == 0:
        return "not_started"
    if failing == 0:
        return "ok"
    return "failing" if failing == len(jobs) else "degraded"


def status(ctx: AppContext, *, now: datetime | None = None) -> ShellStatus:
    s = ctx.settings.current()
    mode = s.collection.mode
    with ctx.db() as conn:
        new = alert_store.count_new(conn, pce_url=s.pce.url, org_id=s.pce.org_id, after=alert_store.seen_at(conn))
        channels = alert_store.channel_state(conn)
        pause = pauses.running(conn, (now or datetime.now(UTC)).astimezone(UTC))
    trouble = [(ChannelKind(c), channels[c]) for c in enabled_channels(s.alerts.channels) if c in channels]
    return ShellStatus(mode="basic" if mode is CollectionMode.LIGHTWEIGHT else "advanced", collection_mode=mode,
                       collection=_collection(ctx, mode), new_alerts=new,
                       write_key=bool(s.pce.write_api_key and s.pce.write_api_secret),
                       pce_configured=s.pce.configured,
                       channels_on=any(c.enabled for _, c in s.alerts.channels),
                       paused_until=datetime.fromisoformat(pause["ends_at"]) if pause is not None else None,
                       pause_keeps_critical=pause is not None and bool(pause["keep_critical"]),
                       channels_failing=[c for c, st in trouble if st["consecutive_failures"] >= FAILURES_TO_REPORT],
                       channels_partial=[c for c, st in trouble if not st["consecutive_failures"] and st["last_error"]],
                       version=illumio_ops.__version__)
