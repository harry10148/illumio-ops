// SIEM forwarding (spec §6.5 SIEM 轉送, P7): where each destination stands, then the destinations themselves. Three
// sources — PCE audit events, this product's detections and alerts, and (optional) new connections; never traffic
// records. In lightweight mode the traffic-made sources say they need alert mode instead of showing 0.
import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { type ApiError, call } from "../../api/client";
import type {
  SiemDestinationInput, SiemSettingsInput, SiemSettingsView, SiemSourceStatus, SiemStatusView, SiemTestView,
} from "../../api/generated";
import { Confirm } from "../../components/Confirm";
import { NumberInput } from "../../components/NumberInput";
import { formatTime } from "../../components/ProbeResults";
import { Disclosure, Purpose, type Tone } from "../../components/ui";
import { t, useLang } from "../../i18n";
import { announce } from "../../shell/announce";
import { focusSoon } from "../../shell/focus";
import { registerNav } from "../../shell/nav";
import { useAct, useLatest } from "../../shell/requests";
import { ConflictNote, useSavedForm } from "../../shell/savedForm";
import { afterSave } from "../system/afterSave";
import { decisionWord } from "../../terms";

type Source = SiemDestinationInput["sources"][number];
type Decision = SiemDestinationInput["new_connection_decisions"][number];
const SOURCES: Source[] = ["audit", "findings", "new_connections", "operations"];
const SOURCE_KEYS: Record<Source, string> = {
  audit: "siem_src_audit", findings: "siem_src_findings", new_connections: "siem_src_new_connections",
  operations: "siem_source_operations",
};
const SOURCE_HINT_KEYS: Record<Source, string> = {
  audit: "siem_src_audit_hint", findings: "siem_src_findings_hint", new_connections: "siem_src_new_connections_hint",
  operations: "siem_source_operations_hint",
};
const CURSOR_KEYS: Record<string, string> = {
  audit: "siem_cursor_audit", alerts: "siem_cursor_alerts", detections: "siem_cursor_detections", detection_updates: "siem_cursor_detection_updates",
  new_connections: "siem_cursor_new_connections", operations: "siem_cursor_operations",
};
/** What is wrong with a refused value, with the field it is in and, of several, the destination. */
const FIELD_KEYS: Record<string, string> = {
  name: "siem_name", host: "siem_host", port: "siem_port", verify_tls: "siem_ca_bundle", hec_token: "siem_hec_token",
  sources: "siem_sources", tick_seconds: "siem_tick_seconds", dlq_max_per_dest: "siem_dlq_max",
  dlq_retention_days: "siem_dlq_retention_days", backlog_warn_rows: "siem_backlog_warn",
};
function errorText(e: ApiError, destinations: { name: string }[] = []): string {
  const parts = e.field?.split(".") ?? [];
  const key = parts.map((p) => FIELD_KEYS[p]).find(Boolean);
  const at = parts.indexOf("destinations");
  const name = at >= 0 ? destinations[Number(parts[at + 1])]?.name : undefined;
  const where = [name, key && t(key)].filter(Boolean).join(" › ");
  const missing = e.params.missing?.split(", ").map((f) => (FIELD_KEYS[f] ? t(FIELD_KEYS[f]) : f)).join(t("list_separator"));
  const text = t(e.message_key, missing ? { ...e.params, missing } : e.params);
  return where && e.code === "invalid_input" ? t("field_error", { field: where, text }) : text;
}

const STATE_KEYS: Record<SiemSourceStatus["state"], string> = {
  ok: "siem_state_ok", sending: "siem_state_sending", behind: "siem_state_behind", failing: "siem_state_failing", dlq_full: "siem_state_dlq_full",
  waiting: "siem_state_waiting", needs_alert_mode: "siem_state_needs_alert_mode",
  baseline_building: "siem_state_baseline_building", off: "siem_state_off",
};
const STATE_TONES: Record<SiemSourceStatus["state"], Tone> = {
  ok: "ok", sending: "info", behind: "warn", failing: "crit", dlq_full: "crit", waiting: "info", needs_alert_mode: "warn",
  baseline_building: "info", off: "info",
};
const TRANSPORTS: SiemDestinationInput["transport"][] = ["udp", "tcp", "tls", "hec"];

