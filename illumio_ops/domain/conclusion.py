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
    ReportType.POLICY_RESOLVER: "rpt_title_policy_resolver",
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
    ReportType.RANSOMWARE: "rpt_conclusion_ransomware",
    ReportType.READINESS: "rpt_conclusion_readiness",
    ReportType.POLICY_USAGE: "rpt_conclusion_policy_usage_hits",
    ReportType.POLICY_DIFF: "rpt_conclusion_policy_diff",
    ReportType.POLICY_RESOLVER: "rpt_conclusion_policy_resolver",
    ReportType.CUSTOM: "rpt_conclusion_custom",
    ReportType.WEEKLY_OVERVIEW: "rpt_conclusion_weekly_overview",
    ReportType.DETECTIONS: "rpt_conclusion_detections",
}
CONCLUSION_KPIS: Mapping[ReportType, tuple[str, ...]] = {
    ReportType.LATERAL_POSTURE: ("assets_reachable", "pivots", "cross_env", "new_detections"),
    ReportType.NEW_CONNECTIONS: ("new", "admin", "critical", "unmanaged_source", "unm_total", "unm_private",
                                "unm_public", "unm_admin_sources"),
    ReportType.TRAFFIC: ("critical_high_findings", "flows", "connections", "pb_connections", "sources", "destinations"),
    ReportType.SECURITY_RISK: ("maturity", "enforced_hosts_pct", "critical_high_findings"),
    ReportType.APP_SUMMARY: ("inbound_connections", "outbound_connections", "intra_connections", "allowed_pct"),
    ReportType.VEN_STATUS: ("managed", "online", "long_offline", "status_unknown", "sync_problems"),
    ReportType.AUDIT: ("total", "high_risk", "auth_failed", "authz_denied", "policy_provisions"),
    ReportType.RANSOMWARE: ("rated_hosts", "priority", "safe_to_block"),
    ReportType.READINESS: ("apps", "ready", "held_back", "predicted_blocked"),
    ReportType.POLICY_USAGE: ("rules", "used", "unused", "disabled", "no_rule", "rhc_hit", "rhc_zero"),
    ReportType.POLICY_DIFF: ("total", "rule_sets", "rules", "objects", "high"),
    ReportType.POLICY_RESOLVER: ("rules", "rulesets", "rows", "not_expanded", "no_address"),
    ReportType.CUSTOM: ("sections", "period"),
    ReportType.WEEKLY_OVERVIEW: ("critical_high_findings", "new_alerts", "vens_not_online", "pb_connections",
                                 "provisions"),
    ReportType.DETECTIONS: ("new_detections", "high_critical_detections", "detection_alerts", "failed_deliveries",
                            "known_alerts"),
}

# The three numbers a report's first page leads with (stage 3a), in the order shown. The closing step (finish) moves
# the ones the report has to the front; a missing one is filled from the numbers after. policy_resolver and custom
# have no row of numbers on a first page.
LEAD_KPIS: Mapping[ReportType, tuple[str, ...]] = {
    ReportType.WEEKLY_OVERVIEW: ("critical_high_findings", "vens_not_online", "pb_connections"),
    ReportType.DETECTIONS: ("new_detections", "high_critical_detections", "detection_alerts"),
    ReportType.SECURITY_RISK: ("maturity", "enforced_hosts_pct", "pb_flows"),
    ReportType.LATERAL_POSTURE: ("assets_reachable", "pivots", "new_detections"),
    ReportType.NEW_CONNECTIONS: ("new", "admin", "unm_admin_sources"),
    ReportType.TRAFFIC: ("critical_high_findings", "connections", "pb_connections"),
    ReportType.APP_SUMMARY: ("inbound_connections", "outbound_connections", "allowed_pct"),
    ReportType.VEN_STATUS: ("managed", "long_offline", "sync_problems"),
    ReportType.AUDIT: ("high_risk", "auth_failed", "policy_provisions"),
    ReportType.RANSOMWARE: ("rated_hosts", "priority", "safe_to_block"),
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
    ReportType.RANSOMWARE: (
        (CONCLUSION_KPIS[ReportType.RANSOMWARE], CONCLUSION_KEYS[ReportType.RANSOMWARE]),
        (("rated_hosts", "unprotected"), "rpt_conclusion_ransomware_unsorted"),  # no kept traffic to sort by
        ((), "rpt_conclusion_ransomware_none"),  # the analysis not run, or the PCE gives no rating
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
        (("pivots", "cross_env", "new_detections"), "rpt_conclusion_lateral_posture_no_assets"),  # none chosen
        (("new_detections",), "rpt_conclusion_lateral_posture_detections"),  # the exposure not computed yet
        (("assets_reachable", "pivots", "cross_env"), "rpt_conclusion_lateral_posture_no_detections"),
        (("pivots", "cross_env"), "rpt_conclusion_lateral_posture_no_assets_no_detections"),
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
    ),
    ReportType.DETECTIONS: (
        (("new_detections", "high_critical_detections", "detection_alerts", "failed_deliveries", "known_alerts"),
         CONCLUSION_KEYS[ReportType.DETECTIONS]),
        (("detection_alerts", "failed_deliveries", "known_alerts"), "rpt_conclusion_detections_lightweight"),
    ),
}


def _form(doc: ReportDocument) -> tuple[tuple[str, ...], str] | None:
    have = {k.key for k in doc.kpis if k.value is not None}
    if doc.report_type is ReportType.NEW_CONNECTIONS:
        return next((form for form in CONCLUSIONS[ReportType.NEW_CONNECTIONS] if set(form[0]) <= have), None)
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
    if doc.report_type is ReportType.NEW_CONNECTIONS:
        kpis = {k.key: k for k in doc.kpis}
        form = _form(doc)
        if form is None:
            needed = CONCLUSIONS[ReportType.NEW_CONNECTIONS][0][0]
            missing = [kpis[k] for k in needed if k in kpis and kpis[k].value is None]
            names = "、" if doc.lang.value == "zh_TW" else ", "
            missing_text = names.join(k.label for k in missing) or tr("rpt_conclusion_its_numbers", {})
            return tr("rpt_conclusion_incomplete_see_notes", {"title": doc.title,
                      "missing": missing_text,
                      "section": tr("rpt_data_quality_title", {})})
        return tr(form[1], {key: _value(kpis[key]) for key in form[0]})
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
