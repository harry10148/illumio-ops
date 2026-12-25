"""Bring a settings file written by an older v6 up to the current schema, in memory only.

validate_settings() calls upgrade() first, so the service, the rescue command, the 5.x
migrator and the installer preflight all read old files the same way. Nothing here writes
or logs: every step is a pure function of the file's data, run again on every load until
the upgraded shape reaches disk — on the next SettingsStore.update(), or at the service
start when a step changed something the operator made (SettingsStore.persist_upgrade,
which is also where what was changed is said, once).
"""
from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from illumio_ops.domain.alertpack import (
    ANOMALY_BATCH2,
    anomaly_rules,
    system_rule,
    unwatched_rules,
)
from illumio_ops.settings.schema import (
    DEFAULT_IDLE_MINUTES,
    SCHEMA_VERSION,
    default_alerts,
    default_collection,
    default_lateral,
    default_reports,
    default_siem,
)


class NewerSchema(Exception):
    """The file was written by a newer program than this one."""


def _v1_to_v2(data: dict[str, Any]) -> dict[str, Any]:
    data["collection"] = default_collection().model_dump(mode="json")
    return data


def _v2_to_v3(data: dict[str, Any]) -> dict[str, Any]:
    data["lateral"] = default_lateral().model_dump(mode="json")
    return data


def _v3_to_v4(data: dict[str, Any]) -> dict[str, Any]:
    # A v3 file is a v6 install, not a 5.x upgrade: the new default rules notify (spec §7 is about 5.x).
    data["alerts"] = default_alerts(notify_new_defaults=True).model_dump(mode="json")
    return data


def _v4_to_v5(data: dict[str, Any]) -> dict[str, Any]:
    # The anomaly detectors' settings (spec §6.5.8); what the file has stays as it is.
    fresh = default_lateral().model_dump(mode="json")
    lateral = data.setdefault("lateral", fresh)
    if isinstance(lateral, dict):
        for key, value in fresh.items():
            lateral.setdefault(key, value)
        if isinstance(lateral.get("detectors"), dict):
            for key, value in fresh["detectors"].items():
                lateral["detectors"].setdefault(key, value)
    # The anomaly rules join the pack recording only: an upgraded install turns each on (as for 5.x, spec §7).
    alerts = data.get("alerts")
    if isinstance(alerts, dict) and isinstance(alerts.get("rules"), list):
        have = {r.get("pack_key") for r in alerts["rules"] if isinstance(r, dict)}
        alerts["rules"] += [r.model_dump(mode="json") for r in anomaly_rules(notify=False) if r.pack_key not in have]
    return data


def _v5_to_v6(data: dict[str, Any]) -> dict[str, Any]:
    data["reports"] = default_reports().model_dump(mode="json")
    return data


def _v6_to_v7(data: dict[str, Any]) -> dict[str, Any]:
    # The findings rules' thresholds (P5b-1); the rest of the reports section stays as it is.
    reports = data.get("reports")
    if isinstance(reports, dict):
        reports.setdefault("rule_thresholds", default_reports().rule_thresholds.model_dump(mode="json"))
    return data


def _v7_to_v8(data: dict[str, Any]) -> dict[str, Any]:
    # "Events only" became "lightweight" (spec §6.4, 2026-10-29); every other mode stays as installed.
    collection = data.get("collection")
    if isinstance(collection, dict) and collection.get("mode") == "events_only":
        collection["mode"] = "lightweight"
    return data


def _v8_to_v9(data: dict[str, Any]) -> dict[str, Any]:
    data["siem"] = default_siem().model_dump(mode="json")  # P7: forwarding off until a destination is set
    # The SIEM backlog check joins the pack like the other system checks (it says nothing while SIEM is off).
    alerts = data.get("alerts")
    if isinstance(alerts, dict) and isinstance(alerts.get("rules"), list):
        have = {r.get("pack_key") for r in alerts["rules"] if isinstance(r, dict)}
        if "rule_system_siem_backlog" not in have:
            alerts["rules"].append(system_rule("rule_system_siem_backlog").model_dump(mode="json"))
    return data


def _v9_to_v10(data: dict[str, Any]) -> dict[str, Any]:
    # New connections with a public end are left out unless a destination says otherwise (user 2026-10-31).
    siem = data.get("siem")
    if isinstance(siem, dict) and isinstance(siem.get("destinations"), list):
        for d in siem["destinations"]:
            if isinstance(d, dict):
                d.setdefault("new_connection_internal_only", True)
    return data


