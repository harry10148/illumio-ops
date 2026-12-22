import { type FormEvent, type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";

import { type ApiError, call } from "../../api/client";
import type { CollectionMode, CollectionSettings, CollectionStatus, CollectionView, SourceStatus } from "../../api/generated";
import { formatTime } from "../../components/ProbeResults";
import { today } from "../../time";
import { Purpose } from "../../components/ui";
import { t, useLang } from "../../i18n";
import { registerNav } from "../../shell/nav";
import { useUnsavedChanges } from "../../shell/unsaved";
import { AllGaps, DataFacts, DiskParts, GAP_KIND_KEYS, ModeCards, SOURCE_KEYS, useDataStatus } from "./Modes";

type BackfillSources = "both" | "events" | "traffic";
const CLEAR_WORD = "CLEAR";  // the server's word (system_collection.CLEAR_WORD), the same in every language
const BACKFILL_SOURCE_KEYS: Record<BackfillSources, string> = {
  both: "backfill_sources_both", events: "backfill_sources_events", traffic: "backfill_sources_traffic",
};
const REASON_KEYS: Record<string, string> = {
  another_pce: "reason_another_pce",
  rate_limit: "reason_rate_limit",
  timeout: "reason_timeout",
  unreachable: "reason_unreachable",
  tls: "reason_tls",
  auth: "reason_auth",
  pce_error: "reason_pce_error",
  other: "reason_other",
};
const CAP_KEYS: Record<string, string> = {
  ransomware_risk: "cap_ransomware_risk",
  ransomware_org_summary: "cap_ransomware_org_summary",
  visibility_level: "cap_visibility_level",
  tamper_signal: "cap_tamper_signal",
  draft_recompute: "cap_draft_recompute",
};
const MODES: { value: CollectionMode; labelKey: string; hintKey: string }[] = [
  { value: "lightweight", labelKey: "mode_lightweight", hintKey: "mode_lightweight_hint" },
  { value: "alert", labelKey: "mode_alert", hintKey: "mode_alert_hint" },
  { value: "full", labelKey: "mode_full", hintKey: "mode_full_hint" },
];
const CAP_STATE_KEYS: Record<string, string> = {
  supported: "cap_state_supported",
  unsupported: "cap_state_unsupported",
  unknown: "cap_state_unknown",
};

/** A label from a key table; an unknown value is shown as it is rather than guessed. */
function label(keys: Record<string, string>, value: string): string {
  const key = keys[value];
  return key ? t(key) : value;
}

function ago(seconds: number): string {
  if (seconds < 120) return t("ago_seconds", { n: String(seconds) });
  if (seconds < 7200) return t("ago_minutes", { n: String(Math.round(seconds / 60)) });
  return t("ago_hours", { n: String(Math.round(seconds / 3600)) });
}

function bytes(n: number): string {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let v = n;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i += 1;
  }
  return `${v.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

function sourceLine(s: SourceStatus): { tone: string; text: string } {
  if (!s.collected) return { tone: "neutral", text: t("collection_not_in_mode") };
  if (s.consecutive_failures > 0) {
    const reason = label(REASON_KEYS, s.last_error_reason ?? "other");
    return { tone: "crit", text: t("collection_failing", { n: String(s.consecutive_failures), reason }) };
  }
  if (s.last_ok_at === null) return { tone: "neutral", text: t("collection_never_run") };
  const lag = ago(s.lag_seconds ?? 0);
  return s.stale ? { tone: "warn", text: t("collection_stale", { ago: lag }) } : { tone: "ok", text: t("collection_ok_ago", { ago: lag }) };
}

interface Form {
  enabled: boolean;
  mode: CollectionMode;
  traffic_min: string;
  events_min: string;
  inventory_min: string;
  rate: string;
  backfill_days: string;
  disk_gb: string;
  flow_days: string;
  event_days: string;
  rollup_days: string;
  baseline_days: string;
  archive_enabled: boolean;
  archive_days: string;
  alert_days: string;
  report_days: string;
}

function toForm(v: CollectionView): Form {
  const c = v.settings;
  return {
    enabled: c.enabled,
    mode: c.mode ?? "full",
    traffic_min: String(c.traffic_interval_seconds / 60),
    events_min: String(c.events_interval_seconds / 60),
    inventory_min: String(c.inventory_interval_seconds / 60),
    rate: String(c.rate_limit_per_minute),
    backfill_days: String(c.backfill_days),
    disk_gb: String(c.disk_free_warn_gb),
    flow_days: String(c.retention.flow_days),
    event_days: String(c.retention.event_days),
    rollup_days: String(c.retention.rollup_days),
    baseline_days: String(c.retention.baseline_days),
    archive_enabled: c.archive.enabled,
    archive_days: String(c.archive.retention_days),
    alert_days: String(v.alert_retention_days),
    report_days: String(v.report_retention_days),
  };
}

function fromForm(f: Form): CollectionSettings {
  const n = (v: string) => Number(v.trim());
  return {
    enabled: f.enabled,
    mode: f.mode,
    traffic_interval_seconds: Math.round(n(f.traffic_min) * 60),
    events_interval_seconds: Math.round(n(f.events_min) * 60),
    inventory_interval_seconds: Math.round(n(f.inventory_min) * 60),
    rate_limit_per_minute: n(f.rate),
    backfill_days: n(f.backfill_days),
    disk_free_warn_gb: n(f.disk_gb),
    retention: { flow_days: n(f.flow_days), event_days: n(f.event_days), rollup_days: n(f.rollup_days), baseline_days: n(f.baseline_days) },
    archive: { enabled: f.archive_enabled, retention_days: n(f.archive_days) },
  };
}

/** The two rules that span several fields are explained in words, not as "some fields are not valid". */
function settingsError(e: ApiError): string {
  if (e.field === "settings.retention") return t("err_retention_order");
  if (e.field === "settings.archive") return t("err_archive_retention_short");
  return t(e.message_key, e.params);
}

export function Collection() {
  const lang = useLang();
  const [status, setStatus] = useState<CollectionStatus | null>(null);
  const [revision, setRevision] = useState<number | null>(null);
  const [form, setForm] = useState<Form | null>(null);
  const [loadedForm, setLoadedForm] = useState<Form | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const [range, setRange] = useState<{ start: string; end: string; sources: BackfillSources }>(
    { start: today(), end: today(), sources: "both" });
  const [retentionNote, setRetentionNote] = useState(false);
  const [retentionError, setRetentionError] = useState<ApiError | null>(null);
  const [clearWord, setClearWord] = useState("");
  const [cleared, setCleared] = useState<{ moved: string | null } | null>(null);
  const [clearError, setClearError] = useState<ApiError | null>(null);
  const [clearing, setClearing] = useState(false);
  const [backfilling, setBackfilling] = useState(false);
  const [runningRetention, setRunningRetention] = useState(false);
  const [backfillNote, setBackfillNote] = useState<string | null>(null);
  const [backfillError, setBackfillError] = useState<ApiError | null>(null);
  const formRef = useRef<HTMLFormElement>(null);
  useUnsavedChanges(Boolean(form && loadedForm && JSON.stringify(form) !== JSON.stringify(loadedForm)), formRef);

  const refresh = useCallback(async () => {
    const env = await call("system.collection.status");
    if (env.ok && env.data) setStatus(env.data);
  }, []);

  useEffect(() => {
    void call("system.collection.get").then((env) => {
      if (env.ok && env.data) {
        setRevision(env.data.revision);
        setForm(toForm(env.data));
        setLoadedForm(toForm(env.data));
      } else setError(env.error);
    });
    void refresh();
    const timer = window.setInterval(() => void refresh(), 30000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  const set = <K extends keyof Form>(key: K, value: Form[K]) => {
    if (!form) return;
    setForm({ ...form, [key]: value });
    setSaved(false);
  };

  async function save(e: FormEvent) {
    e.preventDefault();
    if (!form || revision === null) return;
    setBusy(true);
    const env = await call("system.collection.update", { revision, settings: fromForm(form),
      alert_retention_days: Number(form.alert_days.trim() || NaN), report_retention_days: Number(form.report_days.trim() || NaN) });
    setBusy(false);
    if (env.ok && env.data) {
      setRevision(env.data.revision);
      setForm(toForm(env.data));
      setLoadedForm(toForm(env.data));
      setError(null);
      setSaved(true);
    } else {
      setError(env.error);
      setSaved(false);
    }
  }

  async function startBackfill(e: FormEvent) {
    e.preventDefault();
    if (backfilling) return;
    setBackfilling(true);
    const env = await call("system.collection.backfill", { start: range.start, end: range.end, sources: range.sources });
    setBackfilling(false);
    if (env.ok && env.data) {
      setBackfillError(null);
      setBackfillNote(t("backfill_started", { start: range.start, end: range.end })
        + " " + t("backfill_started_reads", { what: t(BACKFILL_SOURCE_KEYS[range.sources]) }));
      void refresh();
    } else {
      setBackfillNote(null);
      setBackfillError(env.error);
    }
  }

  async function runRetention() {
    if (runningRetention) return;
    setRunningRetention(true);
    const env = await call("system.collection.retention_run", {});
    setRunningRetention(false);
    setRetentionNote(Boolean(env.ok && env.data?.queued));
    setRetentionError(env.ok ? null : env.error);
  }

  async function clearCollected(e: FormEvent) {
    e.preventDefault();
    setClearing(true);
    const env = await call("system.collection.clear", { confirm: clearWord });
    setClearing(false);
    setClearWord("");
    if (env.ok && env.data) {
      setCleared({ moved: env.data.archive_moved_to });
      setClearError(null);
      void refresh();
    } else {
      setCleared(null);
      setClearError(env.error);
    }
  }

  /** A mode brings its suggested retention with it; the operator can still change the numbers. */
  const chooseMode = (mode: CollectionMode) => {
    if (!form) return;
    const next = { ...form, mode };
    if (mode === "alert") Object.assign(next, { flow_days: "8", rollup_days: "8" });  // a weekly report reads locally
    if (mode === "full" && Number(form.flow_days) < Number(form.baseline_days)) {
      Object.assign(next, { flow_days: "35", rollup_days: String(Math.max(90, Number(form.rollup_days) || 0)) });
    }
    setForm(next);
    setSaved(false);
  };

  const num = (key: keyof Form, text: string, hint?: ReactNode) => (
    <label>
      {text}
      <input name={key} inputMode="numeric" value={String(form?.[key] ?? "")}
             onChange={(e) => set(key, e.target.value as Form[typeof key])} />
      {hint && <span className="hint">{hint}</span>}
    </label>
  );
  const { data, error: dataError } = useDataStatus(JSON.stringify([status?.open_gaps, status?.mode, status?.binding_host,
    status?.sources.map((s) => s.last_ok_at)]));
  // the alert rules and the reports pages send the reader here for how long they are kept
  const { hash } = useLocation();
  const loaded = form !== null && (data !== null || dataError !== null);
  useEffect(() => {
    if (loaded && hash === "#retention") document.getElementById("retention")?.scrollIntoView({ block: "start" });
  }, [loaded, hash]);

  return (
    <section className="page stack">
      <div className="page-title"><h1>{t("nav_system_collection")}</h1><Purpose>{t("purpose_system_collection")}</Purpose></div>
      {dataError && <p className="form-error" role="alert">{t(dataError.message_key, dataError.params)}</p>}
      {data && <ModeCards data={data} />}
      {form && (
        <form ref={formRef} className="card stack" onSubmit={save} data-role="collection-settings">
          <h2>{t("collection_settings_title")}</h2>
          <div className="form-grid">
          <label className="check span-all">
            <input type="checkbox" name="enabled" checked={form.enabled} onChange={(e) => set("enabled", e.target.checked)} />
            {t("collection_enabled")}
          </label>
          <label className="span-all">
            {t("collection_mode")}
            <select name="mode" value={form.mode} onChange={(e) => chooseMode(e.target.value as CollectionMode)}>
              {MODES.map((m) => <option key={m.value} value={m.value}>{t(m.labelKey)}</option>)}
            </select>
            <span className="hint">{t(MODES.find((m) => m.value === form.mode)?.hintKey ?? "mode_full_hint")}</span>
          </label>
          </div>
          <h3>{t("collection_group_reading")}</h3>
          <div className="form-grid">
          {num("traffic_min", t("collection_traffic_minutes"))}
          {num("events_min", t("collection_events_minutes"))}
          {num("inventory_min", t("collection_inventory_minutes"))}
          {num("rate", t("collection_rate_limit"))}
          {num("backfill_days", t("collection_backfill_days"))}
          {num("disk_gb", t("collection_disk_warn_gb"))}
          </div>
          <h3 id="retention">{t("collection_group_retention")}</h3>
          <div className="form-grid" data-role="retention">
          {num("flow_days", t("retention_flow_days"))}
          {num("event_days", t("retention_event_days"))}
          {num("rollup_days", t("retention_rollup_days"))}
          {num("baseline_days", t("retention_baseline_days"))}
          {num("alert_days", t("rules_retention"), t(form.alert_days.trim() === "0" ? "rules_retention_forever" : "rules_retention_hint"))}
          {num("report_days", t("gui_reports_retention"), t("gui_reports_retention_hint"))}
          <label className="check">
            <input type="checkbox" name="archive_enabled" checked={form.archive_enabled}
                   onChange={(e) => set("archive_enabled", e.target.checked)} />
            {t("archive_enabled")}
          </label>
          {num("archive_days", t("archive_retention_days"))}
          </div>
          <p className="hint">{t("retention_dlq_elsewhere")} <Link to="/siem">{t("nav_siem")}</Link></p>
          {error && (
            <div className="form-error" role="alert">
              {settingsError(error)}
            </div>
          )}
          {saved && <p className="form-ok" role="status">{t("saved_ok")}</p>}
          <div className="actions">
            <button type="submit" className="btn-primary" disabled={busy} aria-busy={busy || undefined}>{t("btn_save")}</button>
          </div>
        </form>
      )}
      <div className="card stack" data-role="data-status">
        <h2>{t("collection_state_title")}</h2>
        {status && (
          <div data-role="collection-status">
            {!status.enabled && <p className="notice">{t("collection_disabled")}</p>}
            {!status.pce_configured && <p className="notice">{t("collection_pce_missing")}</p>}
            {status.binding_host && <p className="hint">{t("collection_bound_to", { host: status.binding_host })}</p>}
            <ul className="status-list">
              {status.sources.map((s) => {
                const line = sourceLine(s);
                return (
                  <li key={s.source} data-source={s.source}>
                    <span className="status-name">{label(SOURCE_KEYS, s.source)}</span>
                    <span className="badge" data-tone={line.tone}>{line.text}</span>
                    {s.last_ok_at && <span className="hint">{t("collection_last_ok", { at: formatTime(s.last_ok_at, lang) })}</span>}
                    {s.consecutive_failures > 0 && s.last_error && <span className="hint">{s.last_error}</span>}
                  </li>
                );
              })}
            </ul>
          </div>
        )}
        {data && <DataFacts data={data} />}
        {status && (
          <div data-role="collection-gaps">
            <h3>{t("collection_gaps_title")}</h3>
            {status.open_gaps.length === 0 ? (
              <p className="muted">{t("collection_gaps_none")}</p>
            ) : (
              <ul className="status-list">
                {status.open_gaps.map((g) => (
                  <li key={`${g.source}-${g.window_start}`} data-kind={g.kind}>
                    {t("gap_line", {
                      source: label(SOURCE_KEYS, g.source),
                      start: formatTime(g.window_start, lang),
                      end: formatTime(g.window_end, lang),
                      kind: label(GAP_KIND_KEYS, g.kind),
                    })}
                  </li>
                ))}
              </ul>
            )}
            {status.open_gaps_truncated && <p className="hint">{t("collection_gaps_more")}</p>}
          </div>
        )}
        {data && <AllGaps data={data} />}
      </div>
      {(data || status) && (
        <div className="card stack" data-role="disk">
          <h2>{t("modes_disk_title")}</h2>
          <dl className="kv-list">
            {data && <DiskParts data={data} />}
            {status && <><dt>{t("modes_disk_free")}</dt>
              <dd className="num">{bytes(status.disk_free_bytes)} {status.disk_low && <span className="badge" data-tone="warn">{t("capacity_low")}</span>}</dd></>}
          </dl>
        </div>
      )}
      {status && (
        <div className="card" data-role="visibility">
          <h2>{t("visibility_title")}</h2>
          <ul className="status-list">
            <li>{t("visibility_sees_allowed", { n: String(status.visibility.sees_allowed ?? 0) })}</li>
            {(status.visibility.blocked_only ?? 0) > 0 && (
              <li><span className="badge" data-tone="warn">{t("visibility_blocked_only", { n: String(status.visibility.blocked_only) })}</span></li>
            )}
            {(status.visibility.off ?? 0) > 0 && (
              <li><span className="badge" data-tone="warn">{t("visibility_off", { n: String(status.visibility.off) })}</span></li>
            )}
            {(status.visibility.unknown ?? 0) > 0 && <li>{t("visibility_unknown", { n: String(status.visibility.unknown) })}</li>}
          </ul>
          {(status.visibility.blocked_only ?? 0) + (status.visibility.off ?? 0) > 0 && (
            <p className="hint">{t("visibility_explain")}</p>
          )}
          <h2 className="block">{t("capabilities_title")}</h2>
          <ul className="status-list">
            {Object.keys(CAP_KEYS).map((name) => (
              <li key={name} data-capability={name}>
                {t("capability_line", {
                  name: label(CAP_KEYS, name),
                  state: label(CAP_STATE_KEYS, status.capabilities[name] ?? "unknown"),
                })}
              </li>
            ))}
          </ul>
        </div>
      )}
      <form className="card form-grid" onSubmit={startBackfill} data-role="backfill">
        <h2 className="span-all">{t("backfill_title")}</h2>
        <label>
          {t("backfill_start")}
          <input type="date" name="start" value={range.start} onChange={(e) => setRange({ ...range, start: e.target.value })} />
        </label>
        <label>
          {t("backfill_end")}
          <input type="date" name="end" value={range.end} onChange={(e) => setRange({ ...range, end: e.target.value })} />
        </label>
        <label>
          {t("backfill_sources")}
          <select name="sources" value={range.sources}
                  onChange={(e) => setRange({ ...range, sources: e.target.value as BackfillSources })}>
            <option value="both">{t("backfill_sources_both")}</option>
            <option value="events">{t("backfill_sources_events")}</option>
            <option value="traffic">{t("backfill_sources_traffic")}</option>
          </select>
          <span className="hint">{t("backfill_sources_hint")}</span>
        </label>
        {backfillError && <div className="form-error" role="alert">{t(backfillError.message_key, backfillError.params)}</div>}
        {backfillNote && <p className="form-ok" role="status">{backfillNote}</p>}
        <div className="actions">
          <button type="submit" className="btn-quiet" disabled={backfilling} aria-busy={backfilling || undefined}>{t("btn_backfill")}</button>
        </div>
      </form>
      <div className="card stack" data-role="collection-maintenance">
        <h2>{t("collection_maintenance_title")}</h2>
        <div>
          <p className="muted">{t("retention_run_intro")}</p>
          {retentionError && <div className="form-error" role="alert">{t(retentionError.message_key, retentionError.params)}</div>}
          {retentionNote && <p className="form-ok" role="status">{t("retention_run_queued")}</p>}
          <div className="actions">
            <button type="button" className="btn-quiet" disabled={runningRetention} aria-busy={runningRetention || undefined} onClick={() => void runRetention()}>{t("btn_retention_run")}</button>
          </div>
        </div>
        <form onSubmit={(e) => void clearCollected(e)} data-role="collection-clear">
          <p className="muted">{t("collection_clear_intro")}</p>
          <label className="block">
            {t("collection_clear_type", { word: CLEAR_WORD })}
            <input name="clear_confirm" autoComplete="off" value={clearWord} onChange={(e) => setClearWord(e.target.value)} />
          </label>
          {clearError && <div className="form-error" role="alert">{t(clearError.message_key, clearError.params)}</div>}
          {cleared && (
            <p className="form-ok" role="status">
              {t("collection_cleared")}
              {cleared.moved && <> {t("pce_reset_archive_moved", { folder: cleared.moved })}</>}
            </p>
          )}
          <div className="actions">
            <button type="submit" className="btn-danger" disabled={clearing || clearWord.trim() !== CLEAR_WORD} aria-busy={clearing || undefined}>
              {t("btn_collection_clear")}
            </button>
          </div>
        </form>
      </div>
    </section>
  );
}

registerNav({ section: "system", path: "/system/collection", labelKey: "nav_system_collection", order: 20, component: Collection });
