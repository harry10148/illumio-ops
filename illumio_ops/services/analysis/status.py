"""What the Settings › Lateral movement page shows beside the settings: the management ports in effect, the
labels to choose from, and how the analysis is doing."""
from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel

from illumio_ops.domain.lateral import PCE_ADMIN_MAX_PORTS, AdminPortSet
from illumio_ops.domain.values import DetectorKind, DetectorState, PortClass
from illumio_ops.services.analysis.context import load_lateral_context
from illumio_ops.services.context import AppContext
from illumio_ops.store.flowdb import analysis, ip_lists, labels, policy_objects

MAX_LABEL_VALUES = 500  # values listed per label key; more are said to exist


class AdminPortView(BaseModel):
    port: int
    proto: int | None
    name: str | None
    source: Literal["builtin", "pce", "added"]
    category: PortClass


class LabelChoice(BaseModel):
    key: str
    values: list[str]
    truncated: bool


class IpListChoice(BaseModel):
    href: str
    name: str


class SkippedPceService(BaseModel):
    name: str
    ports: int


class LabelGroupChoice(BaseModel):
    href: str
    name: str
    key: str  # the label key its members share


class ServiceChoice(BaseModel):
    href: str
    name: str


class ConditionChoices(BaseModel):
    """What a flow condition editor offers (alert rules, the reports filter): the inventory's labels and the PCE
    objects the last inventory read."""
    labels: list[LabelChoice]
    ip_lists: list[IpListChoice]
    label_groups: list[LabelGroupChoice]
    services: list[ServiceChoice]
    environment_key: str  # the label key that names an environment (System > Lateral movement)


def label_choices(known: set[tuple[str, str]]) -> list[LabelChoice]:
    by_key: dict[str, list[str]] = {}
    for k, v in sorted(known):
        by_key.setdefault(k, []).append(v)
    return [LabelChoice(key=k, values=vs[:MAX_LABEL_VALUES], truncated=len(vs) > MAX_LABEL_VALUES)
            for k, vs in sorted(by_key.items())]


def condition_choices(ctx: AppContext) -> ConditionChoices:
    with ctx.flows().connect() as conn:
        return ConditionChoices(
            labels=label_choices(labels.known_labels(conn)),
            ip_lists=[IpListChoice(href=h, name=n) for h, n in ip_lists.names(conn)],
            label_groups=[LabelGroupChoice(href=h, name=n, key=k) for h, n, k in policy_objects.label_group_names(conn)],
            services=[ServiceChoice(href=h, name=n) for h, n in policy_objects.service_names(conn)],
            environment_key=ctx.settings.current().lateral.environment_label_key)


class DetectorStatusView(BaseModel):
    detector: DetectorKind
    state: DetectorState
    reason_key: str | None
    params: dict[str, Any]


class StaleSelectorView(BaseModel):
    setting: Literal["critical_assets", "admin_groups"]
    key: str
    value: str


class LateralStatus(BaseModel):
    collected: bool
    baseline_days: float
    baseline_required: int
    baseline_backfilling: bool
    observation_days_used: int     # the graph looks back no further than the baseline keeps
    detect_last_ok_at: datetime | None
    detectors: list[DetectorStatusView]  # empty until the first detection run
    exposure_last_ok_at: datetime | None
    stale_selectors: list[StaleSelectorView]


class LateralOverview(BaseModel):
    effective_ports: list[AdminPortView]
    port_choices: list[AdminPortView]  # built in and from the PCE, whatever the settings leave out
    skipped_pce_services: list[SkippedPceService]  # too wide to use, also while the PCE's are left out
    pce_admin_max_ports: int
    label_choices: list[LabelChoice]
    ip_list_choices: list[IpListChoice]  # the PCE's active IP lists, for an alert rule's exclusion
    status: LateralStatus


def _when(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def detector_states(conn: Any) -> list[DetectorStatusView]:
    """Each detector's state as the last detection run left it; empty until the first run."""
    detect = analysis.get_run(conn, "detect")
    statuses = json.loads(detect["status_json"]) if detect is not None and detect["status_json"] else {}
    return [DetectorStatusView(detector=DetectorKind(s["detector"]), state=DetectorState(s["state"]),
                               reason_key=s.get("reason_key"), params=s.get("params") or {})
            for s in statuses.values()]


def _port_views(ports: AdminPortSet) -> list[AdminPortView]:
    return [AdminPortView(port=e.port, proto=e.proto, name=e.name, source=e.source, category=e.category)
            for e in ports.entries]


def lateral_overview(ctx: AppContext, *, now: datetime | None = None) -> LateralOverview:
    at = (now or datetime.now(UTC)).astimezone(UTC)
    lc = load_lateral_context(ctx, now=at)
    with ctx.flows().connect() as conn:
        detect, exposure = analysis.get_run(conn, "detect"), analysis.get_run(conn, "exposure")
        detectors = detector_states(conn)
        lists = ip_lists.names(conn)
    by_key: dict[str, list[str]] = {}
    for k, v in sorted(lc.known_labels):
        by_key.setdefault(k, []).append(v)
    return LateralOverview(
        effective_ports=_port_views(lc.admin_ports), port_choices=_port_views(lc.port_choices),
        skipped_pce_services=[SkippedPceService(name=name, ports=count)
                              for name, count in lc.port_choices.skipped_pce],
        pce_admin_max_ports=PCE_ADMIN_MAX_PORTS,
        label_choices=[LabelChoice(key=k, values=vs[:MAX_LABEL_VALUES], truncated=len(vs) > MAX_LABEL_VALUES)
                       for k, vs in sorted(by_key.items())],
        ip_list_choices=[IpListChoice(href=h, name=n) for h, n in lists],
        status=LateralStatus(
            collected=lc.collected, baseline_days=round(lc.baseline_days, 1), baseline_required=lc.baseline_required,
            baseline_backfilling=lc.baseline_backfilling,
            observation_days_used=min(lc.settings.observation_days, lc.baseline_required),
            detect_last_ok_at=_when(detect["last_ok_at"]) if detect is not None else None,
            detectors=detectors,
            exposure_last_ok_at=_when(exposure["last_ok_at"]) if exposure is not None else None,
            stale_selectors=[StaleSelectorView(setting=s, key=k, value=v) for s, k, v in lc.stale]))
