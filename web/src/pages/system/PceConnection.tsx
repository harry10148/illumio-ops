import { type FormEvent, useCallback, useEffect, useState } from "react";

import { type ApiError, call } from "../../api/client";
import type { PceConnection as Conn, PceConnectionSaved, ProbeRun } from "../../api/generated";
import { FieldError, fieldError } from "../../components/FieldError";
import { NumberInput } from "../../components/NumberInput";
import { ProbeResults } from "../../components/ProbeResults";
import { Disclosure, Purpose } from "../../components/ui";
import { t } from "../../i18n";
import { registerNav } from "../../shell/nav";
import { useAct, useLatest } from "../../shell/requests";
import { ConflictNote, useSavedForm } from "../../shell/savedForm";
import { notifyShellStatus } from "../../shell/status";
import { afterSave } from "./afterSave";

type TlsMode = "system" | "bundle" | "off";

const SAAS_CONSOLE = "https://console.illum.io";

interface Form {
  url: string;
  org_id: string;
  api_key: string;
  api_secret: string;
  deployment_type: Conn["deployment_type"];
  console_url: string;
  tls: TlsMode;
  ca_path: string;
  write_api_key: string;
  write_api_secret: string;
  clear_write_key: boolean;
  events_timeout: number | null;  // none: the default for the deployment type
}

const SECRETS = new Set<string>(["api_key", "api_secret", "write_api_key", "write_api_secret", "clear_write_key"]);
const LABELS: Record<keyof Form, string> = {
  url: "pce_url", org_id: "pce_org_id", api_key: "pce_api_key", api_secret: "pce_api_secret", deployment_type: "pce_deployment",
  console_url: "pce_console_url", tls: "pce_verify_tls", ca_path: "pce_ca_path", write_api_key: "pce_write_api_key",
  write_api_secret: "pce_write_api_secret", clear_write_key: "pce_write_key_clear", events_timeout: "pce_events_timeout",
};
const TLS_KEYS: Record<TlsMode, string> = { system: "verify_system", bundle: "verify_bundle", off: "verify_off" };

function toForm(c: Conn): Form {
  const tls: TlsMode = typeof c.verify_tls === "string" ? "bundle" : c.verify_tls ? "system" : "off";
  return {
    url: c.url,
    org_id: c.org_id,
    api_key: c.api_key,
    api_secret: c.api_secret,
    deployment_type: c.deployment_type,
    console_url: c.console_url ?? "",
    tls,
    ca_path: typeof c.verify_tls === "string" ? c.verify_tls : "",
    write_api_key: c.write_api_key,
    write_api_secret: c.write_api_secret,
    clear_write_key: false,
    events_timeout: c.events_timeout_seconds,
  };
}

/** The answer to the question the server asked about the collected data, for the PCE it asked about. */
interface Choice { data_choice: "keep" | "clear"; data_choice_target: string }

const CA = "verify_tls";  // the server names the CA path by the setting it is ("pce.verify_tls")
const NAMED = ["url", "org_id", "api_key", "api_secret", CA, "console_url", "events_timeout_seconds", "write_api_key", "write_api_secret"];