def _v10_to_v11(data: dict[str, Any]) -> dict[str, Any]:
    # Detection leaves out connections with an end outside the estate (user 2026-10-31: the exclusion is for alerts).
    lateral = data.get("lateral")
    detectors = lateral.get("detectors") if isinstance(lateral, dict) else None
    if isinstance(detectors, dict):
        detectors.setdefault("exclude_public", True)
    return data


def _v11_to_v12(data: dict[str, Any]) -> dict[str, Any]:
    # The public-address exclusion moves from detection to the lateral alert rules (user 2026-10-31: the exclusion is
    # for alerts; the lateral page shows every detection). A file that left public ends out of detection leaves them
    # out of every lateral rule's alerts instead, so what was quiet stays quiet.
    lateral = data.get("lateral")
    detectors = lateral.get("detectors") if isinstance(lateral, dict) else None
    public = bool(detectors.pop("exclude_public", True)) if isinstance(detectors, dict) else True
    alerts = data.get("alerts")
    for rule in alerts.get("rules", []) if isinstance(alerts, dict) and isinstance(alerts.get("rules"), list) else []:
        if isinstance(rule, dict) and rule.get("type") == "lateral":
            rule.setdefault("exclude", {"public": True} if public else None)
    return data


def _v12_to_v13(data: dict[str, Any]) -> dict[str, Any]:
    # The second batch of anomaly detectors (spec §6.5.8 第二批): their thresholds; what the file has stays as it is.
    fresh = default_lateral().model_dump(mode="json")["detectors"]
    lateral = data.get("lateral")
    if isinstance(lateral, dict) and isinstance(lateral.get("detectors"), dict):
        for key, value in fresh.items():
            lateral["detectors"].setdefault(key, value)
    # Their rules join the pack recording only, as the first batch's did (v4 → v5); only these four: a first-batch
    # rule the operator deleted stays deleted (review).
    alerts = data.get("alerts")
    if isinstance(alerts, dict) and isinstance(alerts.get("rules"), list):
        have = {r.get("pack_key") for r in alerts["rules"] if isinstance(r, dict)}
        alerts["rules"] += [r.model_dump(mode="json") for r in anomaly_rules(notify=False)
                            if r.pack_key in ANOMALY_BATCH2 and r.pack_key not in have]
    return data


RHC_REPORT, USAGE_REPORT = "rule_hit_count", "policy_usage"
# The most days back the policy usage report reads when this step was written (services/reports/registry.py
# POLICY_USAGE_MAX_DAYS): a step is what one release did to a file, so the number is written here, not imported.
USAGE_MAX_DAYS = 30


@dataclass(frozen=True)
class ScheduleChange:
    """What a schedule-changing settings upgrade did to one report schedule."""
    id: str
    name: str
    converted: bool  # it made the Rule Hit Count report and makes the policy usage report now
    lookback_before: int
    lookback_after: int
    # (id, name) of the schedule it was the same as once converted, which stays in its place; None: this one stays
    same_as: tuple[str, str] | None
    old_type: str | None = None
    new_type: str | None = None
    retired: bool = False
    frequency: str | None = None
    formats: tuple[str, ...] = ()
    new_style: bool = False


def change_text(c: ScheduleChange) -> str:
    """One log line for one changed schedule: its name, the lookback before and after, whether it was removed as the
    same as another — and that the reports a removed one made stay its own. Names are printed escaped (repr)."""
    who = f"report schedule {c.name!r} ({c.id})"
    days = f"lookback {c.lookback_before} -> {c.lookback_after} days"
    kept = "the reports it made are kept (listed as from a deleted schedule)"
    if c.retired:
        return (f"settings upgraded: {who} for retired report {c.old_type!r} was removed; frequency {c.frequency!r}, "
                f"formats {c.formats!r}; {kept}")
    if c.new_style and c.same_as is not None and not c.converted:
        other = f"{c.same_as[1]!r} ({c.same_as[0]})"
        return f"settings upgraded: {who} was removed as the same as {other}; {kept}"
    if c.old_type is not None:
        if c.same_as is not None:
            other = f"{c.same_as[1]!r} ({c.same_as[0]})"
            return (f"settings upgraded: {who} changed from {c.old_type!r} to {c.new_type!r}, {days}; "
                    f"it is the same as {other}, so it was removed; {kept}")
        return f"settings upgraded: {who} changed from {c.old_type!r} to {c.new_type!r}, {days}"
    if c.same_as is None:
        return (f"settings upgraded: {who} made the Rule Hit Count report, now a chapter of the policy usage report; "
                f"it makes the policy usage report now, {days}")
    other = f"{c.same_as[1]!r} ({c.same_as[0]})"
    kept = "the reports it made are kept (listed as from a deleted schedule) and are not handed to the other schedule"
    if c.converted:
        return (f"settings upgraded: {who} made the Rule Hit Count report, now a chapter of the policy usage report; "
                f"as a policy usage schedule ({days}) it is the same as {other}, so it was removed; {kept}")
    return (f"settings upgraded: {who} was removed: it is the same as {other}, which made the Rule Hit Count report "
            f"and makes the policy usage report now; {kept}")


