// Host profile (spec §6.5.3, P6b): what the store holds about one host, and its traffic and events as workbench
// requests (the same numbers as the workbench; lightweight mode reads them from the PCE the same way).
import { createContext, type FormEvent, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { Link, Navigate, useLocation, useSearchParams } from "react-router-dom";

import { type ApiError, call } from "../../api/client";
import type {
  AlertList, Coverage, DimensionTop, EndpointFilter, EventRow, FlowCondition1, FlowRow, HostProfile as Profile, HostRansomware, HostTamper, PullInfo, QuarantineAction, QuarantineOutcome, RankedValue, SegmentDimension,
} from "../../api/generated";
import { Confirm } from "../../components/Confirm";
import { missing } from "../../components/gaps";
import { formatTime } from "../../components/ProbeResults";
import { HostLink } from "../../components/HostLink";
import { Disclosure, HostName, NeedsAdvanced, Panel, Purpose, SeverityTag, shortTime } from "../../components/ui";
import { t, useLang } from "../../i18n";
import { syncWord, modeWord, portWord, serviceWord } from "../../terms";
import { announce } from "../../shell/announce";
import { focusSoon } from "../../shell/focus";
import { registerNav } from "../../shell/nav";
import { useAct } from "../../shell/requests";
import { useUnsavedChanges } from "../../shell/unsaved";
import { SEVERITY_KEYS, word } from "../alerts/common";
import type { Req } from "../workbench/conditions";
import { DETAIL_KEYS, LEVEL_KEYS, Outcome, QuarantineDialog, STATUS_KEYS, nonEmpty } from "../quarantine/QuarantineDialog";
import { Pulled } from "../workbench/Workbench";
import "./hosts.css";

// Literal maps: i18n keys are never built from data.
const PATTERN_KEYS: Record<string, string> = {
  regular_cycle: "tamper_pattern_regular_cycle", burst: "tamper_pattern_burst", sporadic: "tamper_pattern_sporadic",
  too_few: "tamper_pattern_too_few",
};
const ACTION_KEYS: Record<string, string> = {
  add_rule: "tamper_action_add_rule", delete_rule: "tamper_action_delete_rule", add_chain: "tamper_action_add_chain",
  delete_chain: "tamper_action_delete_chain", add_table: "tamper_action_add_table", delete_table: "tamper_action_delete_table",
};
const CLASS_KEYS: Record<string, string> = {
  priority: "rpt_rw_sec_priority", safe_to_block: "rpt_rw_sec_safe", suspicious: "rpt_rw_sec_suspicious",
  protected: "hosts_rw_protected", unknown: "hosts_rw_unknown",
};
const DETAILS_KEYS: Record<string, string> = {
  stale: "hosts_rw_details_stale", missing: "hosts_rw_details_missing", not_rated: "hosts_rw_details_not_rated",
};
const PORT_STATUS_KEYS: Record<string, string> = { listening: "hosts_rw_port_listening", inactive: "hosts_rw_port_inactive" };
/** A service's protection state in the ransomware report's words (services/reports/ransomware_report.py _state_key). */
function protectionWord(state: string): string {
  const s = state.toLowerCase();
  return t(s.startsWith("protected") ? "rpt_rw_state_protected" : s === "unprotected" ? "rpt_rw_state_unprotected"
    : "rpt_rw_state_unknown");
}

/** Not sorted, yet known: nothing runs on the port and nobody connected (ransomware_report.py _idle). */
function idleService(s: { traffic?: string | null; recent_sources?: number | null; port_status?: string | null }): boolean {
  return s.traffic === "unknown" && s.recent_sources === 0 && (s.port_status ?? "").toLowerCase() === "inactive";
}

function portStatusWord(status: string): string {
  const key = PORT_STATUS_KEYS[status.toLowerCase()];
  return key ? t(key) : status;
}
const ALLOW_KEYS: Record<string, string> = { error: "rpt_rw_allow_error", partial: "rpt_rw_allow_partial" };
const PERIODS: [string, number][] = [["wb_period_1h", 1], ["wb_period_1d", 24], ["wb_period_7d", 168]];
const READINGS_SHOWN = 50;
const GROUPS_SHOWN = 10;

interface TamperGroup { key: string; at: string; process: string | null; actions: string[]; count: number }

/** The readings one program left within a minute are one change to the firewall: replacing a rule set leaves a reading
 * for each rule, and fifty such rows hid that it happened three times. */
function byChange(readings: HostTamper["readings"]): TamperGroup[] {
  const out = new Map<string, TamperGroup>();
  for (const r of readings) {
    const process = r.has_process_info ? r.process : null;
    const key = `${r.at.slice(0, 16)}|${process ?? ""}`;
    const g = out.get(key) ?? { key, at: r.at, process, actions: [], count: 0 };
    g.count += 1;
    for (const a of r.actions) if (!g.actions.includes(a)) g.actions.push(a);
    out.set(key, g);
  }
  return [...out.values()];
}
const ALERT_DAYS = 7;
const ALERTS_SHOWN = 10;
const HISTORY_SHOWN = 10;

function period(hours: number): { start: string; end: string } {
  const end = new Date();
  return { start: new Date(end.getTime() - hours * 3600_000).toISOString(), end: end.toISOString() };
}

function investigate(req: Req): string {
  return `/investigate?${new URLSearchParams({ q: JSON.stringify(req) }).toString()}`;
}

/** The page says a gap in the collection once, at its head: every section below covers the same period, and the
 * same sentence in each of them was read as noise. A section hands its sentence up; outside the page it shows it. */
const GapsContext = createContext<((sentence: string) => () => void) | null>(null);

/** What the numbers below do not include (a gap in the collection, a PCE answer cut at its limit): never silent. */
function Caveats({ coverage, limitHit }: { coverage: Coverage; limitHit?: boolean }) {
  const report = useContext(GapsContext);
  const absent = missing(coverage.gaps).length;
  const gaps = absent > 0 ? t("wb_gaps", { n: String(absent) }) : null;
  // registered for as long as this section shows it: the page's sentence goes when its last section does, never before
  useEffect(() => (gaps && report ? report(gaps) : undefined), [gaps, report]);
  return (
    <>
      {gaps && !report && <p className="notice" data-role="caveat">{gaps}</p>}
      {coverage.truncated && <p className="notice" data-role="caveat">{t("wb_truncated")}</p>}
      {limitHit && <p className="hint" data-role="caveat">{t("wb_limit_hit")}</p>}
    </>
  );
}

/** A read that failed, said with a way to ask again: a failure stays on the page until it is asked again. */
function Unread({ error, onRetry }: { error: ApiError; onRetry: () => void }) {
  return (
    <p className="form-error" role="alert">
      {t(error.message_key, error.params)}{" "}
      <button type="button" className="btn-quiet" data-role="host-retry" onClick={onRetry}>{t("btn_try_again")}</button>
    </p>
  );
}

function shownKey(key: string, display: string | null | undefined): string {
  return display ?? (key.startsWith("ip:") ? key.slice(3) : key || "—");
}

function hostStateTag(key: string, managed: boolean | null | undefined) {
  if (key.startsWith("ip:")) return <span className="badge">{t("host_tag_address")}</span>;
  if (key.startsWith("/orgs/") && managed === false) return <span className="badge">{t("host_tag_unmanaged")}</span>;
  return null;
}

/** One single-level ranking about this host: the workbench's dimension top for the same conditions. */
function HostTop({ title, req, dimension, hostLinks, onPulled }: {
  title: string; req: Req; dimension: SegmentDimension; hostLinks: boolean; onPulled: (p: PullInfo) => void;
}) {
  const [top, setTop] = useState<DimensionTop | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [tries, setTries] = useState(0);
  const body = useMemo(() => JSON.stringify(req), [req]);

  useEffect(() => {
    let live = true;
    const left = new AbortController();
    setTop(null);
    setError(null);
    void call("workbench.dimension", { request: JSON.parse(body) as Req, dimension, label_key: null }, undefined, undefined, left.signal).then((env) => {
      if (!live) return;
      if (env.ok && env.data) {
        setTop(env.data);
        if (env.data.pulled) onPulled(env.data.pulled);
      } else setError(env.error);
    });
    return () => { live = false; left.abort(); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [body, dimension, tries]);

  return (
    <div className="card stack" data-section={dimension}>
      <div className="row">
        <h3>{title}</h3>
        <Link to={investigate({ ...JSON.parse(body) as Req, view: "ranking", group_by: [{ dimension }] } as Req)}>
          {t("hosts_open_workbench")}
        </Link>
      </div>
      {error && <Unread error={error} onRetry={() => setTries((n) => n + 1)} />}
      {!top && !error && <p className="muted">{t("loading")}</p>}
      {top && <Caveats coverage={top.coverage} />}
      {top && top.rows.length === 0 && <p className="muted">{t("wb_dim_none")}</p>}
      {top && top.rows.length > 0 && (
        <table className="table">
          <tbody>
            {top.rows.map((r) => {
              const key = String(r.keys[0] ?? "");
              const label = dimension === "service" ? serviceWord(key) : shownKey(key, r.display[0]);
              return (
                <tr key={key}>
                  <td>{hostLinks && key ? <HostLink hostKey={key} name={label} section="connections" /> : label} {hostStateTag(key, r.managed[0])}</td>
                  <td className="wb-num">{r.value.toLocaleString()}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {top?.limit_hit && <p className="hint">{t("wb_dim_top", { n: String(top.rows.length) })}</p>}
    </div>
  );
}

function Events({ href, span, onPulled }: { href: string; span: { start: string; end: string }; onPulled: (p: PullInfo) => void }) {
  const lang = useLang();
  const [rows, setRows] = useState<EventRow[] | null>(null);
  const [caveat, setCaveat] = useState<{ coverage: Coverage; limitHit: boolean } | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const req = useMemo<Req>(() => ({ mode: "events", view: "detail", host_hrefs: [href], limit: 50, ...span }), [href, span]);
  const [tries, setTries] = useState(0);

  useEffect(() => {
    let live = true;
    const left = new AbortController();
    setRows(null);
    setCaveat(null);
    setError(null);  // an earlier query's failure is not this one's
    void call("workbench.run", { request: req }, undefined, undefined, left.signal).then((env) => {
      if (!live) return;
      if (env.ok && env.data) {
        setError(null);
        setRows((env.data.result.detail ?? []) as EventRow[]);
        setCaveat({ coverage: env.data.result.coverage, limitHit: env.data.result.limit_hit });
        if (env.data.pulled) onPulled(env.data.pulled);
      } else setError(env.error);
    });
    return () => { live = false; left.abort(); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [req, tries]);

  return (
    <div className="card stack" data-section="events">
      <div className="row"><h3>{t("hosts_events")}</h3><Link to={investigate(req)}>{t("hosts_open_workbench")}</Link></div>
      {error && <Unread error={error} onRetry={() => setTries((n) => n + 1)} />}
      {!rows && !error && <p className="muted">{t("loading")}</p>}
      {caveat && <Caveats coverage={caveat.coverage} limitHit={caveat.limitHit} />}
      {rows && rows.length === 0 && <p className="muted">{t("wb_empty")}</p>}
      {rows && rows.length > 0 && (
        <div className="table-wrap">
          <table className="table">
            <thead><tr><th>{t("evidence_col_time")}</th><th>{t("evidence_col_event_type")}</th>
              <th>{t("evidence_col_severity")}</th><th>{t("evidence_col_actor")}</th></tr></thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.href}><td className="nowrap">{formatTime(r.timestamp, lang)}</td><td>{r.event_type}</td>
                  <td>{r.severity ?? "—"}</td><td>{r.created_by_name ?? r.created_by_kind ?? "—"}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function Tamper({ hostKey, href, tamper, onChange }: {
  hostKey: string; href: string; tamper: HostTamper; onChange: (p: Profile) => void;
}) {
  const lang = useLang();
  const [reason, setReason] = useState("");
  const [process, setProcess] = useState("");
  const [onlyPattern, setOnlyPattern] = useState(true);
  const [confirmRemove, setConfirmRemove] = useState<number | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const readings = [...tamper.readings].reverse();
  const groups = byChange(readings);
  const notes = tamper.annotations.filter((a) => a.host_href === href || a.host_href === null);
  const kind = tamper.pattern.kind;

  const [busy, act] = useAct();
  const [copied, setCopied] = useState<string | null>(null);
  useUnsavedChanges(!busy && (reason.trim() !== "" || process.trim() !== ""));  // on its way: not lost by leaving
  const typed = useRef({ reason, process });
  typed.current = { reason, process };

  const add = (e: FormEvent) => {
    e.preventDefault();
    void act(async () => {
      const sent = { reason, process };
      const env = await call("hosts.tamper_note_add", { key: hostKey, reason: reason.trim(),
        process: process.trim() || null, pattern: onlyPattern ? kind : null });
      if (!env.ok || !env.data) { setError(env.error); return; }
      // what was typed while it was on its way is the next note's
      if (typed.current.reason === sent.reason) setReason("");
      if (typed.current.process === sent.process) setProcess("");
      setError(null);
      announce(t("hosts_tamper_note_added"));
      onChange(env.data);
    });
  };
  const remove = (id: number) => act(async () => {
    const env = await call("hosts.tamper_note_remove", { key: hostKey }, { note_id: String(id) });
    if (!env.ok || !env.data) { setError(env.error); return; }
    setConfirmRemove(null);
    announce(t("hosts_tamper_note_removed"));
    onChange(env.data);
    focusSoon("[data-role=tamper-note-form] input[name=reason]");
  });
  const copy = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);  // not there on a page opened over plain http
      setCopied(text);
      announce(t("copied"));
    } catch {
      setCopied(null);
      setError({ code: "copy_failed", message_key: "copy_failed", params: {}, field: null });
    }
  };

  return (
    <div className="card stack" data-section="tamper">
      <h2>{t("hosts_tamper")}</h2>
      {tamper.readings.length === 0 ? <p className="muted">{t("hosts_tamper_none")}</p> : (
        <>
          <p data-role="tamper-pattern">
            {t("hosts_tamper_pattern", { pattern: word(PATTERN_KEYS, kind), n: String(tamper.pattern.n) })}
            {tamper.pattern.median_minutes !== null && <> {t("hosts_tamper_median", { m: String(Math.round(tamper.pattern.median_minutes)) })}</>}
          </p>
          {tamper.signal_capability !== "supported" && <p className="hint">{t("hosts_tamper_no_signal")}</p>}
          <h3>{t("hosts_tamper_readings")}</h3>
          <p className="hint">{t("hosts_tamper_grouped")}</p>
          <div className="table-wrap">
            <table className="table" data-role="tamper-groups">
              <thead><tr><th>{t("evidence_col_time")}</th><th>{t("hosts_tamper_process")}</th><th>{t("hosts_tamper_actions")}</th></tr></thead>
              <tbody>
                {groups.slice(0, GROUPS_SHOWN).map((g) => (
                  <tr key={g.key}>
                    <td className="nowrap">{formatTime(g.at, lang)}</td>
                    <td>{g.process ?? t("hosts_tamper_no_process")}</td>
                    <td>{[g.actions.map((a) => word(ACTION_KEYS, a)).join(t("list_separator")), t("hosts_tamper_group_count", { n: String(g.count) })].filter(Boolean).join(" · ")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {groups.length > GROUPS_SHOWN && <p className="hint">{t("hosts_tamper_groups_shown", { n: String(GROUPS_SHOWN), total: String(groups.length) })}</p>}
          <Disclosure role="tamper-each" summary={t("hosts_tamper_each", { n: String(readings.length) })}>
          <div className="table-wrap">
            <table className="table" data-role="tamper-readings">
              <thead><tr><th>{t("evidence_col_time")}</th><th>{t("hosts_tamper_process")}</th><th>{t("hosts_tamper_actions")}</th></tr></thead>
              <tbody>
                {readings.slice(0, READINGS_SHOWN).map((r, i) => (
                  <tr key={i}>
                    <td className="nowrap">{formatTime(r.at, lang)}</td>
                    <td>{r.has_process_info ? `${r.process}${r.pid !== null ? ` (PID ${r.pid})` : ""}` : t("hosts_tamper_no_process")}</td>
                    <td>{r.actions.length ? r.actions.map((a) => word(ACTION_KEYS, a)).join(t("list_separator"))
                      : r.num_events !== null ? t("hosts_tamper_num_events", { n: String(r.num_events) }) : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {readings.length > READINGS_SHOWN && <p className="hint">{t("hosts_tamper_shown", { n: String(READINGS_SHOWN), total: String(readings.length) })}</p>}
          </Disclosure>
          {tamper.timeline.length > 0 && (
            <>
              <h3>{t("hosts_tamper_timeline")}</h3>
              <div className="table-wrap"><table className="table">
                <tbody>
                  {tamper.timeline.map((e, i) => (
                    <tr key={i}><td className="nowrap">{formatTime(e.at, lang)}</td><td>{e.event_type}</td><td>{e.summary}</td></tr>
                  ))}
                </tbody>
              </table></div>
            </>
          )}
          <Disclosure summary={t("hosts_tamper_guidance")}>
          <ul className="stack" data-role="tamper-guidance">
            {tamper.guidance.map((c) => (
              <li key={c.text}>
                <p className="hint">{t(c.purpose_key)}</p>
                <div className="row">
                  <code className="cmd">{c.text}</code>
                  <button type="button" className="btn-quiet" data-role="tamper-copy" aria-label={t("inv_named", { action: t("hosts_copy"), name: c.text })}
                          onClick={() => void copy(c.text)}>
                    {copied === c.text ? t("copied") : t("hosts_copy")}
                  </button>
                </div>
              </li>
            ))}
          </ul>
          </Disclosure>
        </>
      )}
      <h3>{t("hosts_tamper_notes")}</h3>
      <p className="hint">{t("hosts_tamper_notes_hint")}</p>
      {error && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
      <ul className="stack" data-role="tamper-notes">
        {notes.map((n) => (
          <li key={n.id} className="row">
            <span>{n.reason}</span>
            {n.pattern && <span className="badge">{word(PATTERN_KEYS, n.pattern)}</span>}
            {n.process && <span className="badge">{n.process}</span>}
            {n.host_href === null && <span className="badge">{t("hosts_tamper_note_all")}</span>}
            <span className="hint">{t("hosts_tamper_explains", { n: String(tamper.explained[String(n.id)] ?? 0) })}</span>
            {confirmRemove === n.id
              ? <Confirm role="tamper-remove-confirm" busy={busy} text={t("hosts_tamper_note_remove_confirm")} action={t("hosts_tamper_note_remove")}
                         onConfirm={() => void remove(n.id)} onCancel={() => setConfirmRemove(null)} />
              : <button type="button" className="btn-text" data-role="tamper-remove" aria-label={t("inv_named", { action: t("wb_remove"), name: n.reason })}
                        onClick={() => setConfirmRemove(n.id)}>{t("wb_remove")}</button>}
          </li>
        ))}
      </ul>
      <form className="row" onSubmit={add} data-role="tamper-note-form">
        <input name="reason" aria-label={t("hosts_tamper_reason")} value={reason} onChange={(e) => setReason(e.target.value)} placeholder={t("hosts_tamper_reason")} required />
        <input name="process" aria-label={t("hosts_tamper_process_opt")} value={process} onChange={(e) => setProcess(e.target.value)} placeholder={t("hosts_tamper_process_opt")} />
        <label className="row">
          <input type="checkbox" checked={onlyPattern} onChange={(e) => setOnlyPattern(e.target.checked)} />
          {t("hosts_tamper_only_pattern", { pattern: word(PATTERN_KEYS, kind) })}
        </label>
        <button type="submit" className="btn-quiet" aria-busy={busy || undefined}>{t("hosts_tamper_note_add")}</button>
      </form>
    </div>
  );
}

function Ransomware({ hostKey, initial }: { hostKey: string; initial: HostRansomware }) {
  const [rw, setRw] = useState<HostRansomware>(initial);
  const [asked, setAsked] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const b = rw.breakdown;
  const ask = async () => {
    setBusy(true);
    const env = await call("hosts.ransomware_allows", { key: hostKey });
    setBusy(false);
    if (env.ok && env.data) {
      setRw(env.data);
      setAsked(true);
      setError(null);
    } else setError(env.error);
  };
  const pct = (v: number | null) => (v === null ? "—" : `${Math.round(v)}%`);
  // the services nothing uses (sixty of seventy on one lab host) are kept, folded: they cost no score
  const used = b.services.filter((s) => !idleService(s));
  const idle = b.services.filter(idleService);
  const table = (services: typeof b.services) => (
        <div className="table-wrap">
          <table className="table" data-role="rw-services">
            <thead><tr><th>{t("rpt_col_name")}</th><th>{t("rpt_col_service")}</th><th>{t("evidence_col_severity")}</th>
              <th>{t("rpt_rw_col_state")}</th><th>{t("rpt_rw_col_weight")}</th><th>{t("rpt_rw_col_coverage")}</th>
              <th>{t("rpt_rw_col_contribution")}</th><th>{t("hosts_rw_traffic")}</th>{asked && <th>{t("rpt_rw_col_rules")}</th>}</tr></thead>
            <tbody>
              {services.map((s) => {
                const k = `${s.port}/${s.proto}`;
                const rules = rw.allow_rules[k];
                const status = rw.allow_status?.[k];
                return (
                  <tr key={k}>
                    <td>{s.name}</td><td className="nowrap">{portWord(s.port, s.proto)}</td>
                    <td>{s.severity ? word(SEVERITY_KEYS, s.severity.toLowerCase()) : "—"}</td>
                    <td>{s.protection_state ? protectionWord(s.protection_state) : "—"}
                      {s.port_status ? ` · ${portStatusWord(s.port_status)}` : ""}</td>
                    <td className="wb-num">{s.weight ?? "—"}</td>
                    <td className="wb-num">{s.coverage === null ? "—" : `${Math.round(s.coverage * 100)}%`}</td>
                    <td className="wb-num">{s.contribution === null ? "—" : s.contribution.toFixed(1)}</td>
                    <td>{idleService(s) ? t("hosts_rw_idle") : word(CLASS_KEYS, s.traffic)}{s.recent_sources ? ` (${s.recent_sources})` : ""}</td>
                    {asked && (
                      <td>
                        {status && ALLOW_KEYS[status] ? t(ALLOW_KEYS[status]) : null}
                        {rules === undefined ? "—" : rules.length === 0 ? (status === "ok" ? t("rpt_rw_allow_none") : null)
                          : rules.map((r) => `${r.ruleset_name}：${r.description || r.href.split("/").pop()}`).join("、")}
                      </td>
                    )}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
  );
  return (
    <div className="card stack" data-section="ransomware">
      <h2>{t("hosts_ransomware")}</h2>
      <p>
        {t("rpt_rw_col_pce_percent")}：{pct(b.pce_percent)}　{t("rpt_rw_col_computed")}：{pct(b.computed_percent)}
      </p>
      {b.contradiction && <p className="notice">{t("hosts_rw_contradiction")}</p>}
      {b.approximate && <p className="hint">{t("hosts_rw_approx")}</p>}
      {b.services.length === 0 ? <p className="muted">{t("hosts_rw_none")}</p> : used.length === 0
        ? <p className="muted" data-role="rw-none-used">{t("hosts_rw_none_used")}</p> : table(used)}
      {idle.length > 0 && <Disclosure role="rw-idle" summary={t("hosts_rw_idle_more", { n: String(idle.length) })}>{table(idle)}</Disclosure>}
      <p className="hint">{t("hosts_rw_allow_hint")}</p>
      {error && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
      {!asked && b.services.length > 0 && (
        <button type="button" className="btn-quiet" disabled={busy} aria-busy={busy || undefined} onClick={() => void ask()} data-role="rw-allows">
          {busy ? t("loading") : t("hosts_rw_allow_button")}
        </button>
      )}
    </div>
  );
}

/** Quarantine (P6d): the level the inventory holds, put one on or take it off, and what was done to this host. */
function QuarantineSection({ hostKey, name, current, noEffect }: {
  hostKey: string; name: string; current: string | null; noEffect: boolean;
}) {
  const lang = useLang();
  const [open, setOpen] = useState(false);
  const [history, setHistory] = useState<QuarantineAction[] | null>(null);
  const [historyError, setHistoryError] = useState<ApiError | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [outcome, setOutcome] = useState<QuarantineOutcome | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [version, setVersion] = useState(0);

  useEffect(() => {
    let live = true;
    void call("quarantine.history", undefined, undefined, { key: hostKey }).then((env) => {
      if (!live) return;
      // unread is said: a missing record reads as "nothing was done to this host"
      if (env.ok && env.data) {
        setHistory(env.data.actions.slice(0, HISTORY_SHOWN));
        setHistoryError(null);
      } else setHistoryError(env.error);
    });
    return () => { live = false; };
  }, [hostKey, version]);

  async function remove() {
    setConfirming(false);
    setError(null);
    const env = await call("quarantine.remove", { keys: nonEmpty([hostKey]) });
    if (env.ok && env.data) setOutcome(env.data);
    else setError(env.error);
    setVersion((v) => v + 1);
  }

  // Offered when there may be something to take off: the inventory is up to an hour old, so a host quarantined since is
  // known from what was done last here. Only a removal that is known to have worked, or a history that says nothing was
  // done, takes the button away: after a failed one, or with the history unread, it is what the reader needs.
  const last = history?.[0];
  const removable = Boolean(current) || Boolean(historyError) ||
    Boolean(last && !(last.action === "remove" && (last.result === "ok" || last.result === "not_quarantined")));

  return (
    <div className="card stack" data-section="quarantine">
      <h2>{t("q_title")}</h2>
      <p data-role="q-current">{current ? t("q_current", { level: t(LEVEL_KEYS[current] ?? current) }) : t("q_current_none")}</p>
      {noEffect && <p className="notice" data-role="q-no-effect">{t("hosts_q_no_effect")}</p>}
      <p className="hint">{t("q_policy_decides")} {t("q_inventory_lag")}</p>
      <div className="row">
        <button type="button" className="btn-quiet" data-role="q-open" onClick={() => setOpen(true)}>{t("q_open")}</button>
        {removable && !confirming && (
          <button type="button" className="btn-danger" data-role="q-remove" onClick={() => setConfirming(true)}>{t("q_remove")}</button>
        )}
        {confirming && (
          <button type="button" className="btn-primary" data-role="q-remove-confirm" onClick={() => void remove()}>
            {t("q_remove_confirm", { host: name })}
          </button>
        )}
      </div>
      {error && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
      {outcome && <Outcome outcome={outcome} />}
      {open && <QuarantineDialog hosts={[{ key: hostKey, name }]} onClose={() => setOpen(false)}
        onDone={() => setVersion((v) => v + 1)} />}
      {historyError && (
        <p className="form-error" data-role="q-history-error" role="alert">
          {t("q_history_unread")} {t(historyError.message_key, historyError.params)}
        </p>
      )}
      {history && history.length > 0 && (
        <>
          <h3>{t("q_history")}</h3>
          <ul className="plain-list" data-role="q-history">
            {history.map((a) => (
              <li key={a.id}>
                {formatTime(a.at, lang)} · {a.by} · {a.action === "apply" ? t("q_history_apply", { level: t(LEVEL_KEYS[a.level ?? ""] ?? a.level ?? "") })
                  : t("q_history_remove")} · {word(STATUS_KEYS, a.result)}{a.detail ? ` · ${word(DETAIL_KEYS, a.detail)}` : ""}
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

export function HostProfile() {
  const [params] = useSearchParams();
  const key = params.get("key") ?? "";
  const lang = useLang();
  const [profile, setProfile] = useState<Profile | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [hours, setHours] = useState(24);
  const [pulled, setPulled] = useState<PullInfo | null>(null);
  // "the last 24 hours" ends now: again for each host opened, not when the page was first drawn
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const span = useMemo(() => period(hours), [hours, key]);
  const [seenAs, setSeenAs] = useState<string | null>(null);
  const [alerts, setAlerts] = useState<AlertList | null>(null);
  const [alertsError, setAlertsError] = useState<ApiError | null>(null);
  const [alertsTry, setAlertsTry] = useState(0);
  // what was pulled from the PCE is said for this host and period only
  useEffect(() => setPulled(null), [key, span]);

  // the alerts about this host in the last 7 days: its own section, and the count in the page's first sentence
  useEffect(() => {
    let live = true;
    setAlerts(null);
    setAlertsError(null);
    void call("alerts.list", undefined, undefined, { device: key, days: String(ALERT_DAYS) }).then((env) => {
      if (!live) return;
      if (env.ok && env.data) setAlerts(env.data);
      else setAlertsError(env.error);
    });
    return () => { live = false; };
  }, [key, alertsTry]);
  // Arriving with #section (from an alert, a report, a list): that section is brought into view and marked for a
  // moment — again when the page's data lands, as what comes late moves the sections above it.
  const { hash } = useLocation();
  useEffect(() => {
    if (!hash || !profile) return undefined;
    const el = document.getElementById(hash.slice(1));
    if (!el) return undefined;
    // the line naming the host right above the section comes into view with it: landing in the middle of the page,
    // the reader saw whose connections these were nowhere
    (document.querySelector<HTMLElement>("[data-role=arrived-host]") ?? el).scrollIntoView({ block: "start" });
    el.setAttribute("data-arrived", "true");
    const timer = window.setTimeout(() => el.removeAttribute("data-arrived"), 1500);
    return () => window.clearTimeout(timer);
  // (keyed on which host and whether its alerts are in — not on the objects, which change when a note is added)
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hash, profile?.key, alerts !== null]);
  const arrivedAt = hash.slice(1);

  const [profileTry, setProfileTry] = useState(0);
  useEffect(() => {
    let live = true;  // a slower answer for the host left behind must not replace this one
    setProfile(null);
    setError(null);
    void call("hosts.profile", undefined, undefined, { key }).then((env) => {
      if (!live) return;
      if (env.ok && env.data) setProfile(env.data);
      else setError(env.error);
    });
    return () => { live = false; };
  }, [key, profileTry]);

  // No name in the store (lightweight mode keeps no flows): the name or address its own traffic carries.
  useEffect(() => {
    setSeenAs(null);
    if (!profile || profile.named) return;
    let live = true;
    const ask = async (s: "src" | "dst") => {
      const env = await call("workbench.run", { request: { mode: "flows", view: "detail", limit: 1, ...span,
        condition: { [s]: { hrefs: [profile.key] } } } });
      const row = env.ok && env.data ? (env.data.result.detail?.[0] as FlowRow | undefined) : undefined;
      return row ? (s === "dst" ? row.dst_hostname ?? row.dst_ip : row.src_hostname ?? row.src_ip) : null;
    };
    void (async () => {
      const found = (await ask("dst")) ?? (await ask("src"));
      if (live && found) setSeenAs(found);
    })();
    return () => { live = false; };
  }, [profile, span]);

  // one sentence about a gap, said once at the head of the page (the sections hand theirs up)
  const [gapCounts, setGapCounts] = useState<Record<string, number>>({});
  const noteGap = useCallback((sentence: string) => {
    setGapCounts((now) => ({ ...now, [sentence]: (now[sentence] ?? 0) + 1 }));
    return () => setGapCounts((now) => ({ ...now, [sentence]: Math.max(0, (now[sentence] ?? 0) - 1) }));
  }, []);
  const gapNotes = Object.keys(gapCounts).filter((g) => (gapCounts[g] ?? 0) > 0);

  if (error) return <section className="page" data-role="host-unread"><Unread error={error} onRetry={() => setProfileTry((n) => n + 1)} /></section>;
  if (!profile) return <section className="page"><p className="muted">{t("loading")}</p></section>;

  const side: EndpointFilter = profile.address ? { ips: [profile.address] } : { hrefs: [profile.key] };
  const flows = (condition: FlowCondition1): Req => ({ mode: "flows", view: "detail", condition, metric: "connections",
    group_by: [], limit: 200, ...span });
  const into = flows({ dst: side });
  const blocked = flows({ dst: side, decisions: ["potentially_blocked"] });
  const id = profile.identity;
  const mode = id?.enforcement_mode ?? null;

  return (
    <GapsContext.Provider value={noteGap}>
    <section className="page" data-role="host-profile">
      <p><Link to="/fleet">{t("hosts_back_to_search")}</Link></p>
      <div className="page-head">
        <div><h1>{seenAs ?? profile.name}</h1><Purpose>{t("purpose_host")}</Purpose></div>
        <label>
          {t("wb_period")}
          <select name="period" value={hours} onChange={(e) => setHours(Number(e.target.value))}>
            {PERIODS.map(([k, h]) => <option key={k} value={h}>{t(k)}</option>)}
          </select>
        </label>
      </div>
      <p className="page-conclusion" data-role="page-conclusion">{conclusion(profile, seenAs ?? profile.name, alerts)}</p>
      {alerts?.hosts_recorded_since && (
        <p className="hint" data-role="alerts-since">{t("host_alerts_since", { date: formatTime(alerts.hosts_recorded_since, lang) })}</p>
      )}
      {gapNotes.map((g) => <p key={g} className="notice" data-role="caveat">{g}</p>)}
      <div className="card stack host-section" id="status" data-section="identity">
        {!profile.managed && <p className="notice">{t(profile.address ? "hosts_unmanaged" : "hosts_unmanaged_workload")}</p>}
        {profile.managed && !profile.in_inventory && <p className="notice">{t("hosts_not_in_inventory")}</p>}
        {id && (
          <dl className="host-facts">
            <dt>{t("hosts_mode")}</dt><dd data-role="host-mode">{mode ? modeWord(mode) : "—"}</dd>
            <dt>{t("hosts_os")}</dt><dd>{id.os_id ?? "—"}</dd>
            <dt>{t("hosts_ven")}</dt><dd>{[id.ven_version, id.agent_status].filter(Boolean).join(" · ") || "—"}</dd>
            <dt>{t("hosts_heartbeat")}</dt><dd>{id.last_heartbeat_at ? formatTime(id.last_heartbeat_at, lang) : "—"}</dd>
            <dt>{t("hosts_policy_sync")}</dt><dd data-role="host-sync">{id.policy_sync_state ? syncWord(id.policy_sync_state) : "—"}</dd>
            <dt>{t("hosts_labels")}</dt>
            <dd>{Object.entries(profile.labels).map(([k, v]) => <span key={k} className="badge">{k}={v}</span>)}</dd>
          </dl>
        )}
        {profile.exposure && (
          <p data-role="host-exposure">
            {t("hosts_exposure", { now: String(profile.exposure.reach_now), enforced: String(profile.exposure.reach_enforced) })}
            {profile.exposure.pivot_now && <> {t("hosts_pivot")}</>}
            {profile.exposure.asset && <> {t("hosts_asset_sources", { n: String(profile.exposure.asset.sources_now) })}</>}
            {" "}
            <Link to={`/detect?${new URLSearchParams({ [profile.exposure.asset ? "asset" : "host"]: profile.key }).toString()}`}
              data-role="open-lateral">{t("lat_on_page")}</Link>
          </p>
        )}
      </div>
      {arrivedAt === "quarantine" && <Arrived name={seenAs ?? profile.name} />}
      <div id="quarantine" className="host-section">
        {profile.quarantine?.eligible ? (
          <QuarantineSection hostKey={profile.key} name={seenAs ?? profile.name} current={profile.labels["Quarantine"] ?? null}
                             noEffect={profile.quarantine.no_enforcement} />
        ) : (
          <p className="card hint" data-role="q-not-eligible">
            {t(profile.quarantine?.reason === "unmanaged" ? "alert_q_unmanaged" : "alert_q_not_in_inventory")}
          </p>
        )}
      </div>
      {arrivedAt === "alerts" && <Arrived name={seenAs ?? profile.name} />}
      <div id="alerts" className="host-section">
        <Panel title={t("hosts_alerts_title")} role="host-alerts"><HostAlerts hostKey={profile.key} alerts={alerts}
          error={alertsError} onRetry={() => setAlertsTry((n) => n + 1)} /></Panel>
      </div>
      {arrivedAt === "different" && <Arrived name={seenAs ?? profile.name} />}
      <div id="different" className="host-section">
        <Panel title={t("hosts_different_title")} role="different-panel"><Different profile={profile} said={alerts?.items.slice(0, ALERTS_SHOWN).map((a) => `${a.detection_id}|${a.subject_key}`) ?? []} /></Panel>
      </div>
      {arrivedAt === "tamper" && <Arrived name={seenAs ?? profile.name} />}
      <div id="tamper" className="host-section">
        {profile.tamper && <Tamper key={profile.key} hostKey={profile.key} href={profile.key} tamper={profile.tamper}
          onChange={(p) => setProfile((now) => (now && now.key === p.key ? p : now))} />}
      </div>
      {arrivedAt === "usual" && <Arrived name={seenAs ?? profile.name} />}
      <div id="usual" className="host-section">
        <Panel title={t("hosts_usual_title")} role="usual"><Usual profile={profile} /></Panel>
      </div>
      {pulled && <Pulled info={pulled} />}
      {arrivedAt === "connections" && <Arrived name={seenAs ?? profile.name} />}
      <div className="host-grid host-section" id="connections">
        <HostTop title={t("hosts_who_connects")} req={into} dimension="src_host" hostLinks onPulled={setPulled} />
        <HostTop title={t("hosts_ports")} req={into} dimension="service" hostLinks={false} onPulled={setPulled} />
        <HostTop title={t("hosts_outbound")} req={flows({ src: side })} dimension="dst_host" hostLinks onPulled={setPulled} />
      </div>
      {arrivedAt === "would-block" && <Arrived name={seenAs ?? profile.name} />}
      <div className="host-grid host-section" id="would-block">
        <HostTop title={t("hosts_mode_switch")} req={blocked} dimension="src_host" hostLinks onPulled={setPulled} />
        <HostTop title={t("hosts_mode_switch_ports")} req={blocked} dimension="service" hostLinks={false} onPulled={setPulled} />
      </div>
      {mode === "full" && <p className="hint">{t("hosts_mode_switch_full")}</p>}
      {arrivedAt === "ransomware" && <Arrived name={seenAs ?? profile.name} />}
      <div id="ransomware" className="host-section stack">
        {profile.ransomware_unsupported && <p className="notice">{t("rpt_rw_unsupported")}</p>}
        {profile.ransomware_details && profile.ransomware_details !== "ok" && (
          <p className="notice" data-role="rw-details">{word(DETAILS_KEYS, profile.ransomware_details)}</p>
        )}
        {profile.ransomware && profile.ransomware_details !== "not_rated" && profile.ransomware_details !== "missing" && (
          <Ransomware key={profile.key} hostKey={profile.key} initial={profile.ransomware} />
        )}
      </div>
      {profile.managed && <Events href={profile.key} span={span} onPulled={setPulled} />}
    </section>
    </GapsContext.Provider>
  );
}

/** Above the section a link landed on: whose page this is, which the page's head far above no longer says. */
function Arrived({ name }: { name: string }) {
  return <p className="host-arrived" data-role="arrived-host">{t("hosts_arrived", { name })}</p>;
}

/** The page's first sentence, from what the profile holds: the mode in plain words, whether its VEN is in contact,
 * how many alerts of the last 7 days are about it, whether it is quarantined. */
function conclusion(profile: Profile, name: string, alerts: AlertList | null): string {
  const n = alerts ? String(alerts.total) : "…";
  if (!profile.managed) return t("host_conclusion_unmanaged", { name, n });
  const id = profile.identity;
  if (!profile.in_inventory || !id) return t("host_conclusion_gone", { name, n });
  // measured to when the inventory was read, not to now: the inventory is an hour old at most, and a heartbeat
  // set against the clock would call a healthy host lost late in that hour (the 6.4.1 defect)
  const beat = id.last_heartbeat_at ? new Date(id.last_heartbeat_at).getTime() : null;
  const read = new Date(id.fetched_at).getTime();
  const hours = beat === null ? null : Math.floor(((Number.isNaN(read) ? Date.now() : read) - beat) / 3_600_000);
  // under an hour is said as such, never rounded up to "1 hour" (an offline VEN can be that recent)
  const ven = hours === null ? t("host_ven_unknown")
    : id.online !== false && hours < 1 ? t("host_ven_online")
    : hours < 1 ? t("host_ven_lost_under_hour") : t("host_ven_lost", { n: String(hours) });
  const level = profile.labels["Quarantine"];
  return t("host_conclusion_managed", {
    name, n, ven, mode: id.enforcement_mode ? modeWord(id.enforcement_mode) : "—",
    quarantine: level ? t("host_q_in", { level: t(LEVEL_KEYS[level] ?? level) }) : t("host_q_out"),
  });
}

function HostAlerts({ hostKey, alerts, error, onRetry }: {
  hostKey: string; alerts: AlertList | null; error: ApiError | null; onRetry: () => void;
}) {
  const lang = useLang();
  if (error) {
    return (
      <div className="stack" data-role="host-alerts-error">
        <p className="form-error" role="alert">{t("hosts_alerts_unread")} {t(error.message_key, error.params)}</p>
        <p><button type="button" className="btn-quiet" onClick={onRetry}>{t("btn_try_again")}</button></p>
      </div>
    );
  }
  if (!alerts) return <p className="muted">{t("loading")}</p>;
  if (alerts.items.length === 0) return <p className="muted" data-role="host-alerts-none">{t("hosts_alerts_none")}</p>;
  const shown = alerts.items.slice(0, ALERTS_SHOWN);
  return (
    <>
      <ul className="plain-list" data-role="host-alert-list">
        {shown.map((a) => (
          <li key={a.id}>
            <span className="hint num" title={formatTime(a.fired_at, lang)}>{shortTime(a.fired_at)}</span>{" "}
            <SeverityTag severity={a.severity} /> <Link to={`/alerts/${a.id}`}>{a.summary}</Link>
          </li>
        ))}
      </ul>
      {alerts.total > shown.length && (
        <p><Link to={`/?${new URLSearchParams({ device: hostKey }).toString()}`}>
          {t("hosts_alerts_more", { n: String(alerts.total - shown.length) })}
        </Link></p>
      )}
    </>
  );
}

function Usual({ profile }: { profile: Profile }) {
  if (profile.usual_state === "basic_mode") return <NeedsAdvanced what={t("hosts_usual_basic")} />;
  if (!profile.usual) return <p className="muted" data-role="usual-none">{t("hosts_usual_none")}</p>;
  const u = profile.usual;
  const list = (title: string, rows: RankedValue[], role: string) => (
    <div>
      <h3 className="side-h">{title}</h3>
      {rows.length === 0 ? <p className="muted">{t("hosts_usual_empty")}</p> : (
        <ol className="plain-list" data-role={role}>
          {rows.map((r) => <li key={r.key ?? r.value}><HostName name={r.value} /> {r.key && hostStateTag(r.key, r.managed)} <span className="hint num">{r.connections.toLocaleString()}</span></li>)}
        </ol>
      )}
    </div>
  );
  return (
    <div className="stack">
      <p className="hint" data-role="usual-days">{u.days_covered >= 30 ? t("hosts_usual_window")
        : profile.usual_state === "accumulating" ? t("hosts_usual_partial", { days: String(u.days_covered) })
        : t("hosts_usual_days", { days: String(u.days_covered) })}</p>
      <div className="host-grid">
        {list(t("hosts_usual_destinations"), u.top_destinations, "usual-destinations")}
        {list(t("hosts_usual_processes"), u.top_processes, "usual-processes")}
        {list(t("hosts_usual_accounts"), u.top_accounts, "usual-accounts")}
      </div>
    </div>
  );
}

/** said: the alerts listed right above. A detection that raised one of them is not listed a second time. */
function Different({ profile, said }: { profile: Profile; said: string[] }) {
  const lang = useLang();
  if (profile.usual_state === "basic_mode") return <NeedsAdvanced what={t("hosts_different_basic")} />;
  const all = profile.different ?? [];
  const different = all.filter((d) => !said.includes(`${d.detection_id}|${d.fingerprint}`));
  if (different.length === 0) return <p className="muted" data-role="different-none">{t(all.length > 0 ? "hosts_different_said" : "hosts_different_none")}</p>;
  return (
    <ul className="plain-list" data-role="different">
      {different.map((d) => (
        <li key={d.detection_id}><SeverityTag severity={d.severity} /> {d.text}{" "}
          <span className="hint num">{formatTime(d.first_seen, lang)}</span></li>
      ))}
    </ul>
  );
}

function HostRoute() {
  const [params] = useSearchParams();
  // No host named: hosts are found on the VEN overview (2026-11-12); an address that led to the old search still opens.
  if (!params.get("key")) {
    const q = params.get("q");
    return <Navigate to={q ? `/fleet?${new URLSearchParams({ q }).toString()}` : "/fleet"} replace />;
  }
  return <HostProfile />;
}

registerNav({ section: "devices", path: "/hosts", labelKey: "nav_hosts", order: 10, component: HostRoute, hidden: true, under: "/fleet" });
