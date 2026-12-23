import { type FormEvent, useEffect, useRef, useState } from "react";
import { Link, Navigate } from "react-router-dom";

import { type ApiError, call } from "../../api/client";
import type { ChannelsInput, ChannelsView } from "../../api/generated";
import { formatTime } from "../../components/ProbeResults";
import { Disclosure } from "../../components/ui";
import { t, useLang } from "../../i18n";
import { registerNav } from "../../shell/nav";
import { notifyShellStatus } from "../../shell/status";
import { useUnsavedChanges } from "../../shell/unsaved";

type Kind = keyof ChannelsInput;
const KINDS: Kind[] = ["smtp", "line", "telegram", "teams", "webhook"];
const TITLE_KEYS: Record<Kind, string> = {
  smtp: "channel_smtp", line: "channel_line", telegram: "channel_telegram", teams: "channel_teams", webhook: "channel_webhook",
};
const HINT_KEYS: Record<Kind, string> = {
  smtp: "channel_smtp_hint", line: "channel_line_hint", telegram: "channel_telegram_hint", teams: "channel_teams_hint",
  webhook: "channel_webhook_hint",
};
// One row per field: [field, label key, secret]
const FIELDS: Record<Kind, [string, string, boolean][]> = {
  smtp: [["host", "smtp_host", false], ["port", "smtp_port", false], ["username", "smtp_username", false],
         ["password", "smtp_password", true], ["sender", "smtp_sender", false], ["recipients", "smtp_recipients", false]],
  line: [["access_token", "line_access_token", true], ["target_id", "line_target_id", false]],
  telegram: [["bot_token", "telegram_bot_token", true], ["chat_id", "telegram_chat_id", false]],
  teams: [["webhook_url", "teams_webhook_url", true]],
  webhook: [["url", "webhook_url", true]],
};
// what each needs before it can be turned on (settings/schema.py, the channels' _complete)
const NEEDED: Record<Kind, string[]> = {
  smtp: ["host", "sender", "recipients"], line: ["access_token", "target_id"], telegram: ["bot_token", "chat_id"],
  teams: ["webhook_url"], webhook: ["url"],
};
const SECURITY_KEYS: Record<string, string> = { none: "smtp_security_none", starttls: "smtp_security_starttls", tls: "smtp_security_tls" };

type Result = { ok: boolean; error: string | null } | ApiError;

