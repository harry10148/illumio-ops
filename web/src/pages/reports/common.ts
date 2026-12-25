// Words for the report value domains, shared by the report pages.
import { useCallback, useEffect, useRef } from "react";

import { t } from "../../i18n";
import { focusSoon } from "../../shell/focus";
import type { Tone } from "../../components/ui";
import { formatDate } from "../../time";
import { splitList } from "../../typed";

export const TYPE_KEYS: Record<string, string> = {
  lateral_posture: "rpt_title_lateral_posture",
  new_connections: "rpt_title_new_connections",
  unmanaged_endpoints: "rpt_title_unmanaged",
  traffic: "rpt_title_traffic",
  security_risk: "rpt_title_security_risk",
  network_inventory: "rpt_title_network_inventory",
  app_summary: "rpt_title_app_summary",
  ven_status: "rpt_title_ven_status",
  audit: "rpt_title_audit",
  ransomware: "rpt_title_ransomware",
  readiness: "rpt_title_readiness",
  policy_usage: "rpt_title_policy_usage",
  // No template of its own since it became a chapter of policy usage: the name of the reports made before, and of
  // a schedule of the old type a settings file may still hold.
  rule_hit_count: "rpt_title_rule_hit_count",
  policy_diff: "rpt_title_policy_diff",
  policy_resolver: "rpt_title_policy_resolver",
  custom: "rpt_title_custom",
  weekly_overview: "rpt_title_weekly_overview",
  detections: "rpt_title_detections",
};
export const TYPE_DESC_KEYS: Record<string, string> = {
  lateral_posture: "gui_reports_desc_lateral_posture",
  new_connections: "gui_reports_desc_new_connections",
  unmanaged_endpoints: "gui_reports_desc_unmanaged",
  traffic: "gui_reports_desc_traffic",
  security_risk: "gui_reports_desc_security_risk",
  network_inventory: "gui_reports_desc_network_inventory",
  app_summary: "gui_reports_desc_app_summary",
  ven_status: "gui_reports_desc_ven_status",
  audit: "gui_reports_desc_audit",
  ransomware: "gui_reports_desc_ransomware",
  readiness: "gui_reports_desc_readiness",
  policy_usage: "gui_reports_desc_policy_usage",
  policy_diff: "gui_reports_desc_policy_diff",
  policy_resolver: "gui_reports_desc_policy_resolver",
  custom: "gui_reports_desc_custom",
  weekly_overview: "gui_reports_desc_weekly_overview",
  detections: "gui_reports_desc_detections",
};
export const STATUS_KEYS: Record<string, string> = {
  queued: "gui_reports_status_queued", running: "gui_reports_status_running",
  done: "gui_reports_status_done", failed: "gui_reports_status_failed",
};
export const STATUS_TONES: Record<string, Tone> = { queued: "info", running: "info", done: "ok", failed: "crit" };
export const EMAIL_KEYS: Record<string, string> = {
  sending: "gui_reports_email_sending", sent: "gui_reports_email_sent", failed: "gui_reports_email_failed",
  skipped_no_smtp: "gui_reports_email_skipped", interrupted: "gui_reports_email_interrupted",
};
export const LOOKBACK_CHOICES = ["1", "7", "14", "30", "90"];

/** The lookback choices a type can read: the flow reports stop at the flow retention (it is offered itself). */
export function lookbackChoices(max: number | null | undefined): string[] {
  if (max == null) return LOOKBACK_CHOICES;
  if (max < 1) return [];
  const kept = LOOKBACK_CHOICES.filter((d) => Number(d) <= max);
  return kept.includes(String(max)) ? kept : [...kept, String(max)];
}

/** As lookbackChoices, with a schedule's own lookback too when it is none of them (two days): never replaced unseen. */
export function lookbackOptions(max: number | null | undefined, current: number): string[] {
  const choices = lookbackChoices(max);
  const mine = String(current);
  return choices.includes(mine) || current < 1 ? choices : [...choices, mine].sort((a, b) => Number(a) - Number(b));
}

export function word(keys: Record<string, string>, value: string): string {
  const key = keys[value];
  return key ? t(key) : value;
}

/** "2026-10-20 – 2026-10-26": the period's end is exclusive. */
export function periodText(start: string, end: string, lang: string): string {
  void lang;
  // Stored in UTC (each end is 00:00 of a day in the display zone): read both in that zone, as the report itself does
  // (domain/report.py period_text); the end is exclusive, so the last day is the one just before it.
  const last = new Date(new Date(end).getTime() - 1).toISOString();
  return `${formatDate(start)} – ${formatDate(last)}`;
}

/** What was typed as recipients that is no mail address ("a@x.com；b@y.com" is two, split as typed): said at the box. */
export function notAddresses(text: string): string[] {
  return splitList(text).filter((r) => !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(r));
}

type Find = () => HTMLElement | null | undefined;

/** Where the focus goes once an action is through: its buttons are disabled while it runs, and a disabled one takes
 * none. Called during the action; done when `busy` is false again. */
export function useFocusWhenDone(busy: boolean): (find: Find) => void {
  const next = useRef<Find | null>(null);
  useEffect(() => {
    if (busy || !next.current) return;
    focusSoon(next.current);
    next.current = null;
  }, [busy]);
  return useCallback((find: Find) => { next.current = find; }, []);
}
