import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";

import { type ApiError, call } from "../../api/client";
import type { CsrRequest, TlsStatus, TlsUpdate } from "../../api/generated";
import { formatTime } from "../../components/ProbeResults";
import { NumberInput } from "../../components/NumberInput";
import { Disclosure, Purpose } from "../../components/ui";
import { t, useLang } from "../../i18n";
import { announce } from "../../shell/announce";
import { registerNav } from "../../shell/nav";
import { useAct } from "../../shell/requests";
import { ConflictNote, useSavedForm } from "../../shell/savedForm";
import { useUnsavedChanges } from "../../shell/unsaved";
import { splitList } from "../../typed";
import { afterSave } from "./afterSave";

function ErrorLine({ error }: { error: ApiError | null }) {
  if (!error) return null;
  return <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>;
}

function CertCard({ status }: { status: TlsStatus }) {
  const lang = useLang();
  const cert = status.cert;
  const tone = !cert ? "neutral" : cert.days_remaining <= 0 ? "crit" : cert.days_remaining <= 30 ? "warn" : "ok";
  return (
    <div className="card">
      <h2>{t("tls_current_title")}</h2>
      {status.restart_required && <p className="banner" data-tone="warn" role="status">{t("tls_restart_required")}</p>}
      {!status.enabled && <p className="banner" data-tone="warn">{t("tls_disabled_note")}</p>}
      {cert ? (
        <dl className="kv-list">
          <dt>{t("tls_subject")}</dt>
          <dd>{cert.subject_cn}</dd>
          <dt>{t("tls_issuer")}</dt>
          <dd>{cert.self_signed ? t("tls_self_signed") : cert.issuer_cn}</dd>
          <dt>{t("tls_valid_until")}</dt>
          <dd>
            {formatTime(cert.not_after, lang)}{" "}
            <span className="badge" data-tone={tone}>{t("tls_days_left", { n: String(cert.days_remaining) })}</span>
          </dd>
          <dt>{t("tls_covers")}</dt>
          <dd className="wrap">{cert.san.join(", ") || "—"}</dd>
        </dl>
      ) : (
        <p className="muted">{t("tls_no_cert")}</p>
      )}
    </div>
  );
}

type Done = "saved" | "renewed" | "imported";
const DONE_KEYS: Record<Done, string> = { saved: "saved_ok", renewed: "tls_renewed", imported: "tls_imported" };

/** The page's copy of the settings; the two day counts as typed (none while a box is empty, never 0). */
type Form = Omit<TlsUpdate, "revision" | "validity_days" | "auto_renew_days"> & { validity_days: number | null; auto_renew_days: number | null };
const toForm = (s: TlsStatus): Form => ({
  enabled: s.enabled, mode: s.mode, cert_file: s.cert_file, key_file: s.key_file, auto_renew: s.auto_renew,
  auto_renew_days: s.auto_renew_days, validity_days: s.validity_days, key_algorithm: s.key_algorithm, min_version: s.min_version,
});
const LABELS: Record<keyof Form, string> = {
  enabled: "tls_enabled", mode: "tls_source", cert_file: "tls_cert_file", key_file: "tls_key_file", auto_renew: "tls_auto_renew",
  auto_renew_days: "tls_auto_renew_days", validity_days: "tls_validity_days", key_algorithm: "tls_key_algorithm", min_version: "tls_min_version",
};

/** done: what was just done here, by this card or the CA-signed one. The card is no longer drawn again from the start
 * on every save (review A19: what was typed meanwhile was lost). */
