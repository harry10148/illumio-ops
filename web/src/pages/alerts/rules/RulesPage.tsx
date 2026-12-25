import { useEffect, useMemo, useRef, useState } from "react";
import "../alerts.css";
import { Link, Navigate, useSearchParams } from "react-router-dom";

import { type ApiError, call } from "../../../api/client";
import type { ConditionChoices, EvaluateRequested, PackRule, RuleListItem, RulesView } from "../../../api/generated";
import { NO_CHOICES } from "../../../components/ConditionEditor";
import { formatTime } from "../../../components/ProbeResults";
import { Disclosure, Tag } from "../../../components/ui";
import { t, useLang } from "../../../i18n";
import { announce } from "../../../shell/announce";
import { registerNav } from "../../../shell/nav";
import { SEVERITY_KEYS, STATUS_KEYS, word } from "../common";
import { conditionText, differsFromPack, order, stateOf, tableOf, thresholdText, withState, type State, type Table } from "./model";
import { scenariosOf } from "../scenarios";
import { RuleForm } from "./RuleForm";
import { choiceKeys } from "./keys";
import { packChange } from "./diff";
import { Confirm } from "../../../components/Confirm";
import { useAct } from "../../../shell/requests";

type PackMode = "append_missing" | "replace";
type Row = RuleListItem & { rendered: string };
const TABLES: { id: Table }[] = [{ id: "event" }, { id: "flow" }, { id: "special" }];
const STATES: { value: State }[] = [
  { value: "off" }, { value: "rec" }, { value: "on" },
];

function tableLabel(id: Table): string {
  if (id === "event") return t("rules_table_event");
  if (id === "flow") return t("rules_table_flow");
  return t("rules_table_special");
}
function tableHint(id: Table): string {
  if (id === "event") return t("rules_table_event_hint");
  if (id === "flow") return t("rules_table_flow_hint");
  return t("rules_table_special_hint");
}
function stateLabel(value: State): string {
  if (value === "off") return t("rules_state_off");
  if (value === "rec") return t("rules_state_record");
  return t("rules_state_notify");
}

function ruleSeverity(item: RuleListItem): string {
  if (item.rule.severity) return word(SEVERITY_KEYS, item.rule.severity);
  return item.rule.type === "event" ? t("rules_severity_event") : t("rules_severity_detection");
}

function threshold(item: RuleListItem): string {
  const rule = item.rule;
  if (rule.type === "lateral") return t("rules_threshold_detected", { severity: word(SEVERITY_KEYS, rule.min_severity) });
  if (rule.type === "system") {
    const key = scenariosOf("system").find((s) => s.id === rule.check)?.descKey;
    return key ? t(key) : "";
  }
  return thresholdText(rule);
}

function pageRows(items: RuleListItem[], choices: ConditionChoices, pack: PackRule[], query: string): Record<Table, Row[]> {
  const result: Record<Table, Row[]> = { event: [], flow: [], special: [] };
  for (const item of order(items, pack)) {
    const parts = conditionText(item.rule, choices);
    const text = [item.display_name, parts.main, parts.excluded, threshold(item)].filter(Boolean).join(" ");
    if (query && !text.toLocaleLowerCase().includes(query.toLocaleLowerCase())) continue;
    result[tableOf(item.rule)].push({ ...item, rendered: text });
  }
  return result;
}