export function PceConnection() {
  const at = useSavedForm<Conn, Form>({
    read: () => call("system.pce.get"),
    write: (revision, form, extra) => {
      const choice = extra as Choice | undefined;
      return call("system.pce.update", {
        revision,
        url: form.url.trim(),
        org_id: form.org_id.trim(),
        api_key: form.api_key,
        api_secret: form.api_secret,
        deployment_type: form.deployment_type,
        console_url: form.console_url.trim() || null,
        verify_tls: form.tls === "bundle" ? form.ca_path : form.tls === "system",
        write_api_key: form.clear_write_key ? "" : form.write_api_key,
        write_api_secret: form.clear_write_key ? "" : form.write_api_secret,
        clear_write_key: form.clear_write_key,
        events_timeout_seconds: form.events_timeout,
        data_choice: choice?.data_choice ?? null,
        data_choice_target: choice?.data_choice_target ?? null,
      });
    },
    toForm,
  });
  const { view, form, error } = at;
  const [resetNote, setResetNote] = useState<{ moved: string | null } | null>(null);
  const [keptNote, setKeptNote] = useState(false);
  const [run, setRun] = useState<ProbeRun | null>(null);
  const [runError, setRunError] = useState<ApiError | null>(null);  // the last check could not be read: not "not checked yet"
  const [testing, act] = useAct();
  const latest = useLatest();

  const readRun = useCallback(async () => {
    const mine = latest();
    const env = await call("system.pce.latest");
    if (!mine()) return;
    if (env.ok && env.data) { setRun(env.data.run); setRunError(null); } else { setRun(null); setRunError(env.error); }
  }, [latest]);
  useEffect(() => { void readRun(); }, [readRun]);

  if (!view || !form) {
    return error ? <p className="form-error" role="alert">{t(error.message_key, error.params)}</p> : <p className="muted">{t("loading")}</p>;
  }

  const asked = error?.code === "pce_target_needs_choice" || error?.code === "pce_other_org_needs_clear" ? error : null;
  const set = <K extends keyof Form>(key: K, value: Form[K]) => {
    at.set({ [key]: value } as unknown as Partial<Form>);
    // the question was about the PCE typed then: another one typed since is asked about again when it is saved
    if (asked && (key === "url" || key === "org_id")) at.setError(null);
    setResetNote(null);
    setKeptNote(false);
  };

  async function send(choice: Choice | undefined) {
    const before = view;
    const kept = await at.submit(choice) as PceConnectionSaved | null;
    afterSave(at.ref.current, kept !== null);
    if (!kept) return;
    notifyShellStatus();
    setResetNote(kept.reset ? { moved: kept.reset.archive_moved_to } : null);
    setKeptNote(Boolean(kept.kept_data));
    // a check of the PCE before is no word about this one (the server forgot it too)
    if (before && (kept.reset || kept.kept_data || kept.url !== before.url || kept.org_id !== before.org_id)) {
      setRun(null);
      setRunError(null);
      void readRun();
    }
  }

  function save(e: FormEvent) {
    e.preventDefault();
    void send(undefined);
  }

  const test = () => act(async () => {
    const mine = latest();
    const env = await call("system.pce.probe");
    if (!mine()) return;
    if (env.ok && env.data) { setRun(env.data); setRunError(null); } else setRunError(env.error);
  });

  const fieldErr = asked ? null : error;
  const generalError = fieldErr && !NAMED.some((n) => fieldError(n, fieldErr)["aria-invalid"]) ? fieldErr : null;
  // SaaS: the API lives on a regional host and people sign in through Illumio Console;
  // on-prem: one PCE address for both (spec §6.5, health check and URLs).
  const saas = form.deployment_type === "saas";
  const loaded = toForm(view);
  const writeSaved = Boolean(view.write_api_key || view.write_api_secret);
  const target = asked?.params.target ?? "";
  const labels = Object.fromEntries(Object.entries(LABELS).map(([k, v]) => [k, t(v)])) as Record<keyof Form, string>;

  return (
    <section className="page">
      <div className="page-title"><h1>{t("nav_system_pce")}</h1><Purpose>{t("purpose_system_pce")}</Purpose></div>
      <form ref={at.ref} className="card stack" onSubmit={save}>
        <h2>{t("pce_section_connection")}</h2>
        <div className="form-grid">
        <label>
          {t("pce_deployment")}
          <select name="deployment_type" value={form.deployment_type}
                  onChange={(e) => set("deployment_type", e.target.value as Form["deployment_type"])}>
            <option value="on_prem">{t("deployment_on_prem")}</option>
            <option value="saas">{t("deployment_saas")}</option>
          </select>
        </label>
        <label>
          {t("pce_url")}
          <input name="url" {...fieldError("url", fieldErr)} value={form.url} onChange={(e) => set("url", e.target.value)}
                 placeholder={saas ? "https://xx-scpN.illum.io:443" : "https://pce.example.com:8443"} />
          <span className="hint">{t(saas ? "pce_url_hint_saas" : "pce_url_hint_on_prem")}</span>
          <FieldError name="url" error={fieldErr} />
        </label>
        <label>
          {t("pce_org_id")}
          <input name="org_id" {...fieldError("org_id", fieldErr)} inputMode="numeric" value={form.org_id} onChange={(e) => set("org_id", e.target.value)} />
          {view.url && form.org_id.trim() !== view.org_id && <span className="hint" data-role="pce-org-changed">{t("pce_org_change_hint")}</span>}
          <FieldError name="org_id" error={fieldErr} />
        </label>
        <label>
          {t("pce_api_key")}
          <input name="api_key" {...fieldError("api_key", fieldErr)} autoComplete="off" value={form.api_key} onChange={(e) => set("api_key", e.target.value)} />
          <span className="hint">{t("pce_key_role_hint")}</span>
          {loaded.api_key && <span className="hint">{t("pce_secret_hint")}</span>}
          <FieldError name="api_key" error={fieldErr} />
        </label>
        <label>
          {t("pce_api_secret")}
          <input name="api_secret" {...fieldError("api_secret", fieldErr)} type="password" autoComplete="new-password" value={form.api_secret}
                 onChange={(e) => set("api_secret", e.target.value)} />
          {loaded.api_secret && <span className="hint">{t("pce_secret_hint")}</span>}
          <FieldError name="api_secret" error={fieldErr} />
        </label>
        <label>
          {t("pce_verify_tls")}
          <select name="tls" value={form.tls} onChange={(e) => set("tls", e.target.value as TlsMode)}>
            <option value="system">{t("verify_system")}</option>
            <option value="bundle">{t("verify_bundle")}</option>
            <option value="off">{t("verify_off")}</option>
          </select>
        </label>
        {form.tls === "bundle" && (
          <label>
            {t("pce_ca_path")}
            <input name="ca_path" {...fieldError(CA, fieldErr)} value={form.ca_path} onChange={(e) => set("ca_path", e.target.value)}
                   placeholder="/etc/pki/tls/certs/pce-ca.pem" />
            <FieldError name={CA} error={fieldErr} />
          </label>
        )}
        </div>
        <h2>{t("pce_write_key_title")}</h2>
        <p className="hint">{t("pce_write_key_hint")}</p>
        <div className="form-grid" data-role="pce-write-key">
          <label>
            {t("pce_write_api_key")}
            <input name="write_api_key" {...fieldError("write_api_key", fieldErr)} autoComplete="off" value={form.write_api_key} disabled={form.clear_write_key}
                   onChange={(e) => set("write_api_key", e.target.value)} />
            <FieldError name="write_api_key" error={fieldErr} />
          </label>
          <label>
            {t("pce_write_api_secret")}
            <input name="write_api_secret" {...fieldError("write_api_secret", fieldErr)} type="password" autoComplete="new-password" value={form.write_api_secret}
                   disabled={form.clear_write_key} onChange={(e) => set("write_api_secret", e.target.value)} />
            {writeSaved && <span className="hint">{t("pce_secret_hint")}</span>}
            <FieldError name="write_api_secret" error={fieldErr} />
          </label>
          {writeSaved && (
            <label>
              <input type="checkbox" name="clear_write_key" checked={form.clear_write_key}
                     onChange={(e) => set("clear_write_key", e.target.checked)} /> {t("pce_write_key_clear")}
            </label>
          )}
        </div>
        {/* what is set there is never folded away, nor a field the server refused */}
        <Disclosure role="pce-more" summary={t("pce_section_more")} again={error}
                    open={Boolean(loaded.console_url || loaded.events_timeout !== null
                      || fieldError("console_url", fieldErr)["aria-invalid"] || fieldError("events_timeout_seconds", fieldErr)["aria-invalid"])}>
        <div className="form-grid">
        <label>
          {t("pce_console_url")}
          <input name="console_url" {...fieldError("console_url", fieldErr)} value={form.console_url} onChange={(e) => set("console_url", e.target.value)}
                 placeholder={saas ? SAAS_CONSOLE : form.url} />
          <span className="hint">{t(saas ? "pce_console_url_hint_saas" : "pce_console_url_hint_on_prem")}</span>
          <FieldError name="console_url" error={fieldErr} />
        </label>
        <label>
          {t("pce_events_timeout")}
          <NumberInput name="events_timeout" optional min={5} max={600} value={form.events_timeout}
                       invalid={Boolean(fieldError("events_timeout_seconds", fieldErr)["aria-invalid"])}
                       describedBy={fieldError("events_timeout_seconds", fieldErr)["aria-describedby"]}
                       onChange={(v) => set("events_timeout", v)} />
          <span className="hint">{t("pce_events_timeout_hint", { seconds: saas ? "180" : "30" })}</span>
          <FieldError name="events_timeout_seconds" error={fieldErr} />
        </label>
        </div>
        </Disclosure>
        {generalError && <div className="form-error" role="alert">{t(generalError.message_key, generalError.params)}</div>}
        <ConflictNote at={at} labels={labels}
                      value={(key, theirs) => SECRETS.has(key) ? null : key === "tls" ? t(TLS_KEYS[theirs.tls])
                        : key === "deployment_type" ? t(theirs.deployment_type === "saas" ? "deployment_saas" : "deployment_on_prem")
                        : String(theirs[key] ?? "")} />
        {asked?.code === "pce_target_needs_choice" && (
          <div className="notice span-all" role="alert" data-role="pce-data-choice">
            <p>{t("pce_choice_intro", asked.params)}</p>
            <div className="actions">
              <button type="button" className="btn-primary" disabled={at.busy} aria-busy={at.busy || undefined}
                      onClick={() => void send({ data_choice: "keep", data_choice_target: target })}>
                {t("pce_choice_keep")}
              </button>
              <button type="button" className="btn-danger" disabled={at.busy} aria-busy={at.busy || undefined}
                      onClick={() => void send({ data_choice: "clear", data_choice_target: target })}>
                {t("pce_choice_clear")}
              </button>
            </div>
            <p className="hint">{t("pce_choice_hint")}</p>
          </div>
        )}
        {asked?.code === "pce_other_org_needs_clear" && (
          <div className="notice span-all" role="alert" data-role="pce-org-choice">
            <p>{t("pce_org_choice_intro", asked.params)}</p>
            <div className="actions">
              <button type="button" className="btn-danger" disabled={at.busy} aria-busy={at.busy || undefined} data-role="pce-org-clear"
                      onClick={() => void send({ data_choice: "clear", data_choice_target: target })}>
                {t("pce_org_choice_clear")}
              </button>
              <button type="button" className="btn-quiet" disabled={at.busy} onClick={() => at.setError(null)}>{t("btn_cancel")}</button>
            </div>
          </div>
        )}
        {at.saved && <p className="form-ok" role="status">{t("saved_ok")}</p>}
        {keptNote && <p className="notice" role="status">{t("pce_kept_notice")}</p>}
        {resetNote && (
          <p className="notice" role="status">
            {t("pce_reset_notice")}
            {resetNote.moved && <> {t("pce_reset_archive_moved", { folder: resetNote.moved })}</>}
          </p>
        )}
        <div className="actions">
          <button type="submit" className="btn-primary" disabled={at.busy} aria-busy={at.busy || undefined}>{t("btn_save")}</button>
          <button type="button" className="btn-quiet" disabled={testing} aria-busy={testing || undefined} onClick={() => void test()}>
            {t("btn_test_connection")}
          </button>
          <span className="hint">{t(at.dirty ? "pce_test_hint_unsaved" : "pce_test_hint")}</span>
        </div>
      </form>
      <div className="card" data-role="pce-probe">
        <h2>{t("probe_results_title")}</h2>
        {runError ? (
          <p className="form-error" role="alert" data-role="probe-unread">
            {t("pce_probe_unread", { why: t(runError.message_key, runError.params) })}{" "}
            <button type="button" className="btn-quiet inline-action" onClick={() => void readRun()}>{t("btn_try_again")}</button>
          </p>
        ) : <ProbeResults checkedAt={run?.checked_at ?? null} results={run?.results ?? []} />}
      </div>
    </section>
  );
}

registerNav({ section: "system", path: "/system/pce", labelKey: "nav_system_pce", order: 10, component: PceConnection });