function SettingsCard({ again, done, onSaved, onChanged }: {
  again: number; done: Done | null; onSaved: (s: TlsStatus, done: Done) => void; onChanged: () => void;
}) {
  const at = useSavedForm<TlsStatus, Form>({
    read: () => call("system.tls.status"),
    write: (revision, f) => call("system.tls.update", { ...f, revision, validity_days: f.validity_days ?? NaN, auto_renew_days: f.auto_renew_days ?? NaN }),
    toForm,
  });
  const { view: status, form, error } = at;
  const [renewing, act] = useAct();
  const [renewError, setRenewError] = useState<ApiError | null>(null);
  useEffect(() => { if (again) void at.refresh(); }, [again]);  // eslint-disable-line react-hooks/exhaustive-deps

  if (!status || !form) {
    return error ? (
      <p className="form-error" role="alert" data-role="tls-settings-unread">
        {t(error.message_key, error.params)}{" "}
        <button type="button" className="btn-quiet inline-action" onClick={() => void at.reload()}>{t("btn_try_again")}</button>
      </p>
    ) : <p className="card muted">{t("loading")}</p>;
  }
  const set = <K extends keyof Form>(k: K, v: Form[K]) => { at.set({ [k]: v } as Partial<Form>); setRenewError(null); onChanged(); };

  async function save(e: FormEvent) {
    e.preventDefault();
    onChanged();
    setRenewError(null);
    const kept = await at.submit();
    afterSave(at.ref.current, kept !== null);
    if (kept) onSaved(kept, "saved");
  }

  // a renewal makes the certificate the saved settings describe: with other ones typed, it would not be the one shown
  const renew = () => act(async () => {
    onChanged();
    at.setError(null);
    const env = await call("system.tls.renew");
    if (env.ok && env.data) {
      setRenewError(null);
      await at.refresh();
      onSaved(env.data, "renewed");
      announce(t("tls_renewed"));
    } else setRenewError(env.error);
  });

  const shown = renewError ?? error;
  const fieldErrorOf = (name: string) =>
    shown?.field === name ? <span className="field-error" role="alert" id={`tls-error-${name}`}>{t(shown.message_key, shown.params)}</span> : null;
  const invalid = (name: string) => (shown?.field === name ? { "aria-invalid": true as const, "aria-describedby": `tls-error-${name}` } : {});

  return (
    <form ref={at.ref} className="card form-grid" onSubmit={save} data-role="tls-settings">
      <h2 className="span-all">{t("tls_settings_title")}</h2>
      <label className="check">
        <input type="checkbox" name="enabled" checked={form.enabled} onChange={(e) => set("enabled", e.target.checked)} />
        {t("tls_enabled")}
      </label>
      <label>
        {t("tls_source")}
        <select name="mode" value={form.mode} onChange={(e) => set("mode", e.target.value as Form["mode"])}>
          <option value="self_signed">{t("tls_source_self_signed")}</option>
          <option value="provided">{t("tls_source_provided")}</option>
        </select>
      </label>
      {form.mode === "provided" ? (
        <>
          <label>
            {t("tls_cert_file")}
            <input name="cert_file" {...invalid("cert_file")} value={form.cert_file} onChange={(e) => set("cert_file", e.target.value)} />
            {fieldErrorOf("cert_file")}
          </label>
          <label>
            {t("tls_key_file")}
            <input name="key_file" {...invalid("key_file")} value={form.key_file} onChange={(e) => set("key_file", e.target.value)} />
            {fieldErrorOf("key_file")}
          </label>
        </>
      ) : (
        <>
          <label>
            {t("tls_validity_days")}
            <NumberInput name="validity_days" min={1} max={825} value={form.validity_days} onChange={(v) => set("validity_days", v)} />
          </label>
          <label>
            {t("tls_key_algorithm")}
            <select name="key_algorithm" value={form.key_algorithm}
                    onChange={(e) => set("key_algorithm", e.target.value as Form["key_algorithm"])}>
              <option value="ecdsa-p256">ECDSA P-256</option>
              <option value="rsa-2048">RSA 2048</option>
            </select>
          </label>
          <label className="check">
            <input type="checkbox" name="auto_renew" checked={form.auto_renew}
                   onChange={(e) => set("auto_renew", e.target.checked)} />
            {t("tls_auto_renew")}
          </label>
          <label>
            {t("tls_auto_renew_days")}
            <NumberInput name="auto_renew_days" min={1} max={365} value={form.auto_renew_days} onChange={(v) => set("auto_renew_days", v)} />
          </label>
        </>
      )}
      <label>
        {t("tls_min_version")}
        <select name="min_version" value={form.min_version}
                onChange={(e) => set("min_version", e.target.value as Form["min_version"])}>
          <option value="TLSv1.2">TLS 1.2</option>
          <option value="TLSv1.3">TLS 1.3</option>
        </select>
      </label>
      {shown && !["cert_file", "key_file"].includes(shown.field ?? "") && <div className="span-all"><ErrorLine error={shown} /></div>}
      <div className="span-all"><ConflictNote at={at} labels={Object.fromEntries(Object.entries(LABELS).map(([k, v]) => [k, t(v)]))} /></div>
      {done && <p className="form-ok" role="status">{t(DONE_KEYS[done])}</p>}
      <div className="actions">
        <button type="submit" className="btn-primary" disabled={at.busy || renewing} aria-busy={at.busy || undefined}>{t("btn_save")}</button>
        {status.mode === "self_signed" && (
          <button type="button" className="btn-quiet" disabled={at.busy || renewing || at.dirty} aria-busy={renewing || undefined}
                  aria-describedby={at.dirty ? "tls-renew-unsaved" : undefined} onClick={() => void renew()} data-role="tls-renew">
            {t("tls_renew_now")}
          </button>
        )}
        {status.mode === "self_signed" && at.dirty && <span className="hint" id="tls-renew-unsaved" data-role="tls-renew-unsaved">{t("tls_renew_unsaved")}</span>}
        <span className="hint">{t("tls_restart_hint")}</span>
      </div>
    </form>
  );
}

