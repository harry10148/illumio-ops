// Two versions of one rule, said in the page's words: which parts differ, and for the state and the severity from
// what to what. Used where one version is about to replace the other (a conflict, putting the pack back).
import type { PackRule, RuleWrite } from "../../../api/generated";
import { t } from "../../../i18n";
import { SEVERITY_KEYS, word } from "../common";
import { stateOf, type State } from "./model";

type Rule = RuleWrite["rule"];

export function same(left: unknown, right: unknown): boolean {
  const normalize = (value: unknown): unknown => {
    if (Array.isArray(value)) return value.map(normalize);
    if (value && typeof value === "object") {
      const record = value as Record<string, unknown>;
      return Object.fromEntries(Object.keys(record).sort().map((key) => [key, normalize(record[key])]));
    }
    return value;
  };
  return JSON.stringify(normalize(left)) === JSON.stringify(normalize(right));
}

const PARTS: [string, (rule: Record<string, unknown>) => unknown][] = [
  ["rule_name", (r) => r.name],
  ["rule_form_step_condition", (r) => [r.condition, r.event_types, r.event_severity, r.status, r.match_fields, r.detectors,
    r.min_severity, r.exclude, r.critical_assets_only, r.check]],
  ["rule_form_step_threshold", (r) => [r.type, r.threshold, r.threshold_count, r.window_minutes, r.threshold_connections, r.threshold_mbps, r.threshold_mb]],
  ["rule_severity", (r) => r.severity],
  ["rule_cooldown_short", (r) => [r.cooldown_minutes, r.throttle]],
  ["rules_col_state", (r) => [r.enabled, r.notify]],
  ["rule_notify_from", (r) => r.notify_min_severity],
];
// every field of a rule is in one of the parts (tests/web/test_rule_parts.py): one left out here was put back without a word

/** The parts two versions differ in ("" when none). */
export function partsDiffering(left: Rule, right: Rule, skip: string[] = []): string {
  const a = left as unknown as Record<string, unknown>, b = right as unknown as Record<string, unknown>;
  return PARTS.filter(([key, pick]) => !skip.includes(key) && !same(pick(a), pick(b))).map(([key]) => t(key)).join(t("list_separator"));
}

export function stateWord(state: State): string {
  return t(state === "off" ? "rules_state_off" : state === "rec" ? "rules_state_record" : "rules_state_notify");
}

/** What putting a pack rule back changes in it: "state off → notify; severity critical → high; threshold". */
export function packChange(rule: Rule, pack: PackRule[]): string | null {
  const back = pack.find((entry) => entry.name_key === rule.pack_key)?.rule;
  if (!back) return null;
  const parts: string[] = [];
  if (stateOf(rule) !== stateOf(back)) parts.push(`${t("rules_col_state")} ${stateWord(stateOf(rule))} → ${stateWord(stateOf(back))}`);
  if (rule.severity !== back.severity) {
    const sev = (s: Rule["severity"]) => s ? word(SEVERITY_KEYS, s) : t("rule_severity_from_event_short");
    parts.push(`${t("rule_severity")} ${sev(rule.severity)} → ${sev(back.severity)}`);
  }
  if (rule.type === "lateral" && back.type === "lateral" && rule.notify_min_severity !== back.notify_min_severity) {
    const from = (s: Rule["severity"] | undefined) => s ? word(SEVERITY_KEYS, s) : t("rule_notify_from_all");
    parts.push(`${t("rule_notify_from")} ${from(rule.notify_min_severity)} → ${from(back.notify_min_severity)}`);
  }
  const rest = partsDiffering(rule, { ...back, name: rule.name } as Rule, ["rules_col_state", "rule_severity", "rule_notify_from"]);
  if (rest) parts.push(rest);
  return parts.length ? parts.join(t("rule_change_separator")) : null;
}
