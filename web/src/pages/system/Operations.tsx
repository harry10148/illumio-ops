// System › Operator log: who did what to this product, when, from where, how it ended and what changed. Read only.
import { useEffect, useRef, useState } from "react";

import { type ApiError, call } from "../../api/client";
import type { OperatorEntry, OperatorLog } from "../../api/generated";
import { DataTable, Disclosure, PageHead, Segmented, Tag, type Tone } from "../../components/ui";
import { t } from "../../i18n";
import { useBackForward, useSearchParamsHere } from "../../shell/here";
import { registerNav } from "../../shell/nav";
import { formatTimeSeconds } from "../../time";

const KEPT_DAYS = 400;  // services/operator_log.KEEP, until the first answer says it
const PERIODS = [7, 30, 90, 400];
const GROUP_KEYS: Record<string, string> = {
  sign_in: "ops_group_sign_in", alerts: "ops_group_alerts", pce_writes: "ops_group_pce_writes",
  reports: "ops_group_reports", siem: "ops_group_siem", system: "ops_group_system",
};
const OUTCOME_KEYS: Record<string, string> = { done: "op_outcome_done", refused: "op_outcome_refused", failed: "op_outcome_failed" };
const OUTCOME_TONES: Record<string, Tone> = { done: "ok", refused: "warn", failed: "crit" };

const said = (value: unknown) => (value === null || value === undefined || value === "" ? t("ops_unset")
  : typeof value === "string" ? value : JSON.stringify(value));

function Changes({ entry }: { entry: OperatorEntry }) {
  if (entry.changes.length === 0) return entry.target ? <span className="hint">{entry.target}</span> : <>—</>;
  const list = (
    <ul className="plain-list ops-changes">
      {entry.changes.map((c, i) => (
        <li key={i}><code>{c.field}</code>{" "}{c.before === null || c.before === undefined ? said(c.after)
          : <>{said(c.before)} → {said(c.after)}</>}</li>
      ))}
      {entry.changes_cut && <li className="hint">{t("ops_changes_cut")}</li>}
    </ul>
  );
  return entry.changes.length <= 2 && !entry.changes_cut ? list
    : <Disclosure summary={t("ops_changes_n", { n: String(entry.changes.length) })}>{list}</Disclosure>;
}