export function RulesPage({ embedded = false }: { embedded?: boolean }) {
  const [params] = useSearchParams();
  const formId = params.get("rule");
  const lang = useLang();
  const [view, setView] = useState<RulesView | null>(null);
  const [pack, setPack] = useState<PackRule[]>([]);
  const [choices, setChoices] = useState<ConditionChoices>(NO_CHOICES);
  const [error, setError] = useState<ApiError | null>(null);
  const [confirm, setConfirm] = useState<PackMode | null>(null);
  const [resetting, setResetting] = useState<string | null>(null);
  const [evaluated, setEvaluated] = useState<EvaluateRequested | null>(null);
  const [query, setQuery] = useState("");
  const [savingId, setSavingId] = useState<string | null>(null);
  const [savedId, setSavedId] = useState<string | null>(null);
  const [failedId, setFailedId] = useState<string | null>(null);
  // the state just picked shows at once; a save that fails puts the stored one back. Picks of other rules made while
  // one saves wait their turn: each is sent with the revision the one before it left.
  const [pending, setPendingState] = useState<Record<string, State>>({});
  const pendingRef = useRef<Record<string, State>>({});
  const setPending = (next: Record<string, State>) => { pendingRef.current = next; setPendingState(next); };
  const viewRef = useRef<RulesView | null>(null);
  viewRef.current = view;
  const queue = useRef<Promise<void>>(Promise.resolve());
  const savedTimer = useRef<number | undefined>(undefined);
  // a rule created from the new-rule form with more typed since: the same form goes on, as that rule's
  const adopted = useRef<Record<string, string>>({});

  useEffect(() => {
    void Promise.all([call("alert_rules.list"), call("alert_rules.pack_rules"), call("alert_rules.condition_choices")])
      .then(([rules, builtins, conditionChoices]) => {
        if (rules.ok && rules.data) { setView(rules.data); }
        else setError(rules.error);
        if (builtins.ok && builtins.data) setPack(builtins.data.rules);
        else setError(builtins.error);
        if (conditionChoices.ok && conditionChoices.data) setChoices(conditionChoices.data);
        else setError(conditionChoices.error);
      });
  }, []);
  useEffect(() => () => window.clearTimeout(savedTimer.current), []);

  function saveState(item: RuleListItem, state: State) {
    if (!viewRef.current) return;
    const id = item.rule.id;
    setPending({ ...pendingRef.current, [id]: state });
    queue.current = queue.current.then(async () => {
      const current = viewRef.current;
      const wanted = pendingRef.current[id];
      if (!current || wanted === undefined) return;
      const rule = current.items.find((entry) => entry.rule.id === id)?.rule ?? item.rule;
      const name = current.items.find((entry) => entry.rule.id === id)?.display_name ?? item.display_name;
      const done = () => { const { [id]: _, ...rest } = pendingRef.current; setPending(rest); };
      if (stateOf(rule) === wanted) { done(); return; }
      setSavingId(id);
      setSavedId(null);
      setFailedId(null);
      let env = await call("alert_rules.update", { revision: current.revision, rule: withState(rule, wanted) }, { rule_id: id });
      if (!env.ok && env.error?.code === "stale_revision") {
        // The settings file has one revision: any page's save since this list was read refuses this one. The state picked
        // goes on the rule as it is now, with whatever else was changed in it.
        const latest = await call("alert_rules.list");
        const now = latest.data?.items.find((entry) => entry.rule.id === id)?.rule;
        if (latest.ok && latest.data && now) {
          viewRef.current = latest.data;
          setView(latest.data);
          env = await call("alert_rules.update", { revision: latest.data.revision, rule: withState(now, wanted) }, { rule_id: id });
        }
      }
      setSavingId(null);
      if (pendingRef.current[id] === wanted) done();
      if (env.ok && env.data) {
        viewRef.current = env.data;
        setView(env.data);
        setError(null);
        setSavedId(id);
        announce(t("rules_state_saved", { name, state: stateLabel(wanted) }));
        window.clearTimeout(savedTimer.current);
        savedTimer.current = window.setTimeout(() => setSavedId(null), 1500);
      } else {
        setError(env.error);
        setFailedId(id);
        announce(t("rules_state_failed", { name }));
      }
    });
  }

  async function reset(id: string) {
    const env = await call("alert_rules.reset_state", undefined, { rule_id: id });
    setResetting(null);
    if (env.ok && env.data) { setView(env.data); setError(null); } else setError(env.error);
  }
  const [evaluating, act] = useAct();  // pressed twice: one run asked for
  const [packing, actPack] = useAct();
  const [packDone, setPackDone] = useState<string | null>(null);
  const [deleted, setDeleted] = useState<string | null>(null);
  const evaluateNow = () => act(async () => {
    const env = await call("alert_rules.evaluate_now");
    if (env.ok && env.data) { setEvaluated(env.data); setError(null); }
    else { setEvaluated(null); setError(env.error); }
  });
  // what putting the pack back would undo: the pack rules changed here, each with how
  const packChanges = useMemo(() => (view?.items ?? []).flatMap((item) => {
    const change = item.rule.pack_key ? packChange(item.rule, pack) : null;
    return change ? [{ name: item.display_name, change }] : [];
  }), [view, pack]);
  const applyPack = (mode: PackMode) => actPack(async () => {
    if (!view) return;
    const restoring = mode === "replace" ? packChanges.length : 0;
    const env = await call("alert_rules.pack", { revision: view.revision, mode });
    if (!env.ok && env.error?.code === "stale_revision") {
      // what was confirmed may not be what it would undo now: the list is read again, and asked about again
      const latest = await call("alert_rules.list");
      if (latest.ok && latest.data) {
        setView(latest.data);
        setError({ code: "stale_revision", message_key: "rules_pack_changed", params: {}, field: null });
        return;
      }
    }
    setConfirm(null);
    if (env.ok && env.data) {
      setView(env.data);
      setError(null);
      const said = t("rules_pack_done", { restored: String(restoring), added: String(view.pack_missing) });
      setPackDone(said);
      announce(said);
    }
    else setError(env.error);
  });

  const rows = useMemo(() => pageRows(view?.items ?? [], choices, pack, query.trim()), [view, choices, pack, query]);
  const counts = useMemo(() => {
    const all = view?.items ?? [];
    const byState = { on: 0, rec: 0, off: 0 };
    let recent = 0;
    for (const item of all) { byState[stateOf(item.rule)] += 1; recent += item.summary?.fired_7d ?? 0; }
    return { event: all.filter((i) => tableOf(i.rule) === "event").length,
      flow: all.filter((i) => tableOf(i.rule) === "flow").length,
      special: all.filter((i) => tableOf(i.rule) === "special").length, ...byState, recent };
  }, [view]);
  const asked = view?.items.find((item) => item.rule.id === formId)?.rule;
  // a detection or system rule has its own form: this one would show it as a traffic rule, without what it goes by
  if (asked && tableOf(asked) === "special") return <Navigate to={`/alerts/rules/${asked.id}`} replace />;

  return (
    <section className="page stack rules-page">
      {!embedded && <p><Link to="/">{t("alert_back")}</Link></p>}
      <div className="page-head rules-page-head">
        <div>{!embedded && <h1>{t("rules_title")}</h1>}
          <p className="hint">{t("rules_page_intro")}</p>
        </div>
        <div className="rules-head-actions">
          <label className="rules-search"><span className="sr-only">{t("rules_search_label")}</span>
            <input type="search" name="rules_search" value={query} placeholder={t("rules_search_placeholder")} onChange={(e) => setQuery(e.target.value)} />
          </label>
          <Link className={formId ? "btn-quiet" : "btn-primary"} to="/alert-rules?rule=new" data-role="rules-new">{t("rules_new")}</Link>
        </div>
      </div>
      {formId && <RuleForm key={adopted.current[formId] ?? formId} id={formId} view={view} pack={pack} onView={setView}
        onCreated={(created) => { setQuery(""); setDeleted(null); if (created) adopted.current[created] = formId; }}
        onDeleted={(name) => setDeleted(name)}
        stateSaving={savingId === formId}
        sharedState={pending[formId]}
        onStateChange={(id, state) => {
          const item = view?.items.find((entry) => entry.rule.id === id);
          if (item) saveState(item, state);
        }} />}
      {view && <div className="rules-summary" data-role="rules-summary">
        <span>{t("rules_count_event", { n: String(counts.event) })}</span>
        <span>{t("rules_count_flow", { n: String(counts.flow) })}</span>
        <span>{t("rules_count_special", { n: String(counts.special) })}</span>
        <span>{t("rules_count_notify", { n: String(counts.on) })}</span>
        <span>{t("rules_count_record", { n: String(counts.rec) })}</span>
        <span>{t("rules_count_off", { n: String(counts.off) })}</span>
        <span>{t("rules_count_recent", { n: String(counts.recent) })}</span>
      </div>}
      <div className="row rules-actions" data-role="evaluate">
        <button type="button" className="btn-quiet" data-role="evaluate-now" title={t("rules_evaluate_hint")}
                disabled={!view || evaluating} aria-busy={evaluating || undefined} onClick={() => void evaluateNow()}>{t("rules_evaluate_now")}</button>
        {view && <Disclosure role="pack" summary={t("rules_pack_title")} open={view.pack_missing > 0 || confirm !== null}>
          <p className="hint">{t("rules_pack_hint")}</p>
          {view.pack_missing > 0 && <p className="notice">{t("rules_pack_missing", { n: String(view.pack_missing) })}</p>}
          {confirm ? <div className="stack" data-role="pack-confirm">
            {confirm === "replace" && (packChanges.length > 0
              ? <><p>{t("rules_pack_replace_lists", { n: String(packChanges.length) })}</p>
                <ul data-role="pack-changes">{packChanges.map((c) => <li key={c.name}>{t("rules_pack_change_item", { name: c.name, change: c.change })}</li>)}</ul></>
              : <p>{t("rules_pack_replace_none")}</p>)}
            {confirm === "replace" && packChanges.length === 0 && view.pack_missing === 0
              ? <button type="button" className="btn-quiet" data-role="pack-nothing" onClick={() => setConfirm(null)}>{t("rule_form_close")}</button>
              : <Confirm text={confirm === "replace" ? t("rules_pack_replace_confirm_n", { n: String(packChanges.length), added: String(view.pack_missing) })
                             : t("rules_pack_append_confirm_n", { n: String(view.pack_missing) })}
                     action={t(confirm === "replace" ? "rules_pack_replace" : "rules_pack_append")} busy={packing}
                     onConfirm={() => void applyPack(confirm)} onCancel={() => setConfirm(null)} />}
          </div> : <div className="row">
            <button type="button" className="btn-quiet" onClick={() => { setPackDone(null); setConfirm("append_missing"); }}>{t("rules_pack_append")}</button>
            <button type="button" className="btn-quiet" onClick={() => { setPackDone(null); setConfirm("replace"); }}>{t("rules_pack_replace")}</button>
          </div>}
          {packDone && <p className="form-ok" data-role="pack-done">{packDone}</p>}
        </Disclosure>}
      </div>
      {evaluated && <p className="notice" role="status" data-role="evaluate-requested">
        {t("rules_evaluate_requested", { time: formatTime(evaluated.requested_at, lang) })}
      </p>}
      {error && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
      {deleted && !formId && <p className="form-ok" data-role="rule-deleted">{t("rule_deleted_named", { name: deleted })}</p>}
      {!view && !error && <p className="muted" data-role="rules-loading">{t("loading")}</p>}
      {view && TABLES.map(({ id }) => {
        return <section key={id} className="rules-block" data-role={`rules-${id}`}>
          <header className="rules-block-head"><div><h2>{tableLabel(id)} <span className="rules-block-count">{rows[id].length}</span></h2><p>{tableHint(id)}</p></div>
            {id === "special" && <div className="rules-special-links">
              <Link className="btn-quiet" to="/alerts/rules/new?only=special">{t("rules_new_special")}</Link>
              <Link className="btn-quiet" to="/alerts/rules/new?form=full">{t("scn_full_form")}</Link>
            </div>}
          </header>
          <div className="table-wrap rules-table-wrap">
            <table className="table rules-table">
              <thead><tr><th>{t("rules_col_name")}</th><th>{t("rules_col_condition")}</th><th>{t("rules_col_threshold")}</th>
                <th>{t("rules_col_severity")}</th><th>{t("rules_col_state")}</th><th>{t("rules_col_edit")}</th></tr></thead>
              <tbody>
                {rows[id].map((item) => {
                  const rule = item.rule;
                  const state = pending[rule.id] ?? stateOf(rule);
                  const condition = conditionText(rule, choices);
                  const heldCount = (item.summary?.suppressed_cooldown ?? 0) + (item.summary?.suppressed_throttle ?? 0);
                  const note = item.summary?.last_status && item.summary.last_status !== "ok" ? word(STATUS_KEYS, item.summary.last_status) : "";
                  const scenarios = rule.type === "lateral" ? scenariosOf("detector").filter((s) => rule.detectors.some((detector) => detector === s.id))
                    : rule.type === "system" ? scenariosOf("system").filter((s) => s.id === rule.check) : [];
                  const specialOpen = id === "special" && Boolean(item.held || note);
                  const stateResult = savingId === rule.id || pending[rule.id] ? "saving" : savedId === rule.id ? "saved" : failedId === rule.id ? "failed" : undefined;
                  return <tr key={rule.id} data-rule-id={rule.id} data-rule-type={rule.type}>
                    <td className="rules-name-cell"><div className="rules-name"><span>{item.display_name}</span>
                      {rule.pack_key && <Tag tone="accum">{t("rules_builtin_tag")}</Tag>}
                      {differsFromPack(rule, pack) && <Tag tone="high">{t("rules_differs_tag")}</Tag>}
                    </div>
                    <div className="rules-activity">
                      <span>{item.summary?.last_fired_at ? formatTime(item.summary.last_fired_at, lang) : t("rules_no_fired")}</span>
                      <span data-role="fired-7d">{t("rules_activity_fired", { n: String(item.summary?.fired_7d ?? 0) })}</span>
                      {(item.summary?.known_7d ?? 0) > 0 && <span data-role="known-7d">{t("rules_activity_known", { n: String(item.summary?.known_7d) })}</span>}
                      {heldCount > 0 && <span data-role="held-count">{t("rules_held", { n: String(heldCount) })}</span>}
                      {note && <span data-role="rule-last-status">{note}</span>}
                    </div>
                    {item.held && <div className="hint" data-role="held">
                      {t(item.held.reason === "throttle" ? "rules_hold_throttle" : "rules_hold_cooldown",
                        { n: String(item.held.subjects), time: formatTime(item.held.until, lang) })}{" "}
                      {resetting === rule.id ? <>
                        <span>{t("rules_reset_confirm")}</span>{" "}
                        <button type="button" className="btn-quiet" data-role="reset-confirm" onClick={() => void reset(rule.id)}>{t("rules_reset")}</button>{" "}
                        <button type="button" className="btn-quiet" onClick={() => setResetting(null)}>{t("btn_cancel")}</button>
                      </> : <button type="button" className="btn-quiet" data-role="reset" onClick={() => setResetting(rule.id)}>{t("rules_reset")}</button>}
                    </div>}</td>
                    <td className="rules-condition-cell" data-role="rule-condition"><span>{condition.main || t("rules_condition_any")}</span>
                      {condition.excluded && <span data-role="rule-exclusion">{`${t("rules_exclusion_prefix")} ${condition.excluded}`}</span>}
                      {id === "special" && <Disclosure role="rule-explanation" summary={t("rules_explanation")} open={Boolean(specialOpen)}>
                        {scenarios.map((scenario) => <div className="rules-explanation-item" key={scenario.id}>
                          <p>{scenario.descKey ? t(scenario.descKey) : ""}</p>
                          {scenario.notesKey && <p className="hint">{t(scenario.notesKey)}</p>}
                        </div>)}
                      </Disclosure>}</td>
                    <td data-role="rule-threshold">{threshold(item)}</td>
                    <td>{ruleSeverity(item)}</td>
                    <td><div className="rules-state" role="radiogroup" aria-label={t("rules_state_label", { name: item.display_name })}
                              data-role="rule-state" data-state={stateResult} aria-busy={stateResult === "saving" || undefined}>
                      {/* not disabled while it saves: that would take the focus away from the one just chosen */}
                      {STATES.map(({ value }) => <label key={value}>
                        <input type="radio" name={`rule_state_${rule.id}`} value={value} checked={state === value}
                               onKeyDown={(e) => choiceKeys(e, () => { if (state !== value) saveState(item, value); })}
                               onChange={() => saveState(item, value)} />
                        <span>{stateLabel(value)}</span>
                      </label>)}
                    </div></td>
                    <td className="rules-edit-cell"><Link to={id === "special" ? `/alerts/rules/${rule.id}` : `/alert-rules?rule=${rule.id}`}
                      aria-label={t("rules_edit_named", { name: item.display_name })}>{t("rules_edit")}</Link></td>
                  </tr>;
                })}
                {rows[id].length === 0 && <tr><td colSpan={6} className="rules-empty">{t("rules_no_match")}</td></tr>}
              </tbody>
            </table>
          </div>
        </section>;
      })}
      {view && <p className="hint" data-role="retention">
        {view.retention_days === 0 ? t("rules_retention_forever") : t("rules_retention_now", { n: String(view.retention_days) })}{" "}
        <Link to="/system/collection#retention">{t("retention_change")}</Link>
      </p>}
    </section>
  );
}

function RulesRedirect() { return <Navigate to="/alert-rules" replace />; }
registerNav({ section: "watch", path: "/alerts/rules", labelKey: "nav_alert_rules", order: 12, component: RulesRedirect, hidden: true });
