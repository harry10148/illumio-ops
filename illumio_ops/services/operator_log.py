"""The operator log (6.28.0): who did what to this product, when, from where, how it ended, and what changed. Until then
a sign-in, a rule turned off or an emptied address list left no trace at all. Every state-changing operation of the API
is recorded in one place (web.app), so a new one is too without being told; the rescue commands and the service's own
starts record themselves. Nobody signed in can change or delete an entry: there is no operation for it, and how long
entries are kept is not a setting."""
from __future__ import annotations

import json
import threading
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from loguru import logger
from pydantic import BaseModel

from illumio_ops.services.context import AppContext
from illumio_ops.services.siem import guard as siem_guard
from illumio_ops.settings.schema import Settings
from illumio_ops.settings.secrets import LIST_SECRET_FIELDS, SECRET_FIELDS
from illumio_ops.siem.fit import clean, cut, fit_json
from illumio_ops.store import operator_log as store

KEEP = timedelta(days=400)  # over a year, as PCI DSS 10.5 asks
CHANGES_LIMIT = 20_000
SECRET = "********"
Outcome = Literal["done", "refused", "failed"]
Channel = Literal["web", "shell", "service"]

# Operations that only read or only try, though they are POSTs: not recorded.
READS = frozenset({
    "alert_rules.preview", "alert_rules.test", "alerts.explain", "alerts.mark_seen", "fleet.rate_check",
    "hosts.ransomware_allows", "lateral.compute", "lateral.simulate", "quarantine.preview", "rule_schedules.check",
    "system.logs.query", "system.pce.probe", "workbench.dimension", "workbench.predicted", "workbench.run"})
# What of a request is recorded when it is not the settings it changes (those are compared, before and after). A name
# not listed is not recorded: a field may hold a password.
DETAILS: Mapping[str, tuple[str, ...]] = {
    "alert_rules.evaluate_now": (), "alert_rules.reset_state": (), "alerts.mark_known": ("scope", "reason"),
    "alerts.note_add": (), "auth.login": (), "auth.logout": (), "auth.password": (), "auth.username": (),
    "custom_reports.add_section": ("report_id", "name", "title"), "custom_reports.delete": (),
    "custom_reports.remove_section": (), "custom_reports.rename": ("name",), "fleet.rate_apply": ("keys",),
    "hosts.tamper_note_add": ("key", "pattern", "process", "reason"), "hosts.tamper_note_remove": ("key",),
    "quarantine.apply": ("keys", "level", "acknowledge_no_policy"), "quarantine.remove": ("keys",),
    "report_schedules.run_now": (), "reports.bulk_delete": ("ids",), "reports.delete": (),
    "reports.generate": ("report_type", "period_from", "period_to", "lookback_days", "email", "recipients"), "rhc.enable": (),
    "rule_schedules.create": ("name", "href", "plan", "provision"), "rule_schedules.delete": (),
    "rule_schedules.pause": (), "rule_schedules.resume": (), "rule_schedules.update": ("plan", "provision"),
    "siem.destination.test": (), "siem.dlq.purge": ("ids", "destination_id", "older_than_days", "error"),
    "siem.dlq.resend": ("ids", "destination_id", "error"), "system.channels.test": ("channel",),
    "system.channels.test_all": (), "system.collection.backfill": ("start", "end", "sources"),
    "system.collection.clear": (), "system.collection.retention_run": (), "system.lateral.known_delete": (),
    "system.tls.csr": ("cn", "san_dns", "san_ip"), "system.tls.import": (), "system.tls.renew": ()}
# Those whose record is the settings they changed.
SETTINGS_OPS = frozenset({
    "alert_rules.create", "alert_rules.delete", "alert_rules.pack", "alert_rules.update", "report_schedules.create",
    "report_schedules.delete", "report_schedules.update", "siem.settings.update", "system.channels.update",
    "system.collection.update", "system.display.update", "system.lateral.update", "system.pce.update",
    "system.reports.update", "system.security.update", "system.tls.update"})
