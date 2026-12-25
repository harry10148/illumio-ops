import { type FormEvent, type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";

import { type ApiError, call } from "../../api/client";
import type { CollectionMode, CollectionSettings, CollectionStatus, CollectionView, SourceStatus } from "../../api/generated";
import { NumberInput } from "../../components/NumberInput";
import { formatTime } from "../../components/ProbeResults";
import { today, zoneName } from "../../time";
import { Purpose } from "../../components/ui";
import { t, useLang } from "../../i18n";
import { announce } from "../../shell/announce";
import { focusSoon } from "../../shell/focus";
import { registerNav } from "../../shell/nav";
import { useAct, useLatest } from "../../shell/requests";
import { ConflictNote, SaveRow, useSavedForm } from "../../shell/savedForm";
import { afterSave } from "./afterSave";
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
  traffic_min: number | null;
  events_min: number | null;
  inventory_min: number | null;
  rate: number | null;
  backfill_days: number | null;
  disk_gb: number | null;
  flow_days: number | null;
  event_days: number | null;
  rollup_days: number | null;
  baseline_days: number | null;
  archive_enabled: boolean;
  archive_days: number | null;
  alert_days: number | null;
  report_days: number | null;
}
type NumberKey = { [K in keyof Form]: Form[K] extends number | null ? K : never }[keyof Form];
const RETENTION_KEYS: NumberKey[] = ["flow_days", "event_days", "rollup_days", "baseline_days", "archive_days", "alert_days", "report_days"];
const LABEL_KEYS: Record<keyof Form, string> = {
  enabled: "collection_enabled", mode: "collection_mode", traffic_min: "collection_traffic_minutes", events_min: "collection_events_minutes",
  inventory_min: "collection_inventory_minutes", rate: "collection_rate_limit", backfill_days: "collection_backfill_days",
  disk_gb: "collection_disk_warn_gb", flow_days: "retention_flow_days", event_days: "retention_event_days",
  rollup_days: "retention_rollup_days", baseline_days: "retention_baseline_days", archive_enabled: "archive_enabled",
  archive_days: "archive_retention_days", alert_days: "rules_retention", report_days: "gui_reports_retention",
};

function toForm(v: CollectionView): Form {
  const c = v.settings;
  return {
    enabled: c.enabled,
    mode: c.mode ?? "full",
    traffic_min: c.traffic_interval_seconds / 60,
    events_min: c.events_interval_seconds / 60,
    inventory_min: c.inventory_interval_seconds / 60,
    rate: c.rate_limit_per_minute,
    backfill_days: c.backfill_days,
    disk_gb: c.disk_free_warn_gb,
    flow_days: c.retention.flow_days,
    event_days: c.retention.event_days,
    rollup_days: c.retention.rollup_days,
    baseline_days: c.retention.baseline_days,
    archive_enabled: c.archive.enabled,
    archive_days: c.archive.retention_days,
    alert_days: v.alert_retention_days,
    report_days: v.report_retention_days,
  };
}

