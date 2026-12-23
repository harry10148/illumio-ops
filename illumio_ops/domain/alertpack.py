"""The best-practice rule pack: 5.x's built-in rules (src/config.py _best_practice_rules, 5.x 035f7519), the
system checks 5.x ran as its watchdog and data-loss meta-alerts, and the three lateral-movement rules spec
§6.5.2 turns on by default. A pack rule's id comes from its key, so "add what is missing" can tell which
are there."""
from __future__ import annotations

import hashlib

from illumio_ops.domain.alertrules import (
    AlertRule,
    EventRule,
    LateralRule,
    SystemRule,
    Throttle,
    TrafficRule,
)
from illumio_ops.domain.filter import EndpointFilter, FlowCondition
from illumio_ops.domain.values import (
    DetectorKind,
    PolicyDecision,
    Severity,
    SystemCheck,
    ThresholdType,
)

# (key, event types, threshold, count, window, cooldown, status, throttle (count, minutes) or None)
_EVENTS: tuple[tuple[str, str, ThresholdType, int, int, int, str, tuple[int, int] | None], ...] = (
    ("rule_agent_tampering", "agent.tampering", ThresholdType.IMMEDIATE, 1, 10, 30, "all", None),
    ("rule_agent_suspend", "agent.suspend", ThresholdType.IMMEDIATE, 1, 10, 30, "all", None),
    ("rule_agent_clone", "agent.clone_detected", ThresholdType.IMMEDIATE, 1, 10, 30, "all", None),
    # Each occurrence: the PCE sends one event for a VEN that stops answering, about a quarter of an hour after its
    # last heartbeat, and no second one (lab, 2026-11-15: a VM's network card disconnected for 30 minutes gave one
    # event at 17 minutes). "3 in 30 minutes", as it was, never fired for one VEN.
    ("rule_agent_heartbeat", "system_task.agent_missed_heartbeats_check", ThresholdType.IMMEDIATE, 1, 10, 60, "all",
     (1, 30)),
    ("rule_agent_offline", "system_task.agent_offline_check", ThresholdType.IMMEDIATE, 1, 10, 60, "all", None),
    ("rule_lost_agent", "lost_agent.found", ThresholdType.IMMEDIATE, 1, 10, 60, "all", None),
    ("rule_login_failed", "user.sign_in,user.login", ThresholdType.COUNT, 5, 10, 30, "failure", (1, 15)),
    ("rule_api_auth_failed", "request.authentication_failed", ThresholdType.COUNT, 5, 10, 30, "all", (1, 15)),
    ("rule_policy_fail", "agent.refresh_policy", ThresholdType.IMMEDIATE, 1, 10, 30, "failure", None),
    ("rule_ruleset_change", "rule_set.create,rule_set.update,rule_set.delete", ThresholdType.IMMEDIATE, 1, 10, 60,
     "all", None),
    ("rule_policy_provision", "sec_policy.create", ThresholdType.IMMEDIATE, 1, 10, 60, "all", None),
    ("rule_api_authz_failed", "request.authorization_failed", ThresholdType.COUNT, 3, 10, 30, "all", (1, 15)),
    ("rule_api_key_change", "api_key.create,api_key.delete", ThresholdType.IMMEDIATE, 1, 10, 60, "all", None),
    ("rule_sec_rule_change", "sec_rule.create,sec_rule.update,sec_rule.delete", ThresholdType.IMMEDIATE, 1, 10, 60,
     "all", None),
    ("rule_bulk_unpair", "workloads.unpair,agents.unpair", ThresholdType.IMMEDIATE, 1, 10, 60, "all", None),
    ("rule_auth_settings_change", "authentication_settings.update", ThresholdType.IMMEDIATE, 1, 10, 60, "all", None),
)
# Security-state changes worth a fixed high severity; the other event rules follow the event's own severity.
_HIGH = frozenset({"rule_agent_tampering", "rule_agent_clone", "rule_agent_suspend", "rule_lost_agent",
                   "rule_bulk_unpair", "rule_auth_settings_change", "rule_api_key_change"})