export function Operations() {
  const [params, setParams] = useSearchParamsHere();
  const days = PERIODS.includes(Number(params.get("days"))) ? Number(params.get("days")) : 30;
  const group = GROUP_KEYS[params.get("group") ?? ""] ? params.get("group") ?? "" : "";
  const problems = params.get("problems") === "true";
  const text = params.get("text") ?? "";
  const page = Math.max(1, Number(params.get("page") ?? 1) || 1);
  const [typed, setTyped] = useState(text);
  const [data, setData] = useState<OperatorLog | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [again, setAgain] = useState(0);
  // Back, Forward or a link changes the text in the address: the box says it too (review A58). The address taking
  // this box's own search is no reason to overwrite what is typed after it.
  const searched = useRef<string | null>(null);
  useEffect(() => {
    if (searched.current === text) { searched.current = null; return; }
    setTyped(text);
  }, [text]);
  useBackForward((p) => { searched.current = null; setTyped(p.get("text") ?? ""); });

  const update = (changes: Record<string, string | null>) => setParams(() => {
    const next = new URLSearchParams(window.location.search);
    for (const [k, v] of Object.entries({ page: null, ...changes })) {
      if (v === null || v === "") next.delete(k);
      else next.set(k, v);
    }
    return next;
  });

  useEffect(() => {
    let live = true;
    const query: Record<string, string> = { days: String(days), page: String(page) };
    if (group) query.group = group;
    if (problems) query.problems = "true";
    if (text) query.text = text;
    void call("system.operations.list", undefined, undefined, query).then((env) => {
      if (!live) return;
      if (env.ok && env.data) { setData(env.data); setError(null); } else setError(env.error);
    });
    return () => { live = false; };
  }, [days, group, problems, text, page, again]);

  const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;
  return (
    <section className="page" data-role="operator-log">
      <PageHead title={t("nav_system_operations")} purpose={t("purpose_system_operations", { days: String(data?.kept_days ?? KEPT_DAYS) })}>
        <label className="inline-label">{t("ops_period")}
          <select name="days" value={days} onChange={(e) => update({ days: e.target.value })}>
            {PERIODS.map((n) => <option key={n} value={n}>{t("ops_period_days", { n: String(n) })}</option>)}
          </select>
        </label>
      </PageHead>
      <div className="filter-bar">
        <Segmented label={t("ops_group")} role="ops-group" value={group} options={[{ value: "", label: t("ops_group_all") },
          ...Object.entries(GROUP_KEYS).map(([value, key]) => ({ value, label: t(key) }))]} onChange={(v) => update({ group: v })} />
        <label className="check"><input type="checkbox" name="problems" checked={problems}
          onChange={(e) => update({ problems: e.target.checked ? "true" : null })} />{t("ops_problems")}</label>
        <form className="row" onSubmit={(e) => { e.preventDefault(); if (typed.trim() !== text) searched.current = typed.trim(); update({ text: typed.trim() }); }}>
          <input name="text" aria-label={t("ops_text")} placeholder={t("ops_text")} value={typed} onChange={(e) => setTyped(e.target.value)} />
          <button type="submit" className="btn-quiet">{t("btn_search")}</button>
        </form>
      </div>
      {error && (
        <p className="form-error" role="alert" data-role="ops-unread">
          {t(error.message_key, error.params)}{data && ` ${t("ops_unread_kept")}`}{" "}
          <button type="button" className="btn-quiet inline-action" onClick={() => setAgain((n) => n + 1)}>{t("btn_try_again")}</button>
        </p>
      )}
      {!data && !error && <p className="muted">{t("loading")}</p>}
      {data && <>
        <p className="hint" data-role="ops-total">{t("ops_total", { n: String(data.total) })}</p>
        <DataTable<OperatorEntry> rows={data.items} rowKey={(e) => String(e.id)} empty={t("ops_none")} columns={[
          { key: "at", label: t("ops_col_time"), kind: "time", render: (e) => formatTimeSeconds(e.at) },
          { key: "who", label: t("ops_col_who"), render: (e) => <span className="wrap-any">{e.actor === "?" ? t("ops_unknown_account") : e.actor}</span> },
          { key: "from", label: t("ops_col_from"), render: (e) => e.source_ip ?? (e.channel === "shell" ? t("ops_channel_shell") : t("ops_channel_service")) },
          { key: "action", label: t("ops_col_action"), render: (e) => <span data-action={e.action}>{t(e.action_key)}</span> },
          { key: "outcome", label: t("ops_col_outcome"), render: (e) => <>
            <Tag tone={OUTCOME_TONES[e.outcome] ?? "muted"}>{t(OUTCOME_KEYS[e.outcome] ?? e.outcome)}</Tag>
            {/* a code alone (an entry of an older version) is no reason to read, except what a test's destination said */}
            {(e.said || (e.outcome === "failed" && e.reason)) && (
              <div className="hint wrap" data-role="ops-why">{e.said ? t(e.said.message_key, e.said.params) : e.reason}</div>)}
          </> },
          { key: "changes", label: t("ops_col_changes"), render: (e) => <Changes entry={e} /> },
        ]} />
        {pages > 1 && (
          <div className="row">
            <button type="button" className="btn-quiet" disabled={page <= 1} onClick={() => update({ page: String(page - 1) })}>{t("page_prev")}</button>
            <span className="hint">{t("page_of", { page: String(page), pages: String(pages) })}</span>
            <button type="button" className="btn-quiet" disabled={page >= pages} onClick={() => update({ page: String(page + 1) })}>{t("page_next")}</button>
          </div>
        )}
      </>}
    </section>
  );
}

registerNav({ section: "system", path: "/system/operations", labelKey: "nav_system_operations", order: 65, state: true, component: Operations });
