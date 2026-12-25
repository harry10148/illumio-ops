import { type FormEvent, type KeyboardEvent, type ReactElement, type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { type ApiError, call } from "../../../api/client";
import type { ChannelsInput, ConditionChoices, EventRule, PackRule, RulePreview, RuleWrite, RulesView, Severity, ThresholdType } from "../../../api/generated";
import { NO_CHOICES } from "../../../components/ConditionEditor";
import { Confirm } from "../../../components/Confirm";
import { Disclosure } from "../../../components/ui";
import { t } from "../../../i18n";
import { CHANNEL_KEYS, SEVERITY_KEYS, TYPE_KEYS, word } from "../common";
import { announce } from "../../../shell/announce";
import { focusSoon } from "../../../shell/focus";
import { useSearchParamsHere } from "../../../shell/here";
import { useAct } from "../../../shell/requests";
import { useUnsavedChanges } from "../../../shell/unsaved";
import { Num } from "../RuleEditor";
import { blank, differsFromPack, fromTemplate, restored, stateOf, switchMetric, withState, type FlowRule, type State } from "./model";
import { EventCondition } from "./EventCondition";
import { FlowCondition } from "./FlowCondition";
import { partsDiffering, same } from "./diff";
import { choiceKeys } from "./keys";

type Rule = RuleWrite["rule"];
type FlowType = FlowRule["type"];
const SEVERITIES: Severity[] = ["low", "medium", "high", "critical"];
const WHY_KEYS: Record<string, string> = {
  rule_agent_tampering: "rule_why_agent_tampering",
  rule_agent_suspend: "rule_why_agent_suspend",
  rule_agent_clone: "rule_why_agent_clone",
  rule_agent_heartbeat: "rule_why_agent_heartbeat",
  rule_agent_offline: "rule_why_agent_offline",
  rule_lost_agent: "rule_why_lost_agent",
  rule_login_failed: "rule_why_login_failed",
  rule_api_auth_failed: "rule_why_api_auth_failed",
  rule_api_authz_failed: "rule_why_api_authz_failed",
  rule_policy_fail: "rule_why_policy_fail",
  rule_ruleset_change: "rule_why_ruleset_change",
  rule_sec_rule_change: "rule_why_sec_rule_change",
  rule_policy_provision: "rule_why_policy_provision",
  rule_api_key_change: "rule_why_api_key_change",
  rule_bulk_unpair: "rule_why_bulk_unpair",
  rule_auth_settings_change: "rule_why_auth_settings_change",
  rule_high_blocked: "rule_why_high_blocked",
};

function comparableRule(rule: Rule): Record<string, unknown> {
  const { enabled: _enabled, notify: _notify, ...rest } = rule;
  return rest;
}

/** Where the address still says this form: an answer that comes back after the user opened another rule, or the
 * channels, must not close what they opened. */
function stillEditing(id: string): boolean {
  return new URLSearchParams(window.location.search).get("rule") === id;
}

function editLink(id: string): HTMLElement | null {
  return document.querySelector<HTMLElement>(`[data-rule-id="${id}"] .rules-edit-cell a`);
}

function Step({ number, label, children, kind }: { number: number; label: string; children: ReactNode; kind?: string }) {
  return <section className="rule-form-step" data-step={number} data-kind={kind}>
    <div className="rule-form-step-label">{number} {label}</div>
    <div className="rule-form-step-body">{children}</div>
  </section>;
}

function flowClause(type: FlowType): string {
  if (type === "traffic") return t("rule_form_flow_traffic_clause");
  if (type === "bandwidth") return t("rule_form_flow_bandwidth_clause");
  return t("rule_form_flow_volume_clause");
}

function flowUnit(type: FlowType): string {
  if (type === "traffic") return t("rule_form_unit_connections");
  if (type === "bandwidth") return t("rule_form_unit_mbps");
  return t("rule_unit_mb");
}

function flowHint(type: FlowType): string {
  return type === "traffic" ? t("rule_traffic_hint") : t("rule_bytes_hint");
}

function stateLabel(state: State): string {
  if (state === "off") return t("rules_state_off");
  if (state === "rec") return t("rules_state_record");
  return t("rules_state_notify");
}

export function RuleForm({ id, view, pack, onView, onStateChange, onCreated, onDeleted, stateSaving = false, sharedState }: {
  id: string; view: RulesView | null; pack: PackRule[];
  onView: (next: RulesView) => void; onStateChange: (id: string, state: State) => void; stateSaving?: boolean;
  /** created: the id of the rule just created, when the form goes on as its own (more was typed while it saved) */
  onCreated?: (created?: string) => void;
  onDeleted?: (name: string) => void;
  sharedState?: State;
}) {
  const [params, setParams] = useSearchParamsHere();  // saving and deleting write it after an answer
  const isNew = id === "new";
  const [rule, setRule] = useState<Rule | null>(() => isNew ? blank(params.get("kind") === "flow" ? "traffic" : "event") : null);
  const [baseline, setBaseline] = useState<Rule | null>(() => isNew ? blank(params.get("kind") === "flow" ? "traffic" : "event") : null);
  const [revision, setRevision] = useState<number | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  // a conflict: the rule as the other person left it, beside this draft
  const [theirs, setTheirs] = useState<Rule | null>(null);
  const [preview, setPreview] = useState<RulePreview | null>(null);
  const [channels, setChannels] = useState<ChannelsInput | null>(null);
  const [channelsFailed, setChannelsFailed] = useState(false);
  const [choices, setChoices] = useState<ConditionChoices>(NO_CHOICES);
  const [busy, setBusy] = useState(false);
  const saveInFlight = useRef(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  // what the parts of the form found wrong in what is typed (a port, an empty severity, a match line): no save until put right
  const [problems, setProblems] = useState<Record<string, string | null>>({});
  const problem = useCallback((source: string, value: string | null) => {
    setProblems((now) => (now[source] ?? null) === value ? now : { ...now, [source]: value });
  }, []);
  const ports = useCallback((field: string | null) => problem("ports", field), [problem]);
  const [fieldsSeq, setFieldsSeq] = useState(0);
  const [touched, setTouched] = useState({ window: false, threshold: false });
  const initialTemplateApplied = useRef(false);
  const templateParam = params.get("template");
  const ruleRef = useRef(rule);
  ruleRef.current = rule;
  const form = useRef<HTMLFormElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  // switching between an event rule and a traffic rule while making one keeps what each had
  const drafts = useRef<Partial<Record<"event" | "flow", Rule>>>({});
  const previewAsked = useRef(0);
  useEffect(() => {
    if (!isNew && view) {
      const found = view.items.find((item) => item.rule.id === id)?.rule;
      if (found && !baseline) {
        setRule(found);
        setBaseline(found);
        setRevision(view.revision);
      }
    } else if (isNew && !revision && view) setRevision(view.revision);
  }, [id, isNew, view, baseline, revision]);

  useEffect(() => {
    if (!isNew || initialTemplateApplied.current || pack.length === 0) return;
    if (templateParam) {
      const template = pack.find((entry) => entry.name_key === templateParam &&
        (entry.rule.type === "event" || entry.rule.type === "traffic" || entry.rule.type === "bandwidth" || entry.rule.type === "volume"));
      if (template) {
        setRule(fromTemplate(template, `${t(template.name_key)}${t("rule_template_copy_suffix")}`));
        setFieldsSeq((sequence) => sequence + 1);
      }
    }
    initialTemplateApplied.current = true;
  }, [isNew, pack, templateParam]);

  const loadChannels = useCallback(() => {
    setChannelsFailed(false);
    void call("system.channels.get").then((env) => {
      if (!mounted.current) return;
      if (env.ok && env.data) setChannels(env.data.channels);
      else setChannelsFailed(true);  // not "no channel is on": that is not known
    });
  }, []);
  useEffect(() => {
    let active = true;
    loadChannels();
    void call("alert_rules.condition_choices").then((env) => { if (active && env.ok && env.data) setChoices(env.data); });
    return () => { active = false; };
  }, [loadChannels]);

  // The row saves state immediately. Reflect that shared value without replacing other form edits.
  useEffect(() => {
    if (isNew || !rule) return;
    if (sharedState) {
      setRule((value) => value ? withState(value, sharedState) : value);
      return;
    }
    const current = view?.items.find((item) => item.rule.id === id)?.rule;
    if (!current) return;
    setRule((value) => value ? { ...value, enabled: current.enabled, notify: current.notify } as Rule : value);
  }, [view, id, isNew, sharedState]);

  const ready = Boolean(rule && revision !== null);
  const focused = useRef(false);
  useEffect(() => {  // opened: the focus goes to it, not left on the row's link far below
    if (!ready || focused.current) return;
    focused.current = true;
    focusSoon(() => heading.current);
  }, [ready]);

  const dirty = Boolean(rule && baseline && (isNew ? !same(rule, baseline) : !same(comparableRule(rule), comparableRule(baseline))));
  useUnsavedChanges(dirty);
  const flow = rule?.type === "traffic" || rule?.type === "bandwidth" || rule?.type === "volume";
  const reference = useMemo(() => {
    if (!rule) return null;
    if (rule.pack_key) return pack.find((item) => item.name_key === rule.pack_key)?.rule ?? null;
    return blank(rule.type);
  }, [rule?.type, rule?.pack_key, pack]);
  const advancedDiffers = Boolean(rule && reference &&
    (!same(rule.cooldown_minutes, reference.cooldown_minutes) || !same(rule.throttle, reference.throttle)));
  const set = (patch: Partial<Rule>) => {
    previewAsked.current += 1;  // a trial asked before this change is not this rule's
    setRule((current) => current ? { ...current, ...patch } as Rule : current);
    setPreview(null);
  };
  const fieldError = (name: string): ReactElement | null => error?.field && error.field.includes(name)
    ? <span className="field-error" data-field={error.field} role="alert">{t(error.message_key, error.params)}</span> : null;
  const invalid = (name: string) => Boolean(error?.field?.includes(name)) || undefined;
  const wrong = Object.values(problems).some(Boolean);
  const gone = Boolean(!isNew && view && !view.items.some((item) => item.rule.id === id));
  const shownName = view?.items.find((item) => item.rule.id === id)?.display_name || baseline?.name || rule?.name || "";

  function backToList(target: string | null) {
    focusSoon(() => (target ? editLink(target) : null) ?? document.querySelector<HTMLElement>("[data-role=rules-new]"));
  }

  function close() {
    if (dirty && !window.confirm(t("rule_form_unsaved_confirm"))) return;
    setParams({}, { replace: false });
    backToList(isNew ? null : id);
  }

  function chooseKind(next: "event" | "flow") {
    if (!isNew || !rule) return;
    const now = rule.type === "event" ? "event" : "flow";
    if (now === next) return;
    drafts.current[now] = rule;
    // the whole rule is replaced, not merged: a rule refuses the other kind's fields; what the other kind had is back
    const keep = { name: rule.name, enabled: rule.enabled, notify: rule.notify };
    const back = drafts.current[next];
    setRule((back ? { ...back, ...keep } : { ...blank(next === "event" ? "event" : "traffic"), id: rule.id, ...keep }) as Rule);
    setFieldsSeq((sequence) => sequence + 1);
    setPreview(null);
  }

  function chooseMetric(next: FlowType) {
    if (!flow || rule.type === next) return;
    setRule(switchMetric(rule, next, touched));
    setPreview(null);
  }

  /** Enter in a box sends the rule as the box now says (not as it said before the box was left); on a tick box, a
   * choice or the event search it sends nothing. */
  function keys(event: KeyboardEvent<HTMLFormElement>) {
    if (event.key !== "Enter" || event.nativeEvent.isComposing) return;
    const box = event.target;
    if (!(box instanceof HTMLInputElement)) return;
    if (box.type === "checkbox" || box.type === "radio" || box.type === "search") { event.preventDefault(); return; }
    event.preventDefault();
    box.blur();  // the boxes read when left (ports, addresses) take what was typed first
    window.setTimeout(() => form.current?.requestSubmit(), 0);
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!rule || revision === null || saveInFlight.current) return;
    if (wrong) {  // the box that says what is wrong takes the focus (unfolded, and in sight)
      announce(t("rule_form_fix_first"));
      const box = form.current?.querySelector<HTMLElement>("[aria-invalid=true]");
      const fold = box?.closest("details");
      if (fold && !fold.open) fold.open = true;
      if (box) focusSoon(() => box);
      return;
    }
    saveInFlight.current = true;
    setBusy(true);
    setError(null);
    setTheirs(null);
    const sent = rule;
    const finish = () => { saveInFlight.current = false; setBusy(false); };
    const latest = await call("alert_rules.list");
    if (!latest.ok || !latest.data) {
      finish();
      setError(latest.error);
      return;
    }
    const current = latest.data.items.find((item) => item.rule.id === id)?.rule;
    if (!isNew && !current) {  // deleted elsewhere: what was typed stays, and can be kept as a new rule
      finish();
      setError({ code: "rule_gone", message_key: "rule_form_gone_draft", params: {}, field: null });
      announce(t("rule_form_gone_draft"));
      return;
    }
    if (!isNew && (!current || !baseline || !same(comparableRule(current), comparableRule(baseline)))) {
      finish();
      setRevision(latest.data.revision);
      setTheirs(current ?? null);
      onView(latest.data);
      setError({ code: "rule_conflict", message_key: "rule_form_conflict_both", params: {}, field: null });
      announce(t("rule_form_conflict_both"));
      return;
    }
    // Off, record only and notify are saved by their own control at once: the state stored now is the one meant,
    // not the one this form was opened with (another person may have switched the rule off since).
    const body = (current ? { ...sent, enabled: current.enabled, notify: current.notify } : sent) as Rule;
    const before = new Set(latest.data.items.map((item) => item.rule.id));
    const result = isNew
      ? await call("alert_rules.create", { revision: latest.data.revision, rule: body })
      : await call("alert_rules.update", { revision: latest.data.revision, rule: body }, { rule_id: id });
    finish();
    if (!result.ok || !result.data) {
      setError(result.error);
      if (result.error) announce(t(result.error.message_key, result.error.params));
      return;
    }
    onView(result.data);
    const target = isNew ? result.data.items.find((item) => !before.has(item.rule.id))?.rule.id : id;
    const saved = result.data.items.find((item) => item.rule.id === target);
    const name = saved?.display_name || body.name;
    if (!mounted.current) return;
    if (!same(ruleRef.current, sent)) {
      // typed on while it was saving: that is not saved yet, and stays (the form goes on as the saved rule's)
      if (saved) setBaseline(saved.rule);
      setRevision(result.data.revision);
      if (isNew && target) { onCreated?.(target); if (stillEditing(id)) setParams({ rule: target }, { replace: true }); }
      announce(t("rule_saved_typed_on", { name }));
      return;
    }
    if (isNew) onCreated?.();
    // saved: the form closes and the rule's row is shown and marked for a moment (new and edited alike)
    if (!stillEditing(id)) return;
    setParams({}, { replace: true });
    announce(t("rule_saved_named", { name }));
    backToList(target ?? null);
    if (target) window.setTimeout(() => {
      const row = document.querySelector<HTMLElement>(`[data-rule-id="${target}"]`);
      row?.scrollIntoView({ behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "center" });
      row?.classList.add("rule-form-flash");
      window.setTimeout(() => row?.classList.remove("rule-form-flash"), 1600);
    }, 80);
  }

  /** A rule deleted elsewhere: what was typed becomes a new rule of its own. */
  async function saveAsNew() {
    if (!rule || saveInFlight.current) return;
    saveInFlight.current = true;
    setBusy(true);
    const latest = await call("alert_rules.list");
    const copy = { ...rule, pack_key: null, name: rule.name.trim() || (rule.pack_key ? t(rule.pack_key) : "") } as Rule;
    const result = latest.ok && latest.data
      ? await call("alert_rules.create", { revision: latest.data.revision, rule: copy }) : latest;
    saveInFlight.current = false;
    setBusy(false);
    if (!result.ok || !result.data) { setError(result.error); return; }
    const data = result.data as RulesView;
    const before = new Set((latest.data as RulesView).items.map((item) => item.rule.id));
    onView(data);
    const target = data.items.find((item) => !before.has(item.rule.id))?.rule.id ?? null;
    setBaseline(rule);  // nothing left unsaved: the form may go
    if (stillEditing(id)) setParams({}, { replace: true });
    announce(t("rule_saved_named", { name: copy.name }));
    backToList(target);
  }

  /** The conflict, answered: send this draft over the other person's version, or take theirs instead of it. */
  function keepMine() {
    if (!theirs) return;
    setBaseline(theirs);
    setTheirs(null);
    setError(null);
    window.setTimeout(() => form.current?.requestSubmit(), 0);
  }
  function takeTheirs() {
    if (!theirs || !window.confirm(t("rule_conflict_take_confirm"))) return;
    setRule(theirs);
    setBaseline(theirs);
    setTheirs(null);
    setError(null);
    setFieldsSeq((sequence) => sequence + 1);
    announce(t("rule_conflict_taken"));
  }

  const [deleting, act] = useAct();  // the confirmation pressed twice sends one DELETE
  const remove = () => act(async () => {
    if (isNew || !baseline) return;
    const fresh = await call("alert_rules.list");
    if (!fresh.ok || !fresh.data) { setError(fresh.error); setConfirmDelete(false); return; }
    const current = fresh.data.items.find((item) => item.rule.id === id)?.rule;
    if (current && !same(comparableRule(current), comparableRule(baseline))) {
      // what was confirmed is not what would be deleted: show the change first
      setConfirmDelete(false);
      setRevision(fresh.data.revision);
      setTheirs(current);
      onView(fresh.data);
      setError({ code: "rule_conflict", message_key: "rule_delete_changed", params: {}, field: null });
      announce(t("rule_delete_changed"));
      return;
    }
    const result = current ? await call("alert_rules.delete", { revision: fresh.data.revision }, { rule_id: id }) : fresh;
    if (result.ok && result.data) {
      setBaseline(rule);
      onView(result.data as RulesView);
      if (stillEditing(id)) setParams({}, { replace: true });
      announce(t("rule_deleted_named", { name: shownName }));
      onDeleted?.(shownName);
      backToList(null);
    }
    else { setError(result.error); setConfirmDelete(false); }
  });

  async function runPreview() {
    if (!rule) return;
    const asked = ++previewAsked.current;
    const result = await call("alert_rules.preview", { rule, hours: 24 });
    if (asked !== previewAsked.current || !mounted.current) return;  // the rule was changed since: not its answer
    if (result.ok && result.data) {
      setPreview(result.data);
      setError(null);
      announce(result.data.status === "not_applicable" ? t("rule_preview_na") : t("rule_preview_result", { n: String(result.data.would_fire) }));
    }
    else setError(result.error);
  }

  function setStatus(state: State) {
    if (!rule) return;
    set(withState(rule, state));
    if (!isNew) onStateChange(id, state);
  }

  if (gone && !baseline) return <p className="notice" data-role="rule-gone">{t("rules_gone")}</p>;
  if (!rule || revision === null) return <section className="card rule-form-loading" data-role="rule-form-loading">{t("loading")}</section>;

  const eventRule = rule.type === "event" ? rule : null;
  const flowRule = flow ? rule : null;
  const customNameRequired = rule.pack_key === null;
  const templates = pack.filter((entry) => entry.rule.type === "event" || entry.rule.type === "traffic" ||
    entry.rule.type === "bandwidth" || entry.rule.type === "volume");
  const selectedTemplate = templates.find((entry) => entry.name_key === templateParam);
  const whyKey = rule.pack_key ? WHY_KEYS[rule.pack_key] : undefined;
  const restoreTemplate = rule.pack_key ? pack.find((entry) => entry.name_key === rule.pack_key) : undefined;
  const canRestore = Boolean(!isNew && restoreTemplate && differsFromPack(rule, pack));
  const headingName = shownName;
  const channelsOn = channels ? Object.keys(CHANNEL_KEYS).filter((key) => key !== "-")
    .filter((key) => channels[key as keyof ChannelsInput].enabled) as (keyof ChannelsInput)[] : [];
  const hasNameError = Boolean(error?.field?.includes("name"));
  const state = stateOf(rule);
  const conflict = error?.code === "rule_conflict" && theirs && baseline;
  const showGone = gone || error?.code === "rule_gone";

  function chooseTemplate(key: string) {
    if (!rule) return;
    if (dirty && !window.confirm(t("rule_template_replace_confirm"))) {
      return;
    }
    if (!key) {
      setRule(blank(rule.type));
      setFieldsSeq((sequence) => sequence + 1);
      setPreview(null);
      setParams((current) => { current.delete("template"); return current; }, { replace: true });
      return;
    }
    const template = templates.find((entry) => entry.name_key === key);
    if (!template) return;
    setRule(fromTemplate(template, `${t(template.name_key)}${t("rule_template_copy_suffix")}`));
    setFieldsSeq((sequence) => sequence + 1);
    setPreview(null);
    setParams((current) => { current.set("template", key); return current; }, { replace: true });
  }

  function restoreDefault() {
    if (!rule || !restoreTemplate || !window.confirm(t("rule_restore_confirm"))) return;
    setRule(restored(rule, restoreTemplate));
    setFieldsSeq((sequence) => sequence + 1);
    setPreview(null);
  }

  return <form ref={form} className="card stack rule-form" data-role="rule-form" data-dirty={dirty} onSubmit={(event) => void save(event)}
    onKeyDown={keys}
    // a box the browser refuses inside a folded part: unfolded, so that what it says can be seen
    onInvalidCapture={(event) => { const fold = (event.target as HTMLElement).closest("details"); if (fold && !fold.open) fold.open = true; }}>
    <header className="rule-form-head">
      <div><h2 ref={heading} tabIndex={-1} data-role="rule-form-title">{isNew ? t("rule_form_new_title") : t("rule_form_edit_title", { name: headingName })}</h2>
        {!isNew && whyKey && <p className="hint">{t(whyKey)}</p>}
      </div>
      <button type="button" className="btn-text" onClick={close}>{t("rule_form_close")}</button>
    </header>
    {showGone && <div className="notice" role="alert" data-role="rule-gone">
      <p>{t("rule_form_gone_draft")}</p>
      <button type="button" className="btn-quiet" data-role="rule-save-as-new" disabled={busy} onClick={() => void saveAsNew()}>{t("rule_save_as_new")}</button>
    </div>}
    {isNew && <div className="rule-template-picker">
      <label>{t("rule_template_label")}
        <select name="template" value={selectedTemplate?.name_key ?? ""} onChange={(event) => chooseTemplate(event.target.value)}>
          <option value="">{t("rule_template_blank")}</option>
          <optgroup label={t("rule_template_event_group")}>
            {templates.filter((entry) => entry.rule.type === "event").map((entry) =>
              <option key={entry.name_key} value={entry.name_key}>{t(entry.name_key)}</option>)}
          </optgroup>
          <optgroup label={t("rule_template_flow_group")}>
            {templates.filter((entry) => entry.rule.type !== "event").map((entry) =>
              <option key={entry.name_key} value={entry.name_key}>{t(entry.name_key)}</option>)}
          </optgroup>
        </select>
      </label>
      {selectedTemplate && WHY_KEYS[selectedTemplate.name_key] && <p className="hint">{t(WHY_KEYS[selectedTemplate.name_key]!)}</p>}
    </div>}
    <Step number={1} label={t("rule_form_step_watch")}>
      {isNew ? <div className="rule-form-segments" role="radiogroup" aria-label={t("rule_form_step_watch")}>
        {(["event", "flow"] as const).map((kind) => <label className="check" key={kind}>
          <input type="radio" name="rule_kind" value={kind} checked={kind === "event" ? rule.type === "event" : flow}
                 onChange={() => chooseKind(kind)} />{t(kind === "event" ? "alert_type_event" : "alert_type_traffic")}
        </label>)}
      </div> : <strong>{t(rule.type === "event" ? "alert_type_event" : "alert_type_traffic")}</strong>}
    </Step>
    <Step number={2} label={t("rule_form_step_condition")} kind={rule.type}>
      {eventRule && <EventCondition rule={eventRule as EventRule} set={(patch) => set(patch)} fieldError={fieldError} fieldsSeq={fieldsSeq}
        forceOpen={Boolean(error?.field?.includes("match_fields") || error?.field?.includes("event_types"))}
        items={view?.items ?? []} onProblem={problem} onOpenOwner={(ownerId) => {
          if (dirty && !window.confirm(t("rule_form_unsaved_confirm"))) return;
          setParams({ rule: ownerId });
        }} />}
      {flowRule && <FlowCondition key={`flow-condition-${fieldsSeq}`} condition={flowRule.condition} choices={choices}
        onChange={(condition) => set({ condition })} onInvalid={ports}
        forceMoreOpen={Boolean(error?.field?.includes("condition."))}
        forceAdvancedOpen={Boolean(error?.field?.includes("condition."))}
        forceExclusionsOpen={Boolean(error?.field?.includes("exclude"))} />}
      {fieldError("condition")}
    </Step>
    <Step number={3} label={t("rule_form_step_threshold")}>
      {eventRule ? <div className="rule-form-threshold">
        <div className="rule-form-segments" role="radiogroup" aria-label={t("rule_form_step_threshold")}>
          {(["immediate", "count"] as ThresholdType[]).map((threshold) => <label className="check" key={threshold}>
            <input type="radio" name="threshold" value={threshold} checked={eventRule.threshold === threshold}
              onChange={() => set({ threshold, ...(threshold === "immediate" ? { threshold_count: 1 } : {}) })} />
            {threshold === "immediate" ? t("rule_form_event_every") : t("rule_form_event_accumulate")}
          </label>)}
        </div>
        {eventRule.threshold === "immediate" ? <p className="sentence">{t("rule_form_event_same_check")}{" "}
          <Num name="threshold_count" aria-invalid={invalid("threshold_count")} ariaLabel={t("rule_form_event_accumulate")} value={eventRule.threshold_count} onChange={(n) => set({ threshold_count: n })} /> {t("rule_unit_events")}</p>
          : <p className="sentence">{t("rule_window_in")}{" "}
            <Num name="window_minutes" aria-invalid={invalid("window_minutes")} ariaLabel={t("rule_minutes_at_least")} value={eventRule.window_minutes} onChange={(n) => set({ window_minutes: n })} /> {t("rule_minutes_at_least")}{" "}
            <Num name="threshold_count" aria-invalid={invalid("threshold_count")} ariaLabel={t("rule_form_event_accumulate")} value={eventRule.threshold_count} onChange={(n) => set({ threshold_count: n })} /> {t("rule_unit_events")}</p>}
        {fieldError("threshold_count")}{eventRule.threshold === "count" && fieldError("window_minutes")}
      </div> : flowRule && <div className="rule-form-threshold">
        <div className="rule-form-segments" role="radiogroup" aria-label={t("rule_form_step_threshold")}>
          {(["traffic", "bandwidth", "volume"] as FlowType[]).map((metric) => <label className="check" key={metric}>
            <input type="radio" name="flow_metric" value={metric} checked={flowRule.type === metric} onChange={() => chooseMetric(metric)} />
            {word(TYPE_KEYS, metric)}
          </label>)}
        </div>
        <p className="sentence">{t("rule_form_flow_lookback")}{" "}
          <Num name="window_minutes" aria-invalid={invalid("window_minutes")} ariaLabel={t("rule_form_flow_lookback")} value={flowRule.window_minutes} onChange={(n) => {
            setTouched((value) => ({ ...value, window: true })); set({ window_minutes: n });
          }} />{" "}
          {flowClause(flowRule.type)}{" "}
          <Num name="threshold" whole={flowRule.type === "traffic"} min={flowRule.type === "traffic" ? 1 : 0} ariaLabel={t(flowRule.type === "traffic" ? "rule_form_flow_traffic_clause" : flowRule.type === "bandwidth" ? "rule_form_flow_bandwidth_clause" : "rule_form_flow_volume_clause")} value={flowRule.type === "traffic" ? flowRule.threshold_connections : flowRule.type === "bandwidth" ? flowRule.threshold_mbps : flowRule.threshold_mb}
            onChange={(n) => {
              setTouched((value) => ({ ...value, threshold: true }));
              if (flowRule.type === "traffic") set({ threshold_connections: n });
              else if (flowRule.type === "bandwidth") set({ threshold_mbps: n });
              else set({ threshold_mb: n });
            }} />{" "}
          {flowUnit(flowRule.type)}
        </p>
        <p className="hint">{flowHint(flowRule.type)}</p>
        {flowRule.type === "bandwidth" && <p className="hint">{t("scn_flow_bandwidth_notes")}</p>}
        {flowRule.type === "volume" && <p className="hint">{t("scn_flow_volume_notes")}</p>}
        {fieldError("window_minutes")}{fieldError("threshold")}
      </div>}
    </Step>
    <Step number={4} label={t("rule_form_step_alert")}>
      <div className="form-grid rule-form-alert-fields">
        <label className="rule-form-name">{t("rule_name")}
          <input name="name" aria-invalid={invalid("name")} required={customNameRequired} maxLength={120} value={rule.name} placeholder={rule.pack_key ? t(rule.pack_key) : ""}
            onChange={(event) => set({ name: event.target.value })} />
          {hasNameError && fieldError("name")}
        </label>
        <label>{t("rule_severity")}
          <select name="severity" aria-invalid={invalid("severity")} required={flow} value={rule.severity ?? ""}
            onChange={(event) => set({ severity: (event.target.value || null) as Severity | null })}>
            {rule.type === "event" && <option value="">{t("rule_severity_from_event")}</option>}
            {SEVERITIES.map((severity) => <option key={severity} value={severity}>{word(SEVERITY_KEYS, severity)}</option>)}
          </select>{fieldError("severity")}
        </label>
      </div>
      <div className="rule-form-segments rules-state" role="radiogroup" aria-label={t("rules_state_label", { name: rule.name || t("alert_type_event") })} data-role="form-rule-state" aria-busy={stateSaving || undefined}>
        {(["off", "rec", "on"] as State[]).map((value) => <label key={value}>
          <input type="radio" name="form_rule_state" value={value} checked={state === value} aria-disabled={stateSaving || undefined}
            onKeyDown={(e) => choiceKeys(e, () => { if (state !== value && !isNew) setStatus(value); })}
            onChange={() => setStatus(value)} />
          <span>{stateLabel(value)}</span>
        </label>)}
      </div>
      <Disclosure role="rule-form-advanced" summary={t("scn_advanced")}
        open={advancedDiffers || Boolean(error?.field && (error.field.includes("cooldown") || error.field.includes("throttle")))}>
        <div className="form-grid">
          <label>{t("rule_cooldown")}
            <Num name="cooldown_minutes" aria-invalid={invalid("cooldown_minutes")} value={rule.cooldown_minutes} onChange={(n) => set({ cooldown_minutes: n })} />
            <span className="hint">{t("rule_cooldown_hint")}</span>{fieldError("cooldown_minutes")}
          </label>
          <label className="check"><input type="checkbox" name="throttle_on" checked={rule.throttle !== null}
            onChange={(event) => set({ throttle: event.target.checked ? { count: 1, period_minutes: 15 } : null })} />{t("rule_throttle")}</label>
          {rule.throttle && <p className="sentence">{t("rule_throttle_at_most")}{" "}
            <Num name="throttle_count" value={rule.throttle.count} onChange={(n) => set({ throttle: { ...rule.throttle!, count: n } })} /> {t("rule_throttle_per")}{" "}
            <Num name="throttle_period" value={rule.throttle.period_minutes} onChange={(n) => set({ throttle: { ...rule.throttle!, period_minutes: n } })} /> {t("rule_minutes")}
          </p>}
          {fieldError("throttle")}
        </div>
      </Disclosure>
      {channelsFailed ? <p className="notice" data-role="notify-channels" data-failed="">{t("rule_channels_unread")}{" "}
        <button type="button" className="btn-text" onClick={loadChannels}>{t("btn_try_again")}</button></p>
        : channels && <p className="hint" data-role="notify-channels">
        {channelsOn.length ? t("scn_channels_on", { channels: channelsOn.map((key) => word(CHANNEL_KEYS, key)).join(t("list_separator")) }) : t("scn_channels_none")} {" "}
        <Link to="/alert-rules?tab=channels">{t("nav_system_channels")}</Link>
      </p>}
    </Step>
    {error && !error.field && error.code !== "rule_gone" && <div className="form-error" role="alert" data-role="rule-form-error">
      <p>{t(error.message_key, error.params)}</p>
      {conflict && <>
        <p data-role="conflict-theirs">{t("rule_conflict_theirs", { parts: partsDiffering(baseline, theirs) || t("rule_conflict_nothing") })}</p>
        <p data-role="conflict-mine">{t("rule_conflict_mine", { parts: partsDiffering(baseline, rule) || t("rule_conflict_nothing") })}</p>
        <div className="row">
          <button type="button" className="btn-quiet" data-role="conflict-keep-mine" onClick={keepMine}>{t("rule_conflict_keep_mine")}</button>
          <button type="button" className="btn-quiet" data-role="conflict-take-theirs" onClick={takeTheirs}>{t("rule_conflict_take_theirs")}</button>
        </div>
      </>}
    </div>}
    {preview && <div className="card" data-role="preview" role="status">
      {preview.status === "not_applicable" ? <p>{t("rule_preview_na")}</p> : <p>{t("rule_preview_result", { n: String(preview.would_fire) })}</p>}
      {preview.coverage_note && <p className="hint">{t(preview.coverage_note)}</p>}
    </div>}
    <footer className="rule-form-actions">
      {canRestore && <button type="button" className="btn-quiet" onClick={restoreDefault}>{t("rule_restore_default")}</button>}
      {!isNew && !showGone && (confirmDelete
        ? <Confirm text={t("rule_delete_confirm_named", { name: shownName })} action={t("rule_delete")} role="delete-confirm-row" busy={deleting}
            onConfirm={() => void remove()} onCancel={() => setConfirmDelete(false)} />
        : <button type="button" className="btn-danger" data-role="rule-delete" onClick={() => setConfirmDelete(true)}>{t("rule_delete")}</button>)}
      <button type="button" className="btn-quiet" onClick={() => void runPreview()}>{t("rule_preview")}</button>
      <button type="submit" className="btn-primary" disabled={busy || stateSaving || showGone || (customNameRequired && rule.name.trim() === "")} aria-busy={busy || undefined}>{isNew ? t("rule_form_create") : t("btn_save")}</button>
    </footer>
  </form>;
}
