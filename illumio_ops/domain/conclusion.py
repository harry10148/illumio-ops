"""The one sentence a report opens with (UI redesign spec §6.5, §8): a fixed template per report type whose every
placeholder is one of that report's own key numbers (Kpi.key). A type may have shorter forms for when a number is
not there (CONCLUSIONS); when no form applies the sentence says which numbers are missing and why, never a 0. Custom reports have no key numbers: their sentence counts their sections.
A type that is no longer a report of its own (rule_hit_count: a chapter of policy usage, §9.2) has no entry here."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import tzinfo

from illumio_ops.domain.report import Kpi, ReportDocument, period_text
from illumio_ops.domain.values import ReportType

Translate = Callable[[str, dict[str, str]], str]

# Report titles are translated from these keys wherever a type's title is needed, including stored-history notes.
REPORT_TITLE_KEYS: Mapping[ReportType, str] = {
    ReportType.LATERAL_POSTURE: "rpt_title_lateral_posture",
    ReportType.NEW_CONNECTIONS: "rpt_title_new_connections",
    ReportType.UNMANAGED_ENDPOINTS: "rpt_title_unmanaged",
    ReportType.TRAFFIC: "rpt_title_traffic",
    ReportType.SECURITY_RISK: "rpt_title_security_risk",
    ReportType.NETWORK_INVENTORY: "rpt_title_network_inventory",
    ReportType.APP_SUMMARY: "rpt_title_app_summary",
    ReportType.VEN_STATUS: "rpt_title_ven_status",
    ReportType.AUDIT: "rpt_title_audit",
    ReportType.RANSOMWARE: "rpt_title_ransomware",
    ReportType.READINESS: "rpt_title_readiness",
    ReportType.POLICY_USAGE: "rpt_title_policy_usage",
    ReportType.POLICY_DIFF: "rpt_title_policy_diff",
    ReportType.CUSTOM: "rpt_title_custom",
    ReportType.WEEKLY_OVERVIEW: "rpt_title_weekly_overview",
    ReportType.DETECTIONS: "rpt_title_detections",
    ReportType.RULE_HIT_COUNT: "rpt_title_rule_hit_count",
}

CONCLUSION_KEYS: Mapping[ReportType, str] = {
    ReportType.LATERAL_POSTURE: "rpt_conclusion_lateral_posture",
    ReportType.NEW_CONNECTIONS: "rpt_conclusion_new_connections_merged",
    ReportType.TRAFFIC: "rpt_conclusion_traffic",
    ReportType.SECURITY_RISK: "rpt_conclusion_security_risk",
    ReportType.APP_SUMMARY: "rpt_conclusion_app_summary",
    ReportType.VEN_STATUS: "rpt_conclusion_ven_status",
    ReportType.AUDIT: "rpt_conclusion_audit",
    ReportType.READINESS: "rpt_conclusion_readiness",
    ReportType.POLICY_USAGE: "rpt_conclusion_policy_usage_hits",
    ReportType.POLICY_DIFF: "rpt_conclusion_policy_diff",
    ReportType.CUSTOM: "rpt_conclusion_custom",
    ReportType.WEEKLY_OVERVIEW: "rpt_conclusion_weekly_overview",
}
CONCLUSION_KPIS: Mapping[ReportType, tuple[str, ...]] = {
    ReportType.LATERAL_POSTURE: ("assets_reachable", "pivots", "cross_env", "new_detections",
                                 "high_critical_detections", "detection_alerts", "failed_deliveries", "known_alerts"),
    ReportType.NEW_CONNECTIONS: ("new", "admin", "critical", "unmanaged_source", "unm_total", "unm_private",
                                "unm_public", "unm_admin_sources"),
    ReportType.TRAFFIC: ("critical_high_findings", "flows", "connections", "pb_connections", "sources", "destinations"),
    ReportType.SECURITY_RISK: ("maturity", "enforced_hosts_pct", "critical_high_findings"),
    ReportType.APP_SUMMARY: ("inbound_connections", "outbound_connections", "intra_connections", "allowed_pct"),
    ReportType.VEN_STATUS: ("managed", "online", "not_online", "long_offline", "status_unknown", "sync_problems"),
    ReportType.AUDIT: ("total", "high_risk", "auth_failed", "authz_denied", "policy_provisions"),
    ReportType.READINESS: ("apps", "ready", "near", "partly", "held_back", "predicted_blocked"),
    ReportType.POLICY_USAGE: ("rules", "used", "unused", "disabled", "no_rule", "rhc_hit", "rhc_zero"),
    ReportType.POLICY_DIFF: ("total", "rule_sets", "rules", "objects", "high"),
    ReportType.CUSTOM: ("sections", "period"),
    ReportType.WEEKLY_OVERVIEW: ("critical_high_findings", "new_alerts", "vens_not_online", "pb_connections",
                                 "provisions"),
}

# The three numbers a report's first page leads with (stage 3a), in the order shown. The closing step (finish) moves
# the ones the report has to the front; a missing one is filled from the numbers after. custom
# have no row of numbers on a first page.
LEAD_KPIS: Mapping[ReportType, tuple[str, ...]] = {
    ReportType.WEEKLY_OVERVIEW: ("critical_high_findings", "vens_not_online", "pb_connections"),
    ReportType.SECURITY_RISK: ("maturity", "enforced_hosts_pct", "pb_connections"),
    ReportType.LATERAL_POSTURE: ("assets_reachable", "pivots", "new_detections"),
    ReportType.NEW_CONNECTIONS: ("new", "admin", "unm_admin_sources"),
    ReportType.TRAFFIC: ("critical_high_findings", "connections", "pb_connections"),
    ReportType.APP_SUMMARY: ("inbound_connections", "outbound_connections", "allowed_pct"),
    ReportType.VEN_STATUS: ("managed", "not_online", "sync_problems"),
    ReportType.AUDIT: ("high_risk", "auth_failed", "policy_provisions"),
    ReportType.READINESS: ("apps", "ready", "predicted_blocked"),
    ReportType.POLICY_USAGE: ("rules", "unused", "no_rule"),
    ReportType.POLICY_DIFF: ("total", "rules", "high"),
}


# The sentence forms of each type, in order: the first whose numbers the report all has (a value, not None) is the
# one used. A later form leaves out a number an unset optional setting, an analysis not yet run, or an unsupported
# PCE takes away (6.6.0: such a report still reads from its title to its end). The first form is the full sentence.
CONCLUSIONS: Mapping[ReportType, tuple[tuple[tuple[str, ...], str], ...]] = {
    **{t: ((CONCLUSION_KPIS[t], CONCLUSION_KEYS[t]),) for t in CONCLUSION_KEYS},
    ReportType.NEW_CONNECTIONS: (
        (CONCLUSION_KPIS[ReportType.NEW_CONNECTIONS], CONCLUSION_KEYS[ReportType.NEW_CONNECTIONS]),
        (("new", "admin", "unmanaged_source", "unm_total", "unm_private", "unm_public", "unm_admin_sources"),
         "rpt_conclusion_new_connections_no_critical_merged"),
    ),
    ReportType.APP_SUMMARY: (
        (CONCLUSION_KPIS[ReportType.APP_SUMMARY], CONCLUSION_KEYS[ReportType.APP_SUMMARY]),
        # none of the app's flows carries a decision: no share to say (the number's own note says why)
        (("inbound_connections", "outbound_connections", "intra_connections"), "rpt_conclusion_app_summary_no_share"),
    ),
    ReportType.POLICY_USAGE: (
        (CONCLUSION_KPIS[ReportType.POLICY_USAGE], CONCLUSION_KEYS[ReportType.POLICY_USAGE]),
        # no hit counts (Rule Hit Count off, not on this PCE, or the PCE did not give them): the sentence the
        # report had before their chapter joined it
        (("rules", "used", "unused", "disabled", "no_rule"), "rpt_conclusion_policy_usage"),
    ),
    ReportType.LATERAL_POSTURE: (
        (CONCLUSION_KPIS[ReportType.LATERAL_POSTURE], CONCLUSION_KEYS[ReportType.LATERAL_POSTURE]),
        (("pivots", "cross_env", "new_detections", "high_critical_detections", "detection_alerts",
          "failed_deliveries", "known_alerts"), "rpt_conclusion_lateral_posture_no_assets"),  # none chosen
        (("new_detections", "high_critical_detections", "detection_alerts", "failed_deliveries", "known_alerts"),
         "rpt_conclusion_lateral_posture_detections"),  # the exposure not computed yet
        (("assets_reachable", "pivots", "cross_env", "detection_alerts", "failed_deliveries", "known_alerts"),
         "rpt_conclusion_lateral_posture_exposure_alerts"),  # lightweight mode: no detection count to report
        (("pivots", "cross_env", "detection_alerts", "failed_deliveries", "known_alerts"),
         "rpt_conclusion_lateral_posture_no_assets_alerts"),  # no critical assets, lightweight mode
        (("detection_alerts", "failed_deliveries", "known_alerts"), "rpt_conclusion_lateral_posture_alerts"),
    ),
    ReportType.WEEKLY_OVERVIEW: (
        (CONCLUSION_KPIS[ReportType.WEEKLY_OVERVIEW], CONCLUSION_KEYS[ReportType.WEEKLY_OVERVIEW]),
        # no event at all in the period: no count of provisions (as the audit report gives none)
        (("critical_high_findings", "new_alerts", "vens_not_online", "pb_connections"),
         "rpt_conclusion_weekly_overview_no_events"),
        # the period's traffic could not be had from the PCE (or the period holds no flow): no traffic number
        (("new_alerts", "vens_not_online", "provisions"), "rpt_conclusion_weekly_overview_no_flows"),
        # (the findings are counted whenever there are flows, so the forms without them have no traffic number)
        (("new_alerts", "vens_not_online"), "rpt_conclusion_weekly_overview_alerts_vens"),
        # a new install: the inventory has not been collected, so nothing is known of the VENs
        (("critical_high_findings", "new_alerts", "pb_connections"), "rpt_conclusion_weekly_overview_no_vens"),
        (("new_alerts",), "rpt_conclusion_weekly_overview_alerts"),
    ),
}


# The few words a report's email subject gives after its title and dates: the first form whose numbers the report has.
BRIEFS: Mapping[ReportType, tuple[tuple[tuple[str, ...], str], ...]] = {
    ReportType.WEEKLY_OVERVIEW: ((("critical_high_findings", "vens_not_online"), "rpt_brief_weekly_overview"),
                                 (("new_alerts", "vens_not_online"), "rpt_brief_weekly_overview_no_flows"),
                                 (("critical_high_findings",), "rpt_brief_weekly_overview_no_vens"),
                                 (("new_alerts",), "rpt_brief_weekly_overview_alerts")),
    ReportType.SECURITY_RISK: ((("maturity", "critical_high_findings"), "rpt_brief_security_risk"),),
    ReportType.TRAFFIC: ((("critical_high_findings",), "rpt_brief_traffic"),),
    ReportType.LATERAL_POSTURE: ((("pivots", "high_critical_detections"), "rpt_brief_lateral_posture"),
                                 (("high_critical_detections",), "rpt_brief_lateral_posture_detections"),
                                 (("pivots", "detection_alerts"), "rpt_brief_lateral_posture_alerts")),
    ReportType.NEW_CONNECTIONS: ((("new", "admin"), "rpt_brief_new_connections"),),
    ReportType.APP_SUMMARY: ((("inbound_connections", "allowed_pct"), "rpt_brief_app_summary"),),
    ReportType.VEN_STATUS: ((("not_online", "sync_problems"), "rpt_brief_ven_status"),),
    ReportType.AUDIT: ((("high_risk", "policy_provisions"), "rpt_brief_audit"),),
    ReportType.READINESS: ((("apps", "ready"), "rpt_brief_readiness"),),
    ReportType.POLICY_USAGE: ((("rules", "unused"), "rpt_brief_policy_usage"),),
    ReportType.POLICY_DIFF: ((("total", "high"), "rpt_brief_policy_diff"),),
}


def brief(doc: ReportDocument, tr: Translate) -> str:
    """The report's numbers in a few words, or "" when it lacks them (or has none: a custom report)."""
    kpis = {k.key: k for k in doc.kpis if k.value is not None}
    for keys, message in BRIEFS.get(doc.report_type, ()):
        if set(keys) <= kpis.keys():
            return tr(message, {k: _value(kpis[k]) for k in keys})
    return ""