/** What is sent for a destination: host and CA path without surrounding spaces (kept while typing). */
function trimmed(d: SiemDestinationInput): SiemDestinationInput {
  return { ...d, host: d.host.trim(), verify_tls: typeof d.verify_tls === "string" ? d.verify_tls.trim() || true : d.verify_tls };
}
const TRANSPORT_KEYS: Record<SiemDestinationInput["transport"], string> = {
  udp: "siem_transport_udp", tcp: "siem_transport_tcp", tls: "siem_transport_tls", hec: "siem_transport_hec",
};
const FORMATS: SiemDestinationInput["format"][] = ["cef_pce", "syslog_cef_pce", "cef", "syslog_cef", "json", "syslog_json"];
const FORMAT_KEYS: Record<SiemDestinationInput["format"], string> = {
  cef_pce: "siem_format_cef_pce", syslog_cef_pce: "siem_format_syslog_cef_pce", cef: "siem_format_cef",
  syslog_cef: "siem_format_syslog_cef", json: "siem_format_json", syslog_json: "siem_format_syslog_json",
};
const DECISIONS: Decision[] = ["allowed", "potentially_blocked", "blocked", "unknown"];
const DEFAULT_PORTS: Record<string, number> = { udp: 514, tcp: 514, tls: 6514, hec: 8088 };