SHELL_ACTIONS = ("rescue.reset_password", "rescue.clear_allowed_ips", "rescue.reset_tls")
SERVICE_ACTIONS = ("service.start",)
# Files taken out of the product, by the endpoint that hands them over.
DOWNLOADS: Mapping[str, str] = {"reports.download": "reports.download", "siem.export": "siem.dlq.export"}
# The groups the page filters by, each by the first part of its actions' names.
GROUPS: Mapping[str, tuple[str, ...]] = {
    "sign_in": ("auth",), "alerts": ("alerts", "alert_rules", "hosts"), "pce_writes": ("quarantine", "fleet", "rule_schedules", "rhc"),
    "reports": ("reports", "report_schedules", "custom_reports"), "siem": ("siem",), "system": ("system", "rescue", "service")}


class Change(BaseModel):
    field: str
    before: Any = None
    after: Any = None


class OperatorEntry(BaseModel):
    id: int
    at: datetime
    actor: str
    channel: Channel
    source_ip: str | None
    action: str
    action_key: str  # the i18n key of its name
    target: str | None
    outcome: Outcome
    reason: str | None
    changes: list[Change]
    changes_cut: bool


class OperatorLog(BaseModel):
    items: list[OperatorEntry]
    total: int
    page: int
    page_size: int
    kept_days: int


OUTCOME_KEYS: Mapping[Outcome, str] = {"done": "op_outcome_done", "refused": "op_outcome_refused",
                                       "failed": "op_outcome_failed"}


# The i18n key of each action's name.
ACTION_KEYS: Mapping[str, str] = {
    "alert_rules.create": "op_alert_rules_create", "alert_rules.delete": "op_alert_rules_delete",
    "alert_rules.evaluate_now": "op_alert_rules_evaluate_now", "alert_rules.pack": "op_alert_rules_pack",
    "alert_rules.reset_state": "op_alert_rules_reset_state", "alert_rules.update": "op_alert_rules_update",
    "alerts.mark_known": "op_alerts_mark_known", "alerts.note_add": "op_alerts_note_add", "auth.login":
    "op_auth_login", "auth.logout": "op_auth_logout", "auth.password": "op_auth_password", "auth.username":
    "op_auth_username", "custom_reports.add_section": "op_custom_reports_add_section", "custom_reports.delete":
    "op_custom_reports_delete", "custom_reports.remove_section": "op_custom_reports_remove_section",
    "custom_reports.rename": "op_custom_reports_rename", "fleet.rate_apply": "op_fleet_rate_apply",
    "hosts.tamper_note_add": "op_hosts_tamper_note_add", "hosts.tamper_note_remove": "op_hosts_tamper_note_remove",
    "quarantine.apply": "op_quarantine_apply", "quarantine.remove": "op_quarantine_remove", "report_schedules.create":
    "op_report_schedules_create", "report_schedules.delete": "op_report_schedules_delete", "report_schedules.run_now":
    "op_report_schedules_run_now", "report_schedules.update": "op_report_schedules_update", "reports.bulk_delete":
    "op_reports_bulk_delete", "reports.delete": "op_reports_delete", "reports.download": "op_reports_download",
    "reports.generate": "op_reports_generate", "rescue.clear_allowed_ips": "op_rescue_clear_allowed_ips",
    "rescue.reset_password": "op_rescue_reset_password", "rescue.reset_tls": "op_rescue_reset_tls", "rhc.enable":
    "op_rhc_enable", "rule_schedules.create": "op_rule_schedules_create", "rule_schedules.delete":
    "op_rule_schedules_delete", "rule_schedules.pause": "op_rule_schedules_pause", "rule_schedules.resume":
    "op_rule_schedules_resume", "rule_schedules.update": "op_rule_schedules_update", "service.start":
    "op_service_start", "siem.destination.test": "op_siem_destination_test", "siem.dlq.export": "op_siem_dlq_export",
    "siem.dlq.purge": "op_siem_dlq_purge", "siem.dlq.resend": "op_siem_dlq_resend", "siem.settings.update":
    "op_siem_settings_update", "system.channels.test": "op_system_channels_test", "system.channels.test_all":
    "op_system_channels_test_all", "system.channels.update": "op_system_channels_update", "system.collection.backfill":
    "op_system_collection_backfill", "system.collection.clear": "op_system_collection_clear",
    "system.collection.retention_run": "op_system_collection_retention_run", "system.collection.update":
    "op_system_collection_update", "system.display.update": "op_system_display_update", "system.lateral.known_delete":
    "op_system_lateral_known_delete", "system.lateral.update": "op_system_lateral_update", "system.pce.update":
    "op_system_pce_update", "system.reports.update": "op_system_reports_update", "system.security.update":
    "op_system_security_update", "system.tls.csr": "op_system_tls_csr", "system.tls.import": "op_system_tls_import",
    "system.tls.renew": "op_system_tls_renew", "system.tls.update": "op_system_tls_update"}