def _form(doc: ReportDocument) -> tuple[tuple[str, ...], str] | None:
    have = {k.key for k in doc.kpis if k.value is not None}
    return next((form for form in CONCLUSIONS[doc.report_type] if set(form[0]) <= have), None)


def incomplete(doc: ReportDocument) -> bool:
    """No sentence form applies: the report could not compute the numbers even its shortest sentence needs."""
    return doc.report_type is not ReportType.CUSTOM and _form(doc) is None


def _value(k: Kpi) -> str:
    v = k.value
    assert v is not None
    text = f"{v:,}" if isinstance(v, int) else f"{v:,.1f}"
    return text + ("%" if k.unit == "percent" else "")


def conclusion(doc: ReportDocument, tr: Translate, *, tz: tzinfo | None = None) -> str:
    """tz: the report's display zone (its dates as the cover shows them)."""
    if doc.report_type is ReportType.CUSTOM:
        return tr(CONCLUSION_KEYS[ReportType.CUSTOM], {"sections": f"{len(doc.sections):,}",
                                                      "period": period_text(doc.period_start, doc.period_end, tz)})
    kpis = {k.key: k for k in doc.kpis}
    form = _form(doc)
    if form is None:
        wanted = CONCLUSIONS[doc.report_type][0][0]
        missing = [kpis[w] for w in wanted if w in kpis and kpis[w].value is None]
        names = "、" if doc.lang.value == "zh_TW" else ", "
        reasons = [k.note.rstrip("。.") for k in missing if k.note]  # the sentence closes after the brackets
        # A number the report left out has no label here: the results it says are missing name it instead, and
        # the reader is sent to the data notes, which say why (a key such as "new_detections" is no word to read).
        what = list(dict.fromkeys([k.label for k in missing] + list(doc.findings_pending) + list(doc.findings_off)))
        if not what or not reasons:
            return tr("rpt_conclusion_incomplete_see_notes", {
                "title": doc.title, "missing": names.join(what) or tr("rpt_conclusion_its_numbers", {}),
                "section": tr("rpt_data_quality_title", {})})
        return tr("rpt_conclusion_incomplete", {"title": doc.title, "missing": names.join(what),
                                                "reasons": names.join(dict.fromkeys(reasons))})
    return tr(form[1], {w: _value(kpis[w]) for w in form[0]})