/** Only a form whose every number is there is sent (NumberInput: the browser says which box is empty first). */
function fromForm(f: Form): CollectionSettings {
  const n = (v: number | null) => v ?? NaN;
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
/** The intervals are typed in minutes and kept in seconds (settings/schema.py CollectionSettings): their range is said
 * in minutes, at the box (slip 11: "must not be below 300" read as "type 300"). */
const INTERVALS: Partial<Record<keyof Form, { field: string; min: number; max: number }>> = {
  traffic_min: { field: "traffic_interval_seconds", min: 5, max: 1440 },
  events_min: { field: "events_interval_seconds", min: 1, max: 60 },
  inventory_min: { field: "inventory_interval_seconds", min: 15, max: 1440 },
};
const intervalOf = (e: ApiError | null) =>
  (Object.entries(INTERVALS) as [keyof Form, { field: string; min: number; max: number }][]).find(([, v]) => e?.field?.endsWith(`.${v.field}`));

function settingsError(e: ApiError): string {
  const interval = intervalOf(e);
  if (interval) {
    const [key, r] = interval;
    return t("field_error", { field: t(LABEL_KEYS[key]), text: t("collection_interval_range", { min: String(r.min), max: String(r.max) }) });
  }
  if (e.field === "settings.retention") return t("err_retention_order");
  if (e.field === "settings.archive") return t("err_archive_retention_short");
  return t(e.message_key, e.params);
}

/** What a mode suggests for how long traffic is kept, from the days the person had set themselves (`own`): back on
 * the mode they came from, theirs are back too (review A08: they were replaced by another default). */
function suggested(mode: CollectionMode, own: Pick<Form, "flow_days" | "rollup_days" | "baseline_days">): Pick<Form, "flow_days" | "rollup_days"> {
  if (mode === "alert") return { flow_days: 8, rollup_days: 8 };  // a weekly report reads locally
  if (mode === "full" && (own.flow_days ?? 0) < (own.baseline_days ?? 0)) {
    return { flow_days: 35, rollup_days: Math.max(90, own.rollup_days ?? 0) };
  }
  return { flow_days: own.flow_days, rollup_days: own.rollup_days };
}

export function Collection() {
  const lang = useLang();
  const at = useSavedForm<CollectionView, Form>({
    read: () => call("system.collection.get"),
    write: (revision, f) => call("system.collection.update", { revision, settings: fromForm(f),
      alert_retention_days: f.alert_days ?? NaN, report_retention_days: f.report_days ?? NaN }),
    toForm,
  });
  const { view, form, error } = at;
  const [status, setStatus] = useState<CollectionStatus | null>(null);
  const [statusAt, setStatusAt] = useState<string | null>(null);
  const [statusError, setStatusError] = useState<ApiError | null>(null);
  const [range, setRange] = useState<{ start: string; end: string; sources: BackfillSources }>(
    { start: today(), end: today(), sources: "both" });
  const [retentionNote, setRetentionNote] = useState(false);
  const [retentionError, setRetentionError] = useState<ApiError | null>(null);
  const [clearWord, setClearWord] = useState("");
  const [cleared, setCleared] = useState<{ moved: string | null } | null>(null);
  const [clearError, setClearError] = useState<ApiError | null>(null);
  const [clearing, clear] = useAct();
  const [backfilling, backfillAct] = useAct();
  const [runningRetention, retentionAct] = useAct();
  const [backfillNote, setBackfillNote] = useState<string | null>(null);
  const [backfillError, setBackfillError] = useState<ApiError | null>(null);
  // the days the person set before a mode suggested others, and what the switch changed (said, not done silently)
  const own = useRef<Pick<Form, "flow_days" | "rollup_days" | "baseline_days"> | null>(null);
  const [modeNote, setModeNote] = useState<string | null>(null);
  const latestStatus = useLatest();

  const refresh = useCallback(async () => {
    const mine = latestStatus();
    const env = await call("system.collection.status");
    if (!mine()) return;
    if (env.ok && env.data) {
      setStatus(env.data);
      setStatusAt(new Date().toISOString());
      setStatusError(null);
    } else setStatusError(env.error);  // what was read before stays, said to be of then
  }, [latestStatus]);

  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => void refresh(), 30000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  const set = <K extends keyof Form>(key: K, value: Form[K]) => {
    if (key === "flow_days" || key === "rollup_days" || key === "baseline_days") { own.current = null; setModeNote(null); }
    at.set({ [key]: value } as unknown as Partial<Form>);
  };

  async function save(e: FormEvent) {
    e.preventDefault();
    const kept = await at.submit();
    afterSave(at.ref.current, kept !== null);
    if (kept) { own.current = null; setModeNote(null); }
  }

  function startBackfill(e: FormEvent) {
    e.preventDefault();
    void backfillAct(async () => {
      const asked = range;
      const env = await call("system.collection.backfill", { start: asked.start, end: asked.end, sources: asked.sources });
      if (env.ok && env.data) {
        setBackfillError(null);
        // what the server reads, in the display zone: not the dates as typed
        const said = t("backfill_started", { start: formatTime(env.data.start, lang), end: formatTime(env.data.end, lang) })
          + " " + t("backfill_started_reads", { what: t(BACKFILL_SOURCE_KEYS[asked.sources]) });
        setBackfillNote(said);
        announce(said);
        void refresh();
      } else {
        setBackfillNote(null);
        setBackfillError(env.error);
      }
    });
  }

  const loaded = view ? toForm(view) : null;
  const retentionUnsaved = Boolean(form && loaded && RETENTION_KEYS.some((k) => form[k] !== loaded[k]));

  const runRetention = () => retentionAct(async () => {
    if (!form) return;
    const shown = { flow_days: form.flow_days ?? NaN, event_days: form.event_days ?? NaN, rollup_days: form.rollup_days ?? NaN,
      baseline_days: form.baseline_days ?? NaN, archive_days: form.archive_days ?? NaN, alert_days: form.alert_days ?? NaN,
      report_days: form.report_days ?? NaN };
    const env = await call("system.collection.retention_run", { expect: shown });
    setRetentionNote(Boolean(env.ok && env.data?.queued));
    setRetentionError(env.ok ? null : env.error);
    if (env.ok && env.data?.queued) announce(t("retention_run_queued"));
  });

  function clearCollected(e: FormEvent) {
    e.preventDefault();
    void clear(async () => {
      const env = await call("system.collection.clear", { confirm: clearWord, pce_target: view?.pce_target ?? null });
      setClearWord("");
      if (env.ok && env.data) {
        setCleared({ moved: env.data.archive_moved_to });
        setClearError(null);
        announce(t("collection_cleared"));
        void refresh();
      } else {
        setCleared(null);
        setClearError(env.error);
      }
      focusSoon("input[name=clear_confirm]");
    });
  }

  /** A mode brings its suggested retention with it, from the days set before; what changes is said. */
  const chooseMode = (mode: CollectionMode) => {
    if (!form) return;
    own.current ??= { flow_days: form.flow_days, rollup_days: form.rollup_days, baseline_days: form.baseline_days };
    const next = suggested(mode, own.current);
    at.set({ mode, ...next });
    const parts = (["flow_days", "rollup_days"] as const).filter((k) => next[k] !== form[k])
      .map((k) => t("collection_mode_changed_one", { what: t(LABEL_KEYS[k]), from: String(form[k] ?? "—"), to: String(next[k] ?? "—") }));
    const note = parts.length ? t("collection_mode_changed", { mode: t(MODES.find((m) => m.value === mode)?.labelKey ?? "mode_full"),
      changes: parts.join(t("list_separator")) }) : null;
    setModeNote(note);
    if (note) announce(note);
  };

  const num = (key: NumberKey, text: string, opts: { hint?: ReactNode; min?: number; whole?: boolean } = {}) => {
    const range = INTERVALS[key];
    const refused = range !== undefined && intervalOf(error)?.[0] === key;
    return (
      <label>
        {text}
        <NumberInput name={key} value={form?.[key] ?? null} min={range?.min ?? opts.min ?? 0} max={range?.max} whole={opts.whole ?? true}
                     invalid={refused} describedBy={refused ? "collection-settings-error" : undefined} onChange={(v) => set(key, v)} />
        {range && <span className="hint">{t("collection_interval_range", { min: String(range.min), max: String(range.max) })}</span>}
        {opts.hint && <span className="hint">{opts.hint}</span>}
      </label>
    );
  };
  const { data, error: dataError, reload: reloadData } = useDataStatus(JSON.stringify([status?.open_gaps, status?.mode, status?.binding_host,
    status?.sources.map((s) => s.last_ok_at)]));
  // the alert rules and the reports pages send the reader here for how long they are kept
  const { hash } = useLocation();
  const ready = form !== null && (data !== null || dataError !== null);
  useEffect(() => {
    if (ready && hash === "#retention") document.getElementById("retention")?.scrollIntoView({ block: "start" });
  }, [ready, hash]);
  const [pceUrl, pceOrg] = (view?.pce_target ?? "").split("#");

  return (
    <section className="page stack">
      <div className="page-title"><h1>{t("nav_system_collection")}</h1><Purpose>{t("purpose_system_collection")}</Purpose></div>
      {dataError && (
        <p className="form-error" role="alert" data-role="modes-unread">
          {t(dataError.message_key, dataError.params)}{" "}
          <button type="button" className="btn-quiet inline-action" onClick={reloadData}>{t("btn_try_again")}</button>
        </p>
      )}
      {data && <ModeCards data={data} />}
      {!data && !dataError && <p className="muted" data-role="modes-loading">{t("loading")}</p>}
      {!form && !error && <p className="card muted" data-role="collection-settings-loading">{t("collection_settings_loading")}</p>}
      {!form && error && (
        <div className="form-error" role="alert" data-role="collection-settings-unread">
          {t("collection_settings_unread", { why: t(error.message_key, error.params) })}{" "}
          <button type="button" className="btn-quiet inline-action" onClick={() => void at.reload()}>{t("btn_try_again")}</button>
        </div>
      )}
      {view && form && (
        <form ref={at.ref} className="card stack" onSubmit={save} data-role="collection-settings">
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
            {modeNote && <span className="notice" data-role="mode-changed-retention">{modeNote}</span>}
          </label>
          </div>
          <h3>{t("collection_group_reading")}</h3>
          <div className="form-grid">
          {num("traffic_min", t("collection_traffic_minutes"), { whole: false })}
          {num("events_min", t("collection_events_minutes"), { whole: false })}
          {num("inventory_min", t("collection_inventory_minutes"), { whole: false })}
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
          {num("alert_days", t("rules_retention"), { hint: t(form.alert_days === 0 ? "rules_retention_forever" : "rules_retention_hint") })}
          {num("report_days", t("gui_reports_retention"), { hint: t("gui_reports_retention_hint"), min: 1 })}
          <label className="check">
            <input type="checkbox" name="archive_enabled" checked={form.archive_enabled}
                   onChange={(e) => set("archive_enabled", e.target.checked)} />
            {t("archive_enabled")}
          </label>
          {num("archive_days", t("archive_retention_days"))}
          </div>
          <p className="hint">{t("retention_dlq_elsewhere")} <Link to="/siem">{t("nav_siem")}</Link></p>
          {error && (
            <div className="form-error" role="alert" id="collection-settings-error">
              {settingsError(error)}
            </div>
          )}
          <ConflictNote at={at} labels={Object.fromEntries(Object.entries(LABEL_KEYS).map(([k, v]) => [k, t(v)]))}
                        value={(key, theirs) => key === "mode" ? t(MODES.find((m) => m.value === theirs.mode)?.labelKey ?? "mode_full")
                          : typeof theirs[key] === "boolean" ? t(theirs[key] ? "lateral_switch_on" : "lateral_switch_off") : String(theirs[key] ?? "")} />
          <SaveRow at={at} />
        </form>
      )}
      <div className="card stack" data-role="data-status">
        <h2>{t("collection_state_title")}</h2>
        {statusError && (
          <p className="form-error" role="alert" data-role="collection-status-unread">
            {t(statusAt ? "collection_status_unread_since" : "collection_status_unread",
               { why: t(statusError.message_key, statusError.params), at: statusAt ? formatTime(statusAt, lang) : "" })}{" "}
            <button type="button" className="btn-quiet inline-action" onClick={() => void refresh()}>{t("btn_try_again")}</button>
          </p>
        )}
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
          {t("backfill_start")} <span className="hint">{zoneName()}</span>
          <input type="date" name="start" value={range.start} onChange={(e) => setRange({ ...range, start: e.target.value })} />
        </label>
        <label>
          {t("backfill_end")} <span className="hint">{zoneName()}</span>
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
            <button type="button" className="btn-quiet" disabled={runningRetention || retentionUnsaved || !form} aria-busy={runningRetention || undefined}
                    aria-describedby={retentionUnsaved ? "retention-unsaved" : undefined} onClick={() => void runRetention()}>{t("btn_retention_run")}</button>
            {retentionUnsaved && <span className="hint" id="retention-unsaved" data-role="retention-unsaved">{t("retention_run_unsaved")}</span>}
          </div>
        </div>
        <form onSubmit={(e) => void clearCollected(e)} data-role="collection-clear">
          <p className="muted">{t("collection_clear_intro")}</p>
          {pceUrl && <p data-role="collection-clear-pce">{t("collection_clear_for", { pce: pceUrl, org: pceOrg ?? "" })}</p>}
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
            <button type="submit" className="btn-danger" disabled={clearing || !view || clearWord.trim() !== CLEAR_WORD} aria-busy={clearing || undefined}>
              {t("btn_collection_clear")}
            </button>
          </div>
        </form>
      </div>
    </section>
  );
}

registerNav({ section: "system", path: "/system/collection", labelKey: "nav_system_collection", order: 20, component: Collection });