def action_key(action: str) -> str:
    """An entry of an older version can name an action that is no more: then its own name."""
    return ACTION_KEYS.get(action, action)


def actions() -> list[str]:
    """Every action an entry can name."""
    return sorted(ACTION_KEYS)


# ── what a request changed in the settings ───────────────────────────────────

_LIST_SECRETS = {f"{path}[].{leaf}" for path, leaf in LIST_SECRET_FIELDS}


def _label(item: Mapping[str, Any]) -> str:
    return str(item.get("pack_key") or item.get("name") or item.get("id"))


def _walk(old: Any, new: Any, path: str, kind: str, out: list[Change]) -> None:
    """kind: the path with a list's items as [] — what a secret is named by."""
    if old == new:
        return
    if kind in SECRET_FIELDS or kind in _LIST_SECRETS:
        out.append(Change(field=path, before=SECRET if old else None, after=f"{SECRET} (changed)" if new else None))
        return
    if isinstance(old, dict) and isinstance(new, dict):
        for key in [*old, *(k for k in new if k not in old)]:
            _walk(old.get(key), new.get(key), f"{path}.{key}" if path else key, f"{kind}.{key}" if kind else key, out)
        return
    items = [x for side in (old, new) if isinstance(side, list) for x in side]
    if items and all(isinstance(x, dict) and "id" in x for x in items):
        was = {x["id"]: x for x in old or []}
        now = {x["id"]: x for x in new or []}
        for key in [*was, *(k for k in now if k not in was)]:
            label = f"{path}[{_label(now.get(key) or was[key])}]"
            if key in was and key in now:
                _walk(was[key], now[key], label, f"{kind}[]", out)
            else:
                out.append(Change(field=label, before=_hidden(was.get(key), f"{kind}[]"), after=_hidden(now.get(key), f"{kind}[]")))
        return
    out.append(Change(field=path, before=_hidden(old, kind), after=_hidden(new, kind)))


def _hidden(value: Any, kind: str) -> Any:
    if value and (kind in SECRET_FIELDS or kind in _LIST_SECRETS):
        return SECRET
    if isinstance(value, dict):
        return {k: _hidden(v, f"{kind}.{k}") for k, v in value.items()}
    return [_hidden(v, f"{kind}[]") for v in value] if isinstance(value, list) else value


def settings_changes(before: Settings, after: Settings) -> list[Change]:
    out: list[Change] = []
    old, new = before.model_dump(mode="json"), after.model_dump(mode="json")
    for d in (old, new):
        d.pop("revision", None)
    _walk(old, new, "", "", out)
    return out


# ── recording ────────────────────────────────────────────────────────────────