_SYSTEM: tuple[tuple[str, SystemCheck, Severity], ...] = (
    ("rule_system_pce_health", SystemCheck.PCE_HEALTH, Severity.HIGH),
    ("rule_system_collection_failing", SystemCheck.COLLECTION_FAILING, Severity.HIGH),
    ("rule_system_data_loss", SystemCheck.DATA_LOSS, Severity.HIGH),
    ("rule_system_job_failing", SystemCheck.JOB_FAILING, Severity.HIGH),
    ("rule_system_disk_low", SystemCheck.DISK_LOW, Severity.MEDIUM),
    ("rule_system_siem_backlog", SystemCheck.SIEM_BACKLOG, Severity.MEDIUM),
    ("rule_system_report_failing", SystemCheck.REPORT_FAILING, Severity.MEDIUM),
    ("rule_system_channel_failing", SystemCheck.CHANNEL_FAILING, Severity.HIGH),
    ("rule_system_certificate_expiring", SystemCheck.CERTIFICATE_EXPIRING, Severity.HIGH),
)
# Minutes between two alerts about the same thing. A broken channel's own are kept for it too: hourly, a day's outage
# would hand it 24 of them once it works again.
# A certificate is said again when it gets closer (domain.alerting CERTIFICATE_STAGES), and weekly in between.
_SYSTEM_COOLDOWN = {"rule_system_channel_failing": 240, "rule_system_certificate_expiring": 10_080}
# Lateral rules leave out detections with a source, or only targets, outside the estate: internet scans of a firewall's
# public address and connections out are not lateral movement (user 2026-10-31; the lateral page still shows them).
NORTH_SOUTH = EndpointFilter(public=True)
_LATERAL: tuple[tuple[str, DetectorKind], ...] = (
    ("rule_lateral_fanout", DetectorKind.FANOUT),
    ("rule_lateral_new_admin", DetectorKind.NEW_ADMIN_CONNECTION),
    ("rule_lateral_cross_env", DetectorKind.CROSS_ENV),
)
# Anomalies in allowed traffic (spec §6.5.8); a new process and off-hours activity are low and are left to the focus
# list, and a new port on a known pair alerts only when it is a new listener (medium).
ANOMALY: tuple[tuple[str, tuple[DetectorKind, ...]], ...] = (
    ("rule_anomaly_peer", (DetectorKind.PEER_DEVIATION,)),
    ("rule_anomaly_volume", (DetectorKind.VOLUME_SURGE,)),
    ("rule_anomaly_account_source", (DetectorKind.ACCOUNT_NEW_SOURCE,)),
    ("rule_anomaly_tool", (DetectorKind.SUSPICIOUS_TOOL,)),
    ("rule_anomaly_directory", (DetectorKind.AUTH_TO_NON_DC, DetectorKind.NEW_DC_CLIENT, DetectorKind.DIRECTORY_SURGE)),
    ("rule_anomaly_direction", (DetectorKind.DIRECTION_REVERSAL,)),
    ("rule_anomaly_pair_port", (DetectorKind.NEW_PAIR_PORT,)),
    ("rule_anomaly_quiet", (DetectorKind.QUIET_HOST_WAKES,)),
    ("rule_anomaly_staging", (DetectorKind.DATA_STAGING,)),
)
# The second batch (spec §6.5.8 第二批): what the v12 → v13 settings upgrade adds.
ANOMALY_BATCH2 = frozenset({"rule_anomaly_direction", "rule_anomaly_pair_port", "rule_anomaly_quiet",
                            "rule_anomaly_staging"})
# The detectors no rule read until 6.21.0: their findings were on the detection page only, a high one too (lab .106: an
# account on management ports to ten hosts, from 2026-12-01 on, never alerted). Sent when high, recorded when medium:
# the pivot chain alone makes some 30 medium ones a week there. Without a rule on purpose: new_process and off_hours
# (always low).
UNWATCHED: tuple[tuple[str, DetectorKind], ...] = (
    ("rule_lateral_account_fanout", DetectorKind.ACCOUNT_FANOUT),
    ("rule_lateral_initiator", DetectorKind.UNEXPECTED_INITIATOR),
    ("rule_lateral_pivot_chain", DetectorKind.PIVOT_CHAIN),
    ("rule_lateral_blocked_surge", DetectorKind.BLOCKED_SURGE),
    ("rule_lateral_non_admin", DetectorKind.NON_ADMIN_GROUP),
)
HIGH_BLOCKED = "rule_high_blocked"

