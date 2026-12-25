import { type FormEvent, useEffect, useRef, useState } from "react";

import { type ApiError, call } from "../../api/client";
import type { LogLines } from "../../api/generated";
import { Purpose } from "../../components/ui";
import { t } from "../../i18n";
import type { Tone } from "../../components/ui";
import { formatTimeSeconds } from "../../time";
import { useBackForward, useSearchParamsHere } from "../../shell/here";
import { registerNav } from "../../shell/nav";
import { useLatest } from "../../shell/requests";

const LIMIT = 200;
const LEVEL_TONES: Record<string, Tone> = { ERROR: "crit", CRITICAL: "crit", WARNING: "warn" };

const LEVELS = ["INFO", "WARNING", "ERROR"] as const;
type Level = (typeof LEVELS)[number];

interface Asked { level: Level | ""; module: string; contains: string }
function askedOf(params: URLSearchParams): Asked {
  const level = params.get("level") ?? "";
  return { level: (LEVELS as readonly string[]).includes(level) ? level as Level : "", module: params.get("module") ?? "",
    contains: params.get("contains") ?? "" };
}

export function Logs() {
  // what is searched is in the address (review C17): Back, a reload or a link shows the same lines
  const [params, setParams] = useSearchParamsHere();
  const asked = askedOf(params);
  const [level, setLevel] = useState<Level | "">(asked.level);
  const [module, setModule] = useState(asked.module);
  const [contains, setContains] = useState(asked.contains);
  const [result, setResult] = useState<LogLines | null>(null);
  const [resultFor, setResultFor] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [again, setAgain] = useState(0);
  const latest = useLatest();
  const key = JSON.stringify(asked);

  // the boxes say what the address asks
  // (not when the address takes this form's own search: what is typed after it stays)
  const searched = useRef<string | null>(null);
  useEffect(() => {
    if (searched.current === key) { searched.current = null; return; }
    setLevel(asked.level); setModule(asked.module); setContains(asked.contains);
  }, [key]);  // eslint-disable-line react-hooks/exhaustive-deps
  useBackForward((p) => {
    const now = askedOf(p);
    searched.current = null;
    setLevel(now.level); setModule(now.module); setContains(now.contains);
  });

  useEffect(() => {
    const mine = latest();  // an earlier search answering last is not shown (review A57)
    const q = JSON.parse(key) as typeof asked;
    void call("system.logs.query", { level: q.level || null, module: q.module || null, contains: q.contains || null, limit: LIMIT })
      .then((env) => {
        if (!mine()) return;
        if (env.ok && env.data) { setResult(env.data); setResultFor(key); setError(null); }
        else { setResult(null); setResultFor(null); setError(env.error); }  // the lines before are not these conditions' lines
      });
  }, [key, again, latest]);

  function submit(e: FormEvent) {
    e.preventDefault();
    const next = { level, module: module.trim(), contains: contains.trim() };
    if (JSON.stringify(next) === key) { setAgain((n) => n + 1); return; }  // the same search again: read again
    searched.current = JSON.stringify(next);
    setParams(() => {
      const p = new URLSearchParams(window.location.search);
      for (const [k, v] of Object.entries(next)) { if (v) p.set(k, v); else p.delete(k); }
      return p;
    });
  }
  const shown = resultFor === key ? result : null;

  return (
    <section className="page stack">
      <div className="page-title"><h1>{t("nav_system_logs")}</h1><Purpose>{t("purpose_system_logs")}</Purpose></div>
      <form className="card form-grid" onSubmit={submit}>
        <label>
          {t("logs_level")}
          <select name="level" value={level} onChange={(e) => setLevel(e.target.value as Level | "")}>
            <option value="">{t("logs_level_any")}</option>
            <option value="INFO">INFO</option>
            <option value="WARNING">WARNING</option>
            <option value="ERROR">ERROR</option>
          </select>
        </label>
        <label>
          {t("logs_module")}
          <input name="module" value={module} onChange={(e) => setModule(e.target.value)} placeholder="illumio_ops.services.collect" />
        </label>
        <label>
          {t("logs_contains")}
          <input name="contains" value={contains} onChange={(e) => setContains(e.target.value)} />
        </label>
        <div className="actions">
          <button type="submit" className="btn-primary">{t("btn_search")}</button>
        </div>
      </form>
      {error && (
        <p className="form-error" role="alert" data-role="logs-unread">
          {t(error.message_key, error.params)}{" "}
          <button type="button" className="btn-quiet inline-action" onClick={() => setAgain((n) => n + 1)}>{t("btn_try_again")}</button>
        </p>
      )}
      {!shown && !error && <p className="muted">{t("loading")}</p>}
      {shown && shown.lines.length === 0 && <p className="muted">{t("logs_empty")}</p>}
      {shown && shown.lines.length > 0 && (
        <div className="card table-wrap">
          {shown.truncated && <p className="hint">{t("logs_truncated", { n: String(LIMIT) })}</p>}
          <table className="table" data-role="log-lines" data-narrow="cards">
            <thead>
              <tr>
                <th>{t("logs_col_time")}</th>
                <th>{t("logs_col_level")}</th>
                <th>{t("logs_col_module")}</th>
                <th>{t("logs_col_message")}</th>
              </tr>
            </thead>
            <tbody>
              {shown.lines.map((line, i) => (
                <tr key={`${line.ts}-${i}`}>
                  <td className="nowrap" data-label={t("logs_col_time")}>{formatTimeSeconds(line.ts)}</td>
                  <td data-label={t("logs_col_level")}><span className="badge" data-tone={LEVEL_TONES[line.level] ?? "neutral"}>{line.level}</span></td>
                  <td data-label={t("logs_col_module")}>{line.module}</td>
                  <td className="log-message" data-label={t("logs_col_message")}>{line.message}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

registerNav({ section: "system", path: "/system/logs", labelKey: "nav_system_logs", order: 70, state: true, component: Logs });