export function Channels({ embedded = false }: { embedded?: boolean }) {
  const lang = useLang();
  const [view, setView] = useState<ChannelsView | null>(null);
  const [channels, setChannels] = useState<ChannelsInput | null>(null);
  const [recipientText, setRecipientText] = useState("");
  const [error, setError] = useState<ApiError | null>(null);
  const [saved, setSaved] = useState(false);
  const [results, setResults] = useState<Partial<Record<Kind, Result>>>({});
  const [allNone, setAllNone] = useState(false);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState<Kind | null>(null);
  const [testingAll, setTestingAll] = useState(false);
  const formRef = useRef<HTMLFormElement>(null);
  useUnsavedChanges(Boolean(view && channels && (JSON.stringify(channels) !== JSON.stringify(view.channels) ||
    recipientText !== view.channels.smtp.recipients.join("\n"))), formRef);

  const load = (v: ChannelsView) => { setView(v); setChannels(v.channels); setRecipientText(v.channels.smtp.recipients.join("\n")); };
  useEffect(() => {
    void call("system.channels.get").then((env) => {
      if (env.ok && env.data) load(env.data);
      else setError(env.error);
    });
  }, []);

  if (!view || !channels) {
    return (
      <section className="page">
        {!embedded && <h1>{t("nav_system_channels")}</h1>}
        {error && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
      </section>
    );
  }

  const set = (kind: Kind, field: string, value: unknown) => {
    setChannels({ ...channels, [kind]: { ...channels[kind], [field]: value } });
    setSaved(false);
  };

  const payload = () => channels && ({
    ...channels,
    smtp: { ...channels.smtp, recipients: recipientText.split(/[\s,;]+/).filter(Boolean) },
  });

  async function save(e: FormEvent) {
    e.preventDefault();
    if (!view || !channels || saving) return;
    setSaving(true);
    const current = payload();
    if (!current) return;
    const env = await call("system.channels.update", { revision: view.revision, channels: current });
    setSaving(false);
    if (env.ok && env.data) { load(env.data); setError(null); setSaved(true); notifyShellStatus(); }
    else { setError(env.error); setSaved(false); }
  }

  async function test(kind: Kind) {
    if (!channels || testing !== null) return;
    setTesting(kind);
    const current = payload();
    if (!current) return;
    const env = await call("system.channels.test", { channel: kind, channels: current });
    setTesting(null);
    setResults({ ...results, [kind]: env.ok && env.data ? env.data : (env.error as ApiError) });
  }

  /** Every enabled channel, with the values on the page; each answer lands beside its channel. */
  async function testAll() {
    if (!channels || testingAll) return;
    setTestingAll(true);
    setAllNone(false);
    const current = payload();
    if (!current) return;
    const env = await call("system.channels.test_all", { channels: current });
    setTestingAll(false);
    if (!env.ok || !env.data) { setError(env.error); return; }
    setError(null);
    setAllNone(env.data.results.length === 0);
    setResults(Object.fromEntries(env.data.results.map((r) => [r.channel, { ok: r.ok, error: r.error }])));
  }

  /** Turned off with what it needs already saved: said, or the folded card reads as never set up. */
  const filled = (kind: Kind) => NEEDED[kind].every((field) => {
    const value = (view.channels[kind] as unknown as Record<string, unknown>)[field];
    return typeof value === "string" ? value !== "" : Array.isArray(value) && value.length > 0;
  });

  // the server names the field (alerts.channels.smtp…, channels.smtp.port): said in that channel's card, by its label
  const kindOf = (e: ApiError | null) => KINDS.find((kind) => e?.field?.split(".").includes(kind)) ?? null;
  const errorKind = kindOf(error);
  const said = (e: ApiError) => {
    const at = kindOf(e);
    const labels = at ? FIELDS[at] : [];
    const label = (field: string) => { const key = labels.find(([name]) => name === field)?.[1]; return key ? t(key) : field; };
    const field = e.field?.split(".").find((part) => labels.some(([name]) => name === part));
    const text = t(e.message_key, { ...e.params, ...(e.params.missing ? { missing: e.params.missing.split(", ").map(label).join(t("list_separator")) } : {}) });
    return field ? t("field_error", { field: label(field), text }) : text;
  };

  return (
    <section className="page stack">
      {!embedded && <h1>{t("nav_system_channels")}</h1>}
      <p className="hint">{t("channels_intro")}</p>
      {!view.gui_external_url_set && (
        <p className="notice" data-role="no-gui-link">{t("channels_no_link")} <Link to="/reports?tab=settings">{t("channels_no_link_set")}</Link></p>
      )}
      <form ref={formRef} className="stack" onSubmit={save} data-role="channels">
        {KINDS.map((kind) => {
          const c = channels[kind] as unknown as Record<string, unknown>;
          const state = view.state.find((s) => s.channel === kind);
          const result = results[kind];
          return (
            <div key={kind} className="card stack" data-channel={kind}>
              <div className="row card-head">
                <h2>{t(TITLE_KEYS[kind])}</h2>
                <label className="check">
                  <input type="checkbox" name={`${kind}_enabled`} checked={Boolean(c.enabled)}
                         onChange={(e) => set(kind, "enabled", e.target.checked)} />
                  {t("channel_enabled")}
                </label>
              </div>
              <Disclosure role="channel-fields" open={Boolean(c.enabled) || errorKind === kind} again={errorKind === kind ? error : null}
                          summary={t(!c.enabled && filled(kind) ? "channel_fields_filled" : "channel_fields")}>
              <p className="hint">{t(HINT_KEYS[kind])}</p>
              <div className="form-grid">
                {FIELDS[kind].map(([field, labelKey, secret]) => (
                  <label key={field}>
                    {t(labelKey)}
                    {field === "recipients" ? (
                      <textarea name={`${kind}_${field}`} rows={2} value={recipientText}
                                onChange={(e) => { setRecipientText(e.target.value); setSaved(false); }} />
                    ) : (
                      <input name={`${kind}_${field}`} type={secret ? "password" : "text"} autoComplete="off"
                             value={String(c[field] ?? "")}
                             onChange={(e) => set(kind, field, field === "port" ? Number(e.target.value) : e.target.value)} />
                    )}
                    {secret && Boolean((view.channels[kind] as unknown as Record<string, unknown>)[field]) && <span className="hint">{t("channel_secret_hint")}</span>}
                  </label>
                ))}
                {kind === "smtp" && (
                  <label>
                    {t("smtp_security")}
                    <select name="smtp_security" value={String(c.security)} onChange={(e) => set(kind, "security", e.target.value)}>
                      {Object.keys(SECURITY_KEYS).map((s) => <option key={s} value={s}>{t(SECURITY_KEYS[s] ?? s)}</option>)}
                    </select>
                  </label>
                )}
              </div>
              <div className="row">
                <button type="button" className="btn-quiet" disabled={testing !== null} aria-busy={testing === kind || undefined} onClick={() => void test(kind)}>{t("channel_test")}</button>
              </div>
              </Disclosure>
              {/* outside what folds: "test every channel" answers here too */}
              {result && ("message_key" in result
                ? <p className="form-error" data-role="test-result" role="status">
                    {/* the whole page is checked, so what stops this test can be another channel's */}
                    {t("channel_test_not_sent", { why: kindOf(result) === null || kindOf(result) === kind ? said(result)
                      : t("field_error", { field: t(TITLE_KEYS[kindOf(result) ?? kind]), text: said(result) }) })}</p>
                : <p className={result.ok ? "form-ok" : "form-error"} data-role="test-result" role="status">
                    {result.ok ? (result.error ? `${t("channel_test_ok")} ${t("delivery_not_reached", { who: result.error })}` : t("channel_test_ok")) : t("channel_test_failed", { error: result.error ?? "" })}
                  </p>)}
              {error && errorKind === kind && <p className="form-error" data-field={error.field ?? ""} role="alert">{said(error)}</p>}
              {state?.last_error && (
                <p className="hint" data-role="channel-last-error">
                  {state.consecutive_failures === 0 ? t("delivery_not_reached", { who: state.last_error }) : t("channel_last_error", { error: state.last_error })}
                  {state.cooldown_until && ` · ${t("channel_resting", { until: formatTime(state.cooldown_until, lang) })}`}
                </p>
              )}
            </div>
          );
        })}
        {error && !errorKind && <p className="form-error" data-field={error.field ?? ""} role="alert">{t(error.message_key, error.params)}</p>}
        {error && errorKind && <p className="form-error" role="status">{t("channels_error_above", { channel: t(TITLE_KEYS[errorKind]) })}</p>}
        {saved && <p className="form-ok" role="status">{t("saved_ok")}</p>}
        {allNone && <p className="hint" role="status" data-role="test-all-none">{t("channels_test_all_none")}</p>}
        <div className="actions">
          <button type="button" className="btn-quiet" disabled={testingAll} aria-busy={testingAll || undefined} data-role="test-all" onClick={() => void testAll()}>
            {t("channels_test_all")}
          </button>
          <button type="submit" className="btn-primary" disabled={saving} aria-busy={saving || undefined}>{t("btn_save")}</button>
        </div>
      </form>
    </section>
  );
}

/** Channels live on the alert rules page now (UI redesign spec §4.9); old bookmarks land on its tab. */
function ChannelsRedirect() {
  return <Navigate to="/alert-rules?tab=channels" replace />;
}

registerNav({ section: "system", path: "/system/channels", labelKey: "nav_system_channels", order: 25,
              component: ChannelsRedirect, hidden: true });