def _same(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """The same schedule but for its id and its name (a key one of them lacks reads as null)."""
    keys = (set(a) | set(b)) - {"id", "name"}
    return all(a.get(k) == b.get(k) for k in keys)


def _dedupe_schedules(out: list[Any], changed_ids: list[str]) -> tuple[list[Any], dict[str, tuple[str, str]]]:
    """Compare schedules changed by one step with the file's schedules, preserving the smaller id.

    Existing duplicates are not compared with one another. Malformed entries and duplicate ids are left for
    validation, as in the RHC migration.
    """
    removed: dict[str, tuple[str, str]] = {}
    for cid in changed_ids:
        if cid in removed:
            continue
        mine = next(s for s in out if isinstance(s, dict) and s.get("id") == cid)
        for other in out:
            if other is mine or not isinstance(other, dict) or not isinstance(other.get("id"), str) \
                    or other["id"] == cid or other["id"] in removed or not _same(mine, other):
                continue
            loser, winner = (mine, other) if other["id"] < cid else (other, mine)
            removed[loser["id"]] = (winner["id"], str(winner.get("name", "")))
            if loser is mine:
                break
    return [s for s in out if not (isinstance(s, dict) and s.get("id") in removed)], removed


def _merge_rhc_schedules(schedules: list[Any]) -> tuple[list[Any], list[ScheduleChange]]:
    """Rule Hit Count is a chapter of the policy usage report (UI redesign spec §9.2): each schedule for the old
    report becomes one for this, within the days it reads. A converted schedule that is then the same as another
    (id and name apart) is kept once — the one of the two with the smaller id stays; the other's reports already
    made stay its own. Two schedules that were the same before are not compared: the operator had both.
    Returns the new list (new dicts where one changed; the given ones are not touched) and what changed, in the
    order of the file. Pure, and nothing left to do on its own output."""
    out: list[Any] = []
    converted: list[str] = []
    before: dict[str, int] = {}
    for s in schedules:
        if isinstance(s, dict) and s.get("report_type") == RHC_REPORT and isinstance(s.get("id"), str):
            days = s.get("lookback_days")
            capped = min(days, USAGE_MAX_DAYS) if isinstance(days, int) and not isinstance(days, bool) else days
            out.append({**s, "report_type": USAGE_REPORT, "lookback_days": capped})
            converted.append(s["id"])
            before[s["id"]] = days if isinstance(days, int) else 0
        else:
            out.append(s)
    kept, removed = _dedupe_schedules(out, converted)
    changes = []
    for s in out:
        if not isinstance(s, dict) or not (s.get("id") in before or s.get("id") in removed):
            continue
        days = s.get("lookback_days")
        after = days if isinstance(days, int) else 0
        changes.append(ScheduleChange(id=s["id"], name=str(s.get("name", "")), converted=s["id"] in before,
                                      lookback_before=before.get(s["id"], after), lookback_after=after,
                                      same_as=removed.get(s["id"])))
    return kept, changes


def _v13_to_v14(data: dict[str, Any]) -> dict[str, Any]:
    reports = data.get("reports")
    if isinstance(reports, dict) and isinstance(reports.get("schedules"), list):
        reports["schedules"] = _merge_rhc_schedules(reports["schedules"])[0]
    return data


_MERGED_REPORT_TYPES = {
    "network_inventory": "traffic",
    "unmanaged_endpoints": "new_connections",
    "detections": "lateral_posture",
    "ransomware": "security_risk",
}
_RETIRED_REPORT_TYPE = "policy_resolver"


def _merge_retired_report_schedules(schedules: list[Any]) -> tuple[list[Any], list[ScheduleChange]]:
    """Rewrite schedules for reports merged in v17; leave malformed entries to schema validation."""
    out: list[Any] = []
    changed: list[str] = []
    removed: list[ScheduleChange] = []
    originals: dict[str, tuple[str, str]] = {}
    for schedule in schedules:
        if not isinstance(schedule, dict) or not isinstance(schedule.get("id"), str):
            out.append(schedule)
            continue
        report_type = schedule.get("report_type")
        sid = schedule["id"]
        if report_type == _RETIRED_REPORT_TYPE:
            removed.append(ScheduleChange(
                id=sid, name=str(schedule.get("name", "")), converted=False,
                lookback_before=0, lookback_after=0, same_as=None, old_type=report_type, retired=True,
                frequency=str(schedule.get("frequency", "")),
                formats=tuple(str(x) for x in schedule.get("formats", []))
                if isinstance(schedule.get("formats"), list) else (),
                new_style=True,
            ))
            continue
        new_type = _MERGED_REPORT_TYPES.get(report_type) if isinstance(report_type, str) else None
        if new_type is None:
            out.append(schedule)
            continue
        # Stored lookbacks are at most 90 days, and every destination accepts 90; no cap is needed here.
        out.append({**schedule, "report_type": new_type})
        changed.append(sid)
        originals[sid] = (str(report_type), new_type)
    kept, duplicates = _dedupe_schedules(out, changed)
    by_id = {s.get("id"): s for s in out if isinstance(s, dict) and isinstance(s.get("id"), str)}
    changes: list[ScheduleChange] = []
    retired_by_id = {c.id: c for c in removed}
    for schedule in schedules:
        if not isinstance(schedule, dict) or not isinstance(schedule.get("id"), str):
            continue
        sid = schedule["id"]
        if sid in retired_by_id:
            changes.append(retired_by_id[sid])
        elif sid in originals or sid in duplicates:
            before, after = originals.get(sid, (str(schedule.get("report_type", "")),
                                                 str(by_id.get(sid, {}).get("report_type", ""))))
            lookback = schedule.get("lookback_days")
            days = lookback if isinstance(lookback, int) and not isinstance(lookback, bool) else 0
            changes.append(ScheduleChange(
                id=sid, name=str(schedule.get("name", "")), converted=sid in originals,
                lookback_before=days, lookback_after=days, same_as=duplicates.get(sid),
                old_type=before, new_type=after, new_style=True,
            ))
    return kept, changes


def _v16_to_v17(data: dict[str, Any]) -> dict[str, Any]:
    """Upgrade merged report schedules without mutating the caller's settings tree."""
    out = copy.deepcopy(data)
    reports = out.get("reports")
    if isinstance(reports, dict) and isinstance(reports.get("schedules"), list):
        reports["schedules"] = _merge_retired_report_schedules(reports["schedules"])[0]
    return out


# The built-in "VEN missed heartbeats" rule as the pack made it up to 6.12.0 (domain/alertpack.py).
_HEARTBEAT_AS_SHIPPED = {"threshold": "count", "threshold_count": 3, "window_minutes": 30, "cooldown_minutes": 60,
                         "status": "all", "event_severity": "all", "match_fields": {},
                         "event_types": ["system_task.agent_missed_heartbeats_check"],
                         "throttle": {"count": 1, "period_minutes": 30}}


def _v14_to_v15(data: dict[str, Any]) -> dict[str, Any]:
    """The built-in heartbeat rule fires on each occurrence (the PCE sends one event for a VEN that stops answering;
    "3 in 30 minutes" never fired for one VEN). Only a rule still as the pack made it: one whose threshold, window,
    cooldown, rate limit, status or events were changed is the operator's, and is left as it is."""
    alerts = data.get("alerts")
    rules = alerts.get("rules") if isinstance(alerts, dict) else None
    if isinstance(rules, list):
        for r in rules:
            if (isinstance(r, dict) and r.get("pack_key") == "rule_agent_heartbeat"
                    and all(r.get(k) == v for k, v in _HEARTBEAT_AS_SHIPPED.items())):
                r.update(threshold="immediate", threshold_count=1, window_minutes=10)
    return data


def _v15_to_v16(data: dict[str, Any]) -> dict[str, Any]:
    # The check on the schedules' reports joins the pack like the other system checks (6.16.0): it says nothing
    # while no schedule's report goes wrong, and starts from the reports made after the upgrade.
    alerts = data.get("alerts")
    if isinstance(alerts, dict) and isinstance(alerts.get("rules"), list):
        have = {r.get("pack_key") for r in alerts["rules"] if isinstance(r, dict)}
        if "rule_system_report_failing" not in have:
            alerts["rules"].append(system_rule("rule_system_report_failing").model_dump(mode="json"))
    return data


def _v17_to_v18(data: dict[str, Any]) -> dict[str, Any]:
    # The five detectors no rule read get one each (6.21.0), recording only, as the earlier batches did. A rule may
    # say from which severity it sends (notify_min_severity); the rules there send as before.
    alerts = data.get("alerts")
    if isinstance(alerts, dict) and isinstance(alerts.get("rules"), list):
        have = {r.get("pack_key") for r in alerts["rules"] if isinstance(r, dict)}
        alerts["rules"] += [r.model_dump(mode="json") for r in unwatched_rules(notify=False) if r.pack_key not in have]
    return data


def _v18_to_v19(data: dict[str, Any]) -> dict[str, Any]:
    # The check on the notification channels joins the pack like the other system checks (6.27.0): it says nothing
    # while every channel takes the alerts.
    alerts = data.get("alerts")
    if isinstance(alerts, dict) and isinstance(alerts.get("rules"), list):
        have = {r.get("pack_key") for r in alerts["rules"] if isinstance(r, dict)}
        if "rule_system_channel_failing" not in have:
            alerts["rules"].append(system_rule("rule_system_channel_failing").model_dump(mode="json"))
    return data


def _v19_to_v20(data: dict[str, Any]) -> dict[str, Any]:
    # A sign-in nobody uses ends (6.29.0), and the check on certificates joins the pack like the other system checks.
    web = data.get("web")
    if isinstance(web, dict):
        web.setdefault("idle_timeout_minutes", DEFAULT_IDLE_MINUTES)
    alerts = data.get("alerts")
    if isinstance(alerts, dict) and isinstance(alerts.get("rules"), list):
        have = {r.get("pack_key") for r in alerts["rules"] if isinstance(r, dict)}
        if "rule_system_certificate_expiring" not in have:
            alerts["rules"].append(system_rule("rule_system_certificate_expiring").model_dump(mode="json"))
    return data


def _v20_to_v21(data: dict[str, Any]) -> dict[str, Any]:
    # Each notification channel says from which severity it takes alerts (6.32.0): every one, as before.
    alerts = data.get("alerts")
    channels = alerts.get("channels") if isinstance(alerts, dict) else None
    if isinstance(channels, dict):
        for channel in channels.values():
            if isinstance(channel, dict):
                channel.setdefault("min_severity", "low")
    return data


# source version -> function producing source version + 1
UPGRADES: dict[int, Callable[[dict[str, Any]], dict[str, Any]]] = {
    1: _v1_to_v2,
    2: _v2_to_v3,
    3: _v3_to_v4,
    4: _v4_to_v5,
    5: _v5_to_v6,
    6: _v6_to_v7,
    7: _v7_to_v8,
    8: _v8_to_v9,
    9: _v9_to_v10,
    10: _v10_to_v11,
    11: _v11_to_v12,
    12: _v12_to_v13,
    13: _v13_to_v14,
    14: _v14_to_v15,
    15: _v15_to_v16,
    16: _v16_to_v17,
    17: _v17_to_v18,
    18: _v18_to_v19,
    19: _v19_to_v20,
    20: _v20_to_v21,
}


def upgrade(data: Any) -> Any:
    """Return data at SCHEMA_VERSION; anything that is not an upgradable file passes through
    unchanged so validation reports it."""
    if not isinstance(data, dict):
        return data
    version = data.get("schema_version")
    if not isinstance(version, int) or isinstance(version, bool):
        return data
    if version > SCHEMA_VERSION:
        raise NewerSchema()
    if version == SCHEMA_VERSION:
        return data
    out = _upto(data, version, SCHEMA_VERSION)
    return data if out is None else out  # no path from this version: let validation report it


def _upto(data: dict[str, Any], version: int, target: int) -> dict[str, Any] | None:
    """A copy of `data` (at schema `version`) taken up to schema `target`; None when a step on the way is missing."""
    out = copy.deepcopy(data)
    while version < target:
        step = UPGRADES.get(version)
        if step is None:
            return None
        out = step(out)
        version += 1
        out["schema_version"] = version
    return out


def schedule_changes(data: Any) -> list[ScheduleChange]:
    """Collect schedule changes at each schedule-changing step the file will pass, in step order."""
    if not isinstance(data, dict):
        return []
    version = data.get("schema_version")
    if not isinstance(version, int) or isinstance(version, bool) or version > SCHEMA_VERSION:
        return []
    changes: list[ScheduleChange] = []
    for step_version, collect in ((13, _merge_rhc_schedules), (16, _merge_retired_report_schedules)):
        if version > step_version:
            continue
        at_step = _upto(data, version, step_version)
        reports = at_step.get("reports") if at_step is not None else None
        schedules = reports.get("schedules") if isinstance(reports, dict) else None
        if isinstance(schedules, list):
            changes.extend(collect(schedules)[1])
    return changes