PACK_KEYS: frozenset[str] = frozenset(
    {k for k, *_ in _EVENTS} | {k for k, *_ in _SYSTEM} | {k for k, _ in _LATERAL} | {k for k, _ in ANOMALY}
    | {k for k, _ in UNWATCHED}
    | {HIGH_BLOCKED})


def pack_rule_id(key: str) -> str:
    return hashlib.md5(key.encode(), usedforsecurity=False).hexdigest()


def best_practice_rules(*, notify_new_defaults: bool) -> tuple[AlertRule, ...]:
    """notify_new_defaults applies to the lateral-movement and anomaly rules only: an install upgraded from 5.x
    records them without sending until the operator turns each on (spec §7)."""
    out: list[AlertRule] = []
    for key, types, threshold, count, window, cooldown, status, throttle in _EVENTS:
        out.append(EventRule(
            type="event", id=pack_rule_id(key), name="", pack_key=key, enabled=True, notify=True,
            severity=Severity.HIGH if key in _HIGH else None, cooldown_minutes=cooldown,
            throttle=Throttle(count=throttle[0], period_minutes=throttle[1]) if throttle else None,
            event_types=tuple(types.split(",")), status=status, event_severity="all", match_fields={},
            threshold=threshold, threshold_count=count, window_minutes=window))
    out.append(TrafficRule(
        type="traffic", id=pack_rule_id(HIGH_BLOCKED), name="", pack_key=HIGH_BLOCKED, enabled=True, notify=True,
        severity=Severity.MEDIUM, cooldown_minutes=30, throttle=Throttle(count=1, period_minutes=15),
        condition=FlowCondition(decisions=(PolicyDecision.BLOCKED,)), threshold_connections=25, window_minutes=10))
    for key, *_ in _SYSTEM:
        out.append(system_rule(key))
    for key, detector in _LATERAL:
        out.append(LateralRule(type="lateral", id=pack_rule_id(key), name="", pack_key=key, enabled=True,
                               notify=notify_new_defaults, severity=None, cooldown_minutes=0, throttle=None,
                               detectors=(detector,), min_severity=Severity.MEDIUM, critical_assets_only=False,
                               exclude=NORTH_SOUTH))
    out += unwatched_rules(notify=notify_new_defaults)
    out += anomaly_rules(notify=notify_new_defaults)
    return tuple(out)


def unwatched_rules(*, notify: bool) -> list[AlertRule]:
    """The rules of UNWATCHED. The v17 → v18 settings upgrade adds them recording only (notify False)."""
    return [LateralRule(type="lateral", id=pack_rule_id(key), name="", pack_key=key, enabled=True, notify=notify,
                        severity=None, cooldown_minutes=0, throttle=None, detectors=(detector,),
                        min_severity=Severity.MEDIUM, notify_min_severity=Severity.HIGH, critical_assets_only=False,
                        exclude=NORTH_SOUTH)
            for key, detector in UNWATCHED]


def anomaly_rules(*, notify: bool) -> list[AlertRule]:
    """The anomaly rules (spec §6.5.8). The v4 → v5 settings upgrade adds them recording only (notify False)."""
    return [LateralRule(type="lateral", id=pack_rule_id(key), name="", pack_key=key, enabled=True, notify=notify,
                        severity=None, cooldown_minutes=0, throttle=None, detectors=detectors,
                        min_severity=Severity.MEDIUM, critical_assets_only=False, exclude=NORTH_SOUTH)
            for key, detectors in ANOMALY]


def system_rule(key: str) -> AlertRule:
    """One system rule of the pack by its key (an upgrade adds a system check the file does not have yet)."""
    for k, check, severity in _SYSTEM:
        if k == key:
            return SystemRule(type="system", id=pack_rule_id(k), name="", pack_key=k, enabled=True, notify=True,
                              severity=severity, cooldown_minutes=_SYSTEM_COOLDOWN.get(k, 60), throttle=None,
                              check=check)
    raise KeyError(key)