# Entries of people not signed in (failed sign-ins) are bounded: anybody who reaches the page can make them.
STRANGERS_PER_MINUTE = 60
_strangers_lock = threading.Lock()
_strangers: list[float] = []


def _too_many_strangers() -> bool:
    now = time.monotonic()
    with _strangers_lock:
        _strangers[:] = [t for t in _strangers if t > now - 60]
        if len(_strangers) >= STRANGERS_PER_MINUTE:
            return True
        _strangers.append(now)
        return False


def record(ctx: AppContext, action: str, *, actor: str, channel: Channel = "web", source_ip: str | None = None,
           target: str | None = None, outcome: Outcome = "done", reason: str | None = None,
           changes: Sequence[Change] = (), stranger: bool = False) -> None:
    """Never raises: what was done is done. An entry that cannot be written goes to the log file as an error."""
    if stranger and _too_many_strangers():
        logger.warning("operator log: more than {} failed sign-ins in a minute; this one ({} from {}) is only here",
                       STRANGERS_PER_MINUTE, action, source_ip)
        return
    text, was_cut = fit_json([c.model_dump(mode="json") for c in changes], CHANGES_LIMIT)
    entry = store.Entry(at=datetime.now(UTC), actor=cut(clean(actor), 256)[0], channel=channel, source_ip=source_ip,
                        action=action, target=cut(clean(target), 500)[0] if target else None, outcome=outcome,
                        reason=cut(clean(reason), 200)[0] if reason else None,
                        changes_json=json.dumps({"changes": json.loads(text), "cut": was_cut}, ensure_ascii=False))
    try:
        with ctx.db() as conn:
            store.add(conn, entry)
    except Exception as exc:  # noqa: BLE001
        logger.error("operator log: {} by {} from {} ({}) could not be recorded: {}", action, entry.actor, source_ip,
                     outcome, type(exc).__name__)


def request_details(action: str, body: Any) -> list[Change]:
    if not isinstance(body, dict):
        return []
    return [Change(field=k, after=body[k]) for k in DETAILS.get(action, ()) if body.get(k) not in (None, "", [], {})]


# ── reading ──────────────────────────────────────────────────────────────────

def entry_of(row: Any) -> OperatorEntry:
    held = json.loads(row["changes_json"])
    return OperatorEntry(id=row["id"], at=datetime.fromisoformat(row["at"]), actor=row["actor"], channel=row["channel"],
                         source_ip=row["source_ip"], action=row["action"], action_key=action_key(row["action"]),
                         target=row["target"], outcome=row["outcome"],
                         reason=row["reason"], changes=[Change.model_validate(c) for c in held["changes"]],
                         changes_cut=bool(held["cut"]))


def query(ctx: AppContext, *, days: int, group: str | None, problems: bool, text: str | None, page: int,
          page_size: int, now: datetime | None = None) -> OperatorLog:
    at = (now or datetime.now(UTC)).astimezone(UTC)
    names = [a for a in actions() if a.split(".", 1)[0] in GROUPS[group]] if group else None
    with ctx.db() as conn:
        rows, total = store.page(conn, since=at - timedelta(days=days), actions=names, problems=problems,
                                 text=text, limit=page_size, offset=(page - 1) * page_size)
    return OperatorLog(items=[entry_of(r) for r in rows], total=total, page=page, page_size=page_size, kept_days=KEEP.days)


def run_retention(ctx: AppContext, *, now: datetime | None = None) -> int:
    cutoff = (now or datetime.now(UTC)).astimezone(UTC) - KEEP

    def unsent(after_id: int, _dest: object) -> int:
        with ctx.db() as conn:
            return store.count_before(conn, cutoff, after_id=after_id)
    dropped = siem_guard.expiring(ctx, "operations", unsent)
    with ctx.db() as conn:
        n = store.delete_before(conn, cutoff)
    siem_guard.record_dropped(ctx, dropped)
    return n