const REQ_LABELS: Record<string, string> = {
  cn: "tls_csr_cn", o: "tls_csr_o", ou: "tls_csr_ou", c: "tls_csr_c", san_dns: "tls_csr_san_dns", san_ip: "tls_csr_san_ip",
};
const BLANK_REQ = { cn: "", o: "", ou: "", c: "", san_dns: "", san_ip: "", key_algorithm: "rsa-2048" as CsrRequest["key_algorithm"] };

function CaSignedCard({ pending, onStart, onGenerated, onImported }: {
  pending: number; onStart: () => void; onGenerated: () => void; onImported: (s: TlsStatus) => void;
}) {
  const [req, setReq] = useState(BLANK_REQ);
  // the request it was generated from: shown only while the fields still say that (review A55)
  const [csr, setCsr] = useState<{ pem: string; for: string } | null>(null);
  const [pem, setPem] = useState("");
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, act] = useAct();
  const reqRef = useRef<HTMLFormElement>(null);
  const importRef = useRef<HTMLFormElement>(null);
  useUnsavedChanges(JSON.stringify(req) !== JSON.stringify(BLANK_REQ) && csr === null, reqRef);  // review B30
  useUnsavedChanges(pem.trim() !== "", importRef);
  const edit = (k: keyof typeof BLANK_REQ, v: string) => { setReq({ ...req, [k]: v }); setError(null); };

  const generate = (e: FormEvent) => {
    e.preventDefault();
    void act(async () => {
      const sent = JSON.stringify(req);
      setCsr(null);
      const env = await call("system.tls.csr", { ...req, san_dns: splitList(req.san_dns), san_ip: splitList(req.san_ip) });
      if (env.ok && env.data) {
        setCsr({ pem: env.data.csr_pem, for: sent });
        setError(null);
        onGenerated();
        announce(t("tls_csr_ready"));
      } else setError(env.error);
    });
  };

  const importCert = (e: FormEvent) => {
    e.preventDefault();
    void act(async () => {
      onStart();
      const env = await call("system.tls.import", { cert_pem: pem });
      if (env.ok && env.data) {
        setError(null);
        setPem("");
        onImported(env.data);
        announce(t("tls_imported"));
      } else setError(env.error);
    });
  };
  const shownCsr = csr && csr.for === JSON.stringify(req) ? csr.pem : null;
  // the field the server could not put in a request: named, and marked at its box
  const refused = error?.field && REQ_LABELS[error.field] ? error.field : null;
  const bad = (name: string) => (refused === name ? { "aria-invalid": true as const, "aria-describedby": "tls-ca-error" } : {});

  return (
    <div className="card" data-role="tls-ca">
      <Disclosure summary={t("tls_ca_title")} open={pending > 0}>
      <p className="muted">{t("tls_ca_intro")}</p>
      {pending > 0 && <p className="hint" data-role="tls-pending">{t("tls_pending_requests", { n: String(pending) })}</p>}
      <form ref={reqRef} className="form-grid" onSubmit={generate}>
        <label>{t("tls_csr_cn")}<input name="cn" {...bad("cn")} required value={req.cn} onChange={(e) => edit("cn", e.target.value)} /></label>
        <label>{t("tls_csr_o")}<input name="o" {...bad("o")} value={req.o} onChange={(e) => edit("o", e.target.value)} /></label>
        <label>{t("tls_csr_ou")}<input name="ou" {...bad("ou")} value={req.ou} onChange={(e) => edit("ou", e.target.value)} /></label>
        <label>{t("tls_csr_c")}<input name="c" {...bad("c")} maxLength={2} value={req.c} onChange={(e) => edit("c", e.target.value)} /></label>
        <label>{t("tls_csr_san_dns")}<input name="san_dns" {...bad("san_dns")} value={req.san_dns} onChange={(e) => edit("san_dns", e.target.value)} /></label>
        <label>{t("tls_csr_san_ip")}<input name="san_ip" {...bad("san_ip")} value={req.san_ip} onChange={(e) => edit("san_ip", e.target.value)} /></label>
        <div className="actions">
          <button type="submit" className="btn-quiet" disabled={busy} aria-busy={busy || undefined}>{t("tls_csr_generate")}</button>
        </div>
      </form>
      {shownCsr && (
        <label className="block">
          {t("tls_csr_result")}
          <textarea readOnly rows={8} value={shownCsr} className="mono" data-role="tls-csr" onFocus={(e) => e.currentTarget.select()} />
        </label>
      )}
      <form ref={importRef} onSubmit={importCert} className="block">
        <label>
          {t("tls_import_label")}
          <textarea name="cert_pem" rows={8} className="mono" value={pem} onChange={(e) => { setPem(e.target.value); setError(null); }}
                    placeholder="-----BEGIN CERTIFICATE-----" />
        </label>
        <div className="actions">
          <button type="submit" className="btn-quiet" disabled={busy || !pem.trim()} aria-busy={busy || undefined}>{t("tls_import")}</button>
        </div>
      </form>
      {error && (
        <p className="form-error" role="alert" id="tls-ca-error">
          {refused ? t("field_error", { field: t(REQ_LABELS[refused] ?? refused), text: t(error.message_key, error.params) })
            : t(error.message_key, error.params)}
        </p>
      )}
      </Disclosure>
    </div>
  );
}