function newId(): string {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

function blank(): SiemDestinationInput {
  return {
    id: newId(), name: "", enabled: true, transport: "tcp", format: "cef_pce", host: "", port: 514, framing: "lf",
    verify_tls: true, hec_token: "", batch_size: 100, max_retries: 10, sources: ["audit", "operations"], new_connection_decisions: [],
    new_connection_internal_only: true, mask_pii: false,
  };
}

function StatusTable({ status }: { status: SiemStatusView }) {
  const lang = useLang();
  if (status.destinations.length === 0) return <p className="muted">{t("siem_no_destinations")}</p>;
  return (
    <div className="table-wrap">
      <table className="table" data-role="siem-status">
        <thead><tr><th>{t("siem_col_destination")}</th><th>{t("siem_col_source")}</th><th>{t("siem_col_state")}</th>
          <th>{t("siem_col_pending")}</th><th>{t("siem_col_sent")}</th><th>{t("siem_col_last_sent")}</th>
          <th>{t("siem_col_dropped")}</th><th>{t("siem_col_error")}</th></tr></thead>
        <tbody>
          {status.destinations.flatMap((d) => d.sources.map((s, i) => (
            <tr key={`${d.id}-${s.source}`} data-dest={d.name} data-source={s.source} data-state={s.state}>
              {i === 0 && (
                <td rowSpan={d.sources.length}>
                  <strong>{d.name}</strong>
                  <div className="hint">{t(TRANSPORT_KEYS[d.transport])} · {d.host}:{d.port}</div>
                  {d.tls_unverified && <div><span className="badge" data-tone="warn" data-role="siem-tls-unverified">{t("siem_tls_unverified_badge")}</span></div>}
                  <div className="hint" data-role="siem-rate-1h">
                    {d.success_rate_1h === null ? t("siem_rate_1h_none")
                      : t("siem_rate_1h", { rate: String(d.success_rate_1h), sent: d.last_hour.sent.toLocaleString(),
                                            tried: (d.last_hour.sent + d.last_hour.failed).toLocaleString() })}
                  </div>
                  <div className="hint" data-role="siem-sends-24h">
                    {t("siem_sends_24h", { sent: d.last_24h.sent.toLocaleString(), failed: d.last_24h.failed.toLocaleString() })}
                  </div>
                  <div className="hint" data-role="siem-sends-7d">
                    {t("siem_sends_7d", { sent: d.last_7d.sent.toLocaleString(), failed: d.last_7d.failed.toLocaleString() })}
                  </div>
                  <div className="hint">
                    <Link to={`/siem/dlq?destination=${d.id}`} data-role="siem-dlq-link">
                      {t("siem_dlq_count", { n: String(d.dlq), max: String(d.dlq_max) })}
                    </Link>
                  </div>
                </td>
              )}
              <td className="nowrap">{t(CURSOR_KEYS[s.source] ?? s.source)}</td>
              <td><span className="badge" data-tone={STATE_TONES[s.state]}>{t(STATE_KEYS[s.state])}</span>
                {s.state === "needs_alert_mode" && <div className="hint"><Link to="/system/collection">{t("siem_go_collection")}</Link></div>}
                {s.state === "baseline_building" && <div className="hint">{t("siem_baseline_hint", { days: String(status.baseline_days) })}</div>}
                {s.state === "dlq_full" && (
                  <div className="hint" data-role="siem-dlq-held">
                    {t("siem_dlq_full_hint")} <Link to={`/siem/dlq?destination=${d.id}`}>{t("siem_dlq_title")}</Link>
                  </div>
                )}
                {s.source === "alerts" && status.lightweight && <div className="hint">{t("siem_alerts_lightweight")}</div>}
              </td>
              <td className="num">{s.pending === null ? "—" : s.pending.toLocaleString()}</td>
              <td className="num">{s.sent.toLocaleString()}</td>
              <td className="nowrap">{s.last_sent_at ? formatTime(s.last_sent_at, lang) : "—"}</td>
              <td className="num">{s.dropped ? <span className="badge" data-tone="warn">{s.dropped.toLocaleString()}</span> : "0"}</td>
              <td>{s.state === "failing" && s.failing_since && <div data-role="siem-failing-since">{t("siem_failing_since", { time: formatTime(s.failing_since, lang) })}</div>}
                {s.head_attempts > 0 && <div className="hint" data-role="siem-stuck">{t("siem_stuck", { n: String(s.head_attempts) })}</div>}
                {s.last_error ? <span className="hint" data-role="siem-error">{s.last_error === "dlq_full" ? t("siem_state_dlq_full") : s.last_error}{s.last_error_at ? ` · ${formatTime(s.last_error_at, lang)}` : ""}</span> : "—"}</td>
            </tr>
          )))}
        </tbody>
      </table>
      <p className="hint">{t("siem_sends_hint")}</p>
    </div>
  );
}

function DestinationCard({ d, lightweight, held, saving, onChange, onRemove, onTest }: {
  d: SiemDestinationInput; lightweight: boolean; /** its DLQ lines, as the status read them; null: not read */ held: number | null;
  /** counts the saves begun: a save's outcome replaces a test's (slip 19) */ saving: number;
  onChange: (d: SiemDestinationInput) => void; onRemove: () => void; onTest: () => void;
}) {
  // a test's answer, and the values it was for: shown only while the destination still has them (review C14)
  const [tested, setTested] = useState<{ result: SiemTestView | ApiError; values: string } | null>(null);
  const [busy, act] = useAct();
  const [removing, setRemoving] = useState(false);
  const set = <K extends keyof SiemDestinationInput>(k: K, v: SiemDestinationInput[K]) => onChange({ ...d, [k]: v });
  const toggle = <T,>(list: T[], v: T, on: boolean): T[] => (on ? [...list.filter((x) => x !== v), v] : list.filter((x) => x !== v));
  const stream = d.transport === "tcp" || d.transport === "tls";
  const tls = d.transport === "tls" || d.transport === "hec";
  const caPath = typeof d.verify_tls === "string" ? d.verify_tls : "";
  const name = d.name || t("siem_unnamed");
  const result = tested && tested.values === JSON.stringify(d) ? tested.result : null;
  useEffect(() => { setTested(null); }, [saving]);

  const test = () => act(async () => {
    const sent = d;
    setTested(null);
    onTest();
    const env = await call("siem.destination.test", { destination: trimmed(sent) });
    const got = env.ok && env.data ? env.data : (env.error as ApiError);
    setTested({ result: got, values: JSON.stringify(sent) });
    announce(`${name}: ${"message_key" in got ? errorText(got) : got.ok ? t("siem_test_ok") : t("siem_test_failed", { error: got.error ?? "" })}`);
  });

  return (
    <div className="card stack" data-role="siem-destination" data-name={d.name}>
      <div className="row card-head">
        <label className="check">
          <input type="checkbox" name="siem_dest_enabled" checked={d.enabled} onChange={(e) => set("enabled", e.target.checked)}
                 aria-label={t("named_action", { action: t("siem_dest_enabled"), name })} />
          {t("siem_dest_enabled")}
        </label>
        {removing ? (
          <Confirm role="siem-remove-confirm" action={t("siem_remove")} onCancel={() => setRemoving(false)} onConfirm={() => { setRemoving(false); onRemove(); }}
                   text={held === null ? t("siem_remove_confirm_unread", { name }) : held > 0 ? t("siem_remove_confirm_held", { name, n: String(held) })
                     : t("siem_remove_confirm", { name })} />
        ) : (
          <button type="button" className="btn-danger" onClick={() => setRemoving(true)} data-role="siem-remove"
                  aria-label={t("named_action", { action: t("siem_remove"), name })}>{t("siem_remove")}</button>
        )}
      </div>
      <div className="form-grid">
        <label>{t("siem_name")}
          <input name="siem_name" value={d.name} maxLength={64} required onChange={(e) => set("name", e.target.value)} />
        </label>
        <label>{t("siem_transport")}
          <select name="siem_transport" value={d.transport}
                  onChange={(e) => onChange({ ...d, transport: e.target.value as SiemDestinationInput["transport"],
                                              port: DEFAULT_PORTS[e.target.value] ?? d.port })}>
            {TRANSPORTS.map((x) => <option key={x} value={x}>{t(TRANSPORT_KEYS[x])}</option>)}
          </select>
        </label>
        <label>{t("siem_host")}
          <input name="siem_host" value={d.host} onChange={(e) => set("host", e.target.value)} />
        </label>
        <label>{t("siem_port")}
          <NumberInput name="siem_port" min={1} max={65535} value={Number.isFinite(d.port) ? d.port : null} onChange={(v) => set("port", v ?? NaN)} />
        </label>
        <label>{t("siem_format")}
          <select name="siem_format" value={d.format} onChange={(e) => set("format", e.target.value as SiemDestinationInput["format"])}>
            {FORMATS.map((x) => <option key={x} value={x}>{t(FORMAT_KEYS[x])}</option>)}
          </select>
          <span className="hint">{t("siem_format_hint")}</span>
        </label>
        {stream && (
          <label>{t("siem_framing")}
            <select name="siem_framing" value={d.framing} onChange={(e) => set("framing", e.target.value as SiemDestinationInput["framing"])}>
              <option value="lf">{t("siem_framing_lf")}</option>
              <option value="octet_counting">{t("siem_framing_octet")}</option>
            </select>
          </label>
        )}
        {tls && (
          <>
            <label className="check">
              <input type="checkbox" name="siem_verify_tls" checked={d.verify_tls !== false}
                     onChange={(e) => set("verify_tls", e.target.checked ? (caPath || true) : false)} />
              {t("siem_verify_tls")}
            </label>
            <label>{t("siem_ca_bundle")}
              <input name="siem_ca_bundle" value={caPath} placeholder="/etc/ssl/certs/siem-ca.pem" disabled={d.verify_tls === false}
                     onChange={(e) => set("verify_tls", e.target.value || true)} />
            </label>
            {d.verify_tls === false && <p className="notice" data-role="siem-tls-warning">{t("siem_tls_unverified_warning")}</p>}
          </>
        )}
        {d.transport === "hec" && (
          <label>{t("siem_hec_token")}
            <input name="siem_hec_token" type="password" autoComplete="off" value={d.hec_token}
                   onChange={(e) => set("hec_token", e.target.value)} />
            {d.hec_token && <span className="hint">{t("channel_secret_hint")}</span>}
          </label>
        )}
      </div>
      <fieldset className="stack">
        <legend>{t("siem_sources")}</legend>
        {SOURCES.map((x) => (
          <label key={x} className="check">
            <input type="checkbox" name={`siem_source_${x}`} checked={d.sources.includes(x)}
                   onChange={(e) => set("sources", toggle(d.sources, x, e.target.checked))} />
            <span>{t(SOURCE_KEYS[x])} <span className="hint">{t(SOURCE_HINT_KEYS[x])}</span></span>
          </label>
        ))}
        {lightweight && (d.sources.includes("findings") || d.sources.includes("new_connections")) && (
          <p className="notice" data-role="siem-needs-alert-mode">
            {t("siem_needs_alert_mode")} <Link to="/system/collection">{t("siem_go_collection")}</Link>
          </p>
        )}
        {d.sources.includes("new_connections") && (
          <label className="check" data-role="siem-internal-only">
            <input type="checkbox" name="siem_internal_only" checked={d.new_connection_internal_only}
                   onChange={(e) => set("new_connection_internal_only", e.target.checked)} />
            <span>{t("siem_internal_only")} <span className="hint">{t("siem_internal_only_hint")}</span></span>
          </label>
        )}
        {d.sources.includes("new_connections") && (
          <div className="row" data-role="siem-decisions">
            <span className="hint">{t("siem_decisions")}</span>
            {DECISIONS.map((x) => (
              <label key={x} className="check">
                <input type="checkbox" name={`siem_decision_${x}`} checked={d.new_connection_decisions.includes(x)}
                       onChange={(e) => set("new_connection_decisions", toggle(d.new_connection_decisions, x, e.target.checked))} />
                {decisionWord(x)}
              </label>
            ))}
          </div>
        )}
      </fieldset>
      <label className="check">
        <input type="checkbox" name="siem_mask_pii" checked={d.mask_pii} onChange={(e) => set("mask_pii", e.target.checked)} />
        <span>{t("siem_mask_pii")} <span className="hint">{t("siem_mask_pii_hint")}</span></span>
      </label>
      <div className="row">
        <button type="button" className="btn-quiet" disabled={busy} aria-busy={busy || undefined} onClick={() => void test()} data-role="siem-test"
                aria-label={t("named_action", { action: t("siem_test"), name })}>{t("siem_test")}</button>
        {result && ("message_key" in result
          ? <span className="form-error" data-role="siem-test-result" role="status">{errorText(result)}</span>
          : <span className={result.ok ? "form-ok" : "form-error"} data-role="siem-test-result" role="status">
              {result.ok ? t("siem_test_ok") : t("siem_test_failed", { error: result.error ?? "" })}
            </span>)}
      </div>
    </div>
  );
}

/** The page's copy: every destination its own part (`dest:<id>`), so that two people editing two destinations do not
 * conflict; their order apart. The numbers as typed (none while a box is empty). */
type DestKey = `dest:${string}`;
type Form = {
  enabled: boolean; order: string[]; tick_seconds: number | null; dlq_max_per_dest: number | null;
  dlq_retention_days: number | null; backlog_warn_rows: number | null;
} & { [k: DestKey]: SiemDestinationInput };
const dk = (id: string): DestKey => `dest:${id}`;

function toForm(v: SiemSettingsView): Form {
  const f = { enabled: v.siem.enabled, order: v.siem.destinations.map((d) => d.id), tick_seconds: v.siem.tick_seconds,
    dlq_max_per_dest: v.siem.dlq_max_per_dest, dlq_retention_days: v.siem.dlq_retention_days, backlog_warn_rows: v.siem.backlog_warn_rows } as Form;
  for (const d of v.siem.destinations) f[dk(d.id)] = d;
  return f;
}

/** In their order, and after them one that is in no order: removed by somebody else and kept here, or the reverse. */
function destinations(f: Form): SiemDestinationInput[] {
  const others = Object.keys(f).filter((k): k is DestKey => k.startsWith("dest:")).map((k) => k.slice("dest:".length)).filter((id) => !f.order.includes(id));
  return [...f.order, ...others].map((id) => f[dk(id)]).filter((d): d is SiemDestinationInput => Boolean(d));
}

function toInput(f: Form): SiemSettingsInput {
  return { enabled: f.enabled, destinations: destinations(f).map(trimmed), tick_seconds: f.tick_seconds ?? NaN,
    dlq_max_per_dest: f.dlq_max_per_dest ?? NaN, dlq_retention_days: f.dlq_retention_days ?? NaN, backlog_warn_rows: f.backlog_warn_rows ?? NaN };
}

/** Answers to the server's questions: which unverified destinations "save anyway" was for, which removals were. */
interface Answers { unverified?: string[]; removed?: string[] }

export function Siem() {
  const at = useSavedForm<SiemSettingsView, Form>({
    read: () => call("siem.settings.get"),
    write: (revision, f, extra) => {
      const a = (extra ?? {}) as Answers;
      return call("siem.settings.update", { revision, siem: toInput(f), confirm_tls_unverified: false,
        confirmed_unverified: a.unverified ?? null, confirmed_removed: a.removed ?? [] });
    },
    toForm,
    lists: ["order"],
  });
  const { view, form, error } = at;
  const [status, setStatus] = useState<SiemStatusView | null>(null);
  const [statusError, setStatusError] = useState<ApiError | null>(null);
  const [answers, setAnswers] = useState<Answers>({});
  const [saving, setSaving] = useState(0);
  const [tested, setTestedHere] = useState(false);  // a test came after the last save: its "Saved." is not the latest
  const latestStatus = useLatest();

  const loadStatus = useCallback(() => {
    const mine = latestStatus();
    void call("siem.status").then((env) => {
      if (!mine()) return;
      if (env.ok && env.data) { setStatus(env.data); setStatusError(null); }
      else setStatusError(env.error);
    });
  }, [latestStatus]);
  useEffect(() => { loadStatus(); }, [loadStatus]);

  if (!view || !form) {
    return (
      <section className="page">
        <div className="page-title"><h1>{t("nav_siem")}</h1><Purpose>{t("purpose_siem")}</Purpose></div>
        {error ? (
          <p className="form-error" role="alert">
            {t(error.message_key, error.params)}{" "}
            <button type="button" className="btn-quiet inline-action" onClick={() => void at.reload()}>{t("btn_try_again")}</button>
          </p>
        ) : <p className="muted">{t("loading")}</p>}
      </section>
    );
  }
  const asked = error?.code === "tls_unverified" || error?.code === "dlq_left" ? error : null;
  // a question answered for what the page held then is not an answer for what was changed since (review A20)
  const change = (c: Partial<Form> | ((f: Form) => Form)) => {
    at.set(c);
    if (asked) at.setError(null);
    setAnswers({});
  };
  const list = destinations(form);
  const held = (id: string) => (status ? status.destinations.find((d) => d.id === id)?.dlq ?? 0 : null);

  async function save(next: Answers) {
    setAnswers(next);
    setSaving((n) => n + 1);
    setTestedHere(false);
    const kept = await at.submit(next);
    afterSave(at.ref.current, kept !== null);
    if (kept) { setAnswers({}); loadStatus(); }
  }

  const answer = (more: Answers) => {
    const ids = (asked?.params.ids ?? "").split(",").filter(Boolean);
    void save({ ...answers, ...(asked?.code === "tls_unverified" ? { unverified: ids } : { removed: ids }), ...more });
  };

  return (
    <section className="page stack">
      <div className="page-title"><h1>{t("nav_siem")}</h1><Purpose>{t("purpose_siem")}</Purpose></div>
      <Disclosure><p className="hint">{t("siem_intro")}</p></Disclosure>
      <div className="card stack">
        <div className="row card-head">
          <h2>{t("siem_status_title")}</h2>
          <span className="row">
            <Link to="/siem/dlq">{t("siem_dlq_title")}</Link>
            <button type="button" className="btn-quiet" onClick={loadStatus}>{t("siem_refresh")}</button>
          </span>
        </div>
        {statusError && (
          <p className="form-error" role="alert" data-role="siem-status-unread">
            {t("siem_status_unread", { why: t(statusError.message_key, statusError.params) })}{" "}
            <button type="button" className="btn-quiet inline-action" onClick={loadStatus}>{t("btn_try_again")}</button>
          </p>
        )}
        {status && !status.enabled && <p className="notice" data-role="siem-off">{t("siem_off")}</p>}
        {status && <StatusTable status={status} />}
      </div>
      <form ref={at.ref} className="stack" onSubmit={(e) => { e.preventDefault(); void save({}); }} data-role="siem-settings">
        <label className="check">
          <input type="checkbox" name="siem_enabled" checked={form.enabled} onChange={(e) => change({ enabled: e.target.checked })} />
          {t("siem_enabled")}
        </label>
        {list.map((d) => (
          <DestinationCard key={d.id} d={d} lightweight={status?.lightweight ?? false} held={held(d.id)} saving={saving}
                           onTest={() => setTestedHere(true)}
                           onChange={(x) => change({ [dk(d.id)]: x } as Partial<Form>)}
                           onRemove={() => {
                             change((f) => {
                               const next: Form = { ...f, order: f.order.filter((id) => id !== d.id) };
                               delete next[dk(d.id)];
                               return next;
                             });
                             announce(t("siem_removed_said", { name: d.name || t("siem_unnamed") }));
                             focusSoon("[data-role=siem-add]");
                           }} />
        ))}
        <div className="row">
          <button type="button" className="btn-quiet" disabled={list.length >= 20} data-role="siem-add"
                  onClick={() => { const b = blank(); change((f) => ({ ...f, order: [...f.order, b.id], [dk(b.id)]: b })); }}>{t("siem_add")}</button>
        </div>
        <details className="card">
          <summary>{t("siem_advanced")}</summary>
          <div className="form-grid">
            <label>{t("siem_tick_seconds")}
              <NumberInput name="siem_tick_seconds" min={10} max={600} value={form.tick_seconds} onChange={(v) => change({ tick_seconds: v })} />
            </label>
            <label>{t("siem_dlq_max")}
              <NumberInput name="siem_dlq_max" min={100} max={1000000} value={form.dlq_max_per_dest} onChange={(v) => change({ dlq_max_per_dest: v })} />
            </label>
            <label>{t("siem_dlq_retention_days")}
              <NumberInput name="siem_dlq_retention_days" min={0} max={3650} value={form.dlq_retention_days} onChange={(v) => change({ dlq_retention_days: v })} />
              <span className="hint">{t("siem_dlq_retention_hint")}</span>
            </label>
            <label>{t("siem_backlog_warn")}
              <NumberInput name="siem_backlog_warn" min={1000} max={10000000} value={form.backlog_warn_rows} onChange={(v) => change({ backlog_warn_rows: v })} />
            </label>
          </div>
        </details>
        {error && (
          <p className="form-error" data-field={error.field ?? ""} role="alert">
            {errorText(error, list)}
            {asked && (
              <button type="button" className="btn-quiet inline-action" disabled={at.busy} aria-busy={at.busy || undefined}
                      data-role={asked.code === "tls_unverified" ? "siem-save-anyway" : "siem-remove-anyway"}
                      onClick={() => answer({})}>{t(asked.code === "tls_unverified" ? "siem_save_anyway" : "siem_remove_anyway")}</button>
            )}
          </p>
        )}
        <ConflictNote at={at} labels={Object.fromEntries([
          ["enabled", t("siem_enabled")], ["tick_seconds", t("siem_tick_seconds")],
          ["dlq_max_per_dest", t("siem_dlq_max")], ["dlq_retention_days", t("siem_dlq_retention_days")], ["backlog_warn_rows", t("siem_backlog_warn")],
          // named as they are here, or as somebody else has them (one removed here and changed there)
          ...[...Object.entries(at.conflict?.theirs ?? {}), ...Object.entries(form)].filter(([k]) => k.startsWith("dest:"))
            .map(([k, d]) => [k, (d as SiemDestinationInput).name || t("siem_unnamed")]),
        ])} />
        {at.saved && !tested && <p className="form-ok" role="status">{t("saved_ok")}</p>}
        <div className="actions">
          <button type="submit" className="btn-primary" disabled={at.busy} aria-busy={at.busy || undefined}>{t("btn_save")}</button>
        </div>
      </form>
    </section>
  );
}

registerNav({ section: "settings", path: "/siem", labelKey: "nav_siem", order: 10, component: Siem });
