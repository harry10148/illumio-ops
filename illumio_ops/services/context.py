"""AppContext: what every request handler and job needs, passed down explicitly."""
from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from illumio_ops.domain.alerting import CertificateFact
from illumio_ops.paths import InstallPaths
from illumio_ops.pce.client import PceClient, PceNotConfigured, client_from_settings
from illumio_ops.pce.rate_limit import RateLimiter
from illumio_ops.settings.schema import PceSettings, TlsSettings
from illumio_ops.settings.store import SettingsStore
from illumio_ops.store.db import ClosingConnection, connect
from illumio_ops.store.flowdb.db import FlowDb

if TYPE_CHECKING:
    from apscheduler.schedulers.background import BackgroundScheduler


@dataclass
class AppContext:
    paths: InstallPaths
    settings: SettingsStore
    # (pce settings, *, rate_limiter) -> client; tests swap in a fake PCE here.
    pce_factory: Callable[..., PceClient] = field(default=client_from_settings)
    # What the running listener was started with; None when not serving (tests, tools).
    # A difference from the current settings/certificate means a restart is needed.
    served_tls: TlsSettings | None = None
    served_cert_fingerprint: str | None = None
    served_cert_expires: datetime | None = None
    # What the daily certificate check found (services.certificates); empty until its first run, half a minute after a start.
    certificates: tuple[CertificateFact, ...] = ()
    flowdb: FlowDb | None = None
    # The one outbound PCE budget for the whole process (5.x had two that ignored each other).
    rate_limiter: RateLimiter | None = None
    scheduler: BackgroundScheduler | None = None
    # A throwaway store filled from the PCE for one period (services/ondemand.py): it holds that whole period
    # whatever the install's retention says, and its traffic counts as collected.
    ondemand: bool = False
    _app_db_held: sqlite3.Connection | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.flowdb is None:
            self.flowdb = FlowDb(self.paths.flows_db)
        if self.rate_limiter is None:
            self.rate_limiter = RateLimiter(self.settings.current().collection.rate_limit_per_minute)

    def db(self) -> sqlite3.Connection:
        return connect(self.paths.app_db, factory=ClosingConnection)  # `with ctx.db() as conn:` closes it

    def hold_app_db(self) -> None:
        """For the service: one idle connection to the application database, so that the one a writer closes is never
        the file's last (FlowDb keeps its own). SQLite then copies the log back into the database and deletes it: five
        disk syncs for one small write instead of two, all of them under the lock the other jobs wait for."""
        if self._app_db_held is None:
            held = sqlite3.connect(self.paths.app_db, check_same_thread=False)
            held.execute("SELECT count(*) FROM sqlite_master").fetchone()  # a read is what attaches it to the log
            self._app_db_held = held

    def release_app_db(self) -> None:
        """At the end of the service: closing the last connection puts the log away."""
        held, self._app_db_held = self._app_db_held, None
        if held is not None:
            held.close()

    def pce_write_client(self, pce: PceSettings | None = None) -> PceClient:
        """A client on the optional write key (Rule Hit Count, quarantine); PceNotConfigured when it is not set."""
        cfg = pce if pce is not None else self.settings.current().pce
        if not (cfg.write_api_key and cfg.write_api_secret):
            raise PceNotConfigured()
        return self.pce_factory(cfg.model_copy(update={"api_key": cfg.write_api_key,
                                                       "api_secret": cfg.write_api_secret}),
                                rate_limiter=self.rate_limiter)

    def traffic_floor(self, days: int, now: datetime) -> datetime:
        """Where kept traffic starts: `days` back from now, or nothing cut off in an on-demand store."""
        return datetime.min.replace(tzinfo=UTC) if self.ondemand else now - timedelta(days=days)

    def event_floor(self, days: int, now: datetime) -> datetime:
        """Where kept events start: as traffic_floor (a throwaway store holds what was loaded into it)."""
        return datetime.min.replace(tzinfo=UTC) if self.ondemand else now - timedelta(days=days)

    def flows(self) -> FlowDb:
        assert self.flowdb is not None  # set in __post_init__
        return self.flowdb

    def pce_client(self, pce: PceSettings | None = None) -> PceClient:
        """A client that spends the shared rate budget. Pass the settings snapshot the caller works
        from, so the client and everything checked against that snapshot (e.g. the flow database
        binding) refer to the same PCE even if the settings change meanwhile."""
        return self.pce_factory(pce if pce is not None else self.settings.current().pce,
                                rate_limiter=self.rate_limiter)