export function Tls() {
  const [status, setStatus] = useState<TlsStatus | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [done, setDone] = useState<Done | null>(null);
  const [again, setAgain] = useState(0);  // an import changed the settings: the settings card takes them in
  const got = (next: TlsStatus, what: Done) => { setStatus(next); setDone(what); };

  const load = useCallback(async () => {
    const env = await call("system.tls.status");
    if (env.ok && env.data) { setStatus(env.data); setError(null); }
    else setError(env.error);
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <section className="page stack">
      <div className="page-title"><h1>{t("nav_system_tls")}</h1><Purpose>{t("purpose_system_tls")}</Purpose></div>
      {error && !status && (
        <p className="form-error" role="alert" data-role="tls-unread">
          {t(error.message_key, error.params)}{" "}
          <button type="button" className="btn-quiet inline-action" onClick={() => void load()}>{t("btn_try_again")}</button>
        </p>
      )}
      {!status && !error && <p className="muted">{t("loading")}</p>}
      {status && (
        <>
          <CertCard status={status} />
          <SettingsCard again={again} done={done} onSaved={got} onChanged={() => setDone(null)} />
          <CaSignedCard pending={status.pending_requests ?? 0} onStart={() => setDone(null)} onGenerated={() => void load()}
                        onImported={(next) => { got(next, "imported"); setAgain((n) => n + 1); }} />
        </>
      )}
    </section>
  );
}

registerNav({ section: "system", path: "/system/tls", labelKey: "nav_system_tls", order: 50, component: Tls });
