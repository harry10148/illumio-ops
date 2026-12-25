import { type FormEvent, useState } from "react";
import { Link, Navigate } from "react-router-dom";

import { type ApiError, call } from "../../api/client";
import type { ChannelsInput, ChannelsView } from "../../api/generated";
import { fieldError } from "../../components/FieldError";
import { NumberInput } from "../../components/NumberInput";
import { formatTime } from "../../components/ProbeResults";
import { Disclosure } from "../../components/ui";
import { t, useLang } from "../../i18n";
import { announce } from "../../shell/announce";
import { registerNav } from "../../shell/nav";
import { useAct } from "../../shell/requests";
import { ConflictNote, useSavedForm } from "../../shell/savedForm";
import { notifyShellStatus } from "../../shell/status";
import { splitList } from "../../typed";
import { SEVERITIES, channelTakes } from "../alerts/common";
import { afterSave } from "./afterSave";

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

/** The page's copy: one key per channel (somebody else saving another channel meanwhile is no conflict); the SMTP
 * recipients as typed, the port as a number or none while it is being typed (never 0 or NaN). */
type SmtpForm = Omit<ChannelsInput["smtp"], "recipients" | "port"> & { recipients: string; port: number | null };
type Form = Omit<ChannelsInput, "smtp"> & { smtp: SmtpForm };
type Result = { ok: boolean; error: string | null } | ApiError;
/** A test's answer, and the channel's values it was for: shown only while the channel still has them (review C14). */
type Tested = { result: Result; values: string };

function toForm(v: ChannelsView): Form {
  return { ...v.channels, smtp: { ...v.channels.smtp, recipients: v.channels.smtp.recipients.join("\n") } };
}

function payload(f: Form): ChannelsInput {
  return { ...f, smtp: { ...f.smtp, port: f.smtp.port ?? NaN, recipients: splitList(f.smtp.recipients) } };
}

export function Channels({ embedded = false }: { embedded?: boolean }) {
  const lang = useLang();
  const at = useSavedForm<ChannelsView, Form>({
    read: () => call("system.channels.get"),
    write: (revision, f) => call("system.channels.update", { revision, channels: payload(f) }),
    toForm,
  });
  const { view, form, error } = at;
  const [tested, setTested] = useState<Partial<Record<Kind, Tested>>>({});
  const [allNone, setAllNone] = useState(false);
  const [testing, setTesting] = useState<Kind | "all" | null>(null);
  const [testError, setTestError] = useState<ApiError | null>(null);
  const [lastAct, setLastAct] = useState<"save" | "test" | null>(null);  // only the latest action's outcome is said
  const [, act] = useAct();  // one test at a time: a single one and "test all" never send twice to one channel

  if (!view || !form) {
    return (
      <section className="page">
        {!embedded && <h1>{t("nav_system_channels")}</h1>}
        {error && (
          <p className="form-error" role="alert">
            {t(error.message_key, error.params)}{" "}
            <button type="button" className="btn-quiet inline-action" onClick={() => void at.reload()}>{t("btn_try_again")}</button>
          </p>
        )}
        {!error && <p className="muted">{t("loading")}</p>}
      </section>
    );
  }

  const set = (kind: Kind, field: string, value: unknown) => at.set((f) => ({ ...f, [kind]: { ...f[kind], [field]: value } }));
  const valuesOf = (f: Form, kind: Kind) => JSON.stringify(f[kind]);

  async function save(e: FormEvent) {
    e.preventDefault();
    setLastAct("save");
    setTested({});
    setAllNone(false);
    setTestError(null);
    const kept = await at.submit();
    afterSave(at.ref.current, kept !== null);
    if (kept) notifyShellStatus();
  }

  const test = (kind: Kind) => act(async () => {
    if (!form) return;
    setTesting(kind);
    setLastAct("test");
    setTestError(null);
    const sent = form;
    const env = await call("system.channels.test", { channel: kind, channels: payload(sent) });
    setTesting(null);
    const result = env.ok && env.data ? env.data : (env.error as ApiError);
    setTested((was) => ({ ...was, [kind]: { result, values: valuesOf(sent, kind) } }));
    announce(`${t(TITLE_KEYS[kind])}: ${sayResult(result, kind)}`);
  });

  /** Every enabled channel, with the values on the page; each answer lands beside its channel. */
  const testAll = () => act(async () => {
    if (!form) return;
    setTesting("all");
    setLastAct("test");
    setAllNone(false);
    setTestError(null);
    const sent = form;
    const env = await call("system.channels.test_all", { channels: payload(sent) });
    setTesting(null);
    if (!env.ok || !env.data) { setTestError(env.error); return; }
    setAllNone(env.data.results.length === 0);
    setTested(Object.fromEntries(env.data.results.map((r) => [r.channel, { result: { ok: r.ok, error: r.error }, values: valuesOf(sent, r.channel) }])));
    announce(env.data.results.length === 0 ? t("channels_test_all_none")
      : env.data.results.map((r) => `${t(TITLE_KEYS[r.channel])}: ${sayResult({ ok: r.ok, error: r.error }, r.channel)}`).join(" "));
  });

  /** Turned off with what it needs already saved: said, or the folded card reads as never set up. */
  const filled = (kind: Kind) => NEEDED[kind].every((field) => {
    const value = (view.channels[kind] as unknown as Record<string, unknown>)[field];
    return typeof value === "string" ? value !== "" : Array.isArray(value) && value.length > 0;
  });

  // the server names the field (alerts.channels.smtp…, channels.smtp.port): said in that channel's card, by its label
  const kindOf = (e: ApiError | null) => KINDS.find((kind) => e?.field?.split(".").includes(kind)) ?? null;
  const shownError = error ?? testError;
  const errorKind = kindOf(shownError);
  const said = (e: ApiError) => {
    const k = kindOf(e);
    const labels = k ? FIELDS[k] : [];
    const label = (field: string) => { const key = labels.find(([name]) => name === field)?.[1]; return key ? t(key) : field; };
    const field = e.field?.split(".").find((part) => labels.some(([name]) => name === part));
    const text = t(e.message_key, { ...e.params, ...(e.params.missing ? { missing: e.params.missing.split(", ").map(label).join(t("list_separator")) } : {}) });
    return field ? t("field_error", { field: label(field), text }) : text;
  };
  function sayResult(result: Result, kind: Kind): string {
    if ("message_key" in result) {
      const k = kindOf(result);
      return t("channel_test_not_sent", { why: k === null || k === kind ? said(result) : t("field_error", { field: t(TITLE_KEYS[k]), text: said(result) }) });
    }
    return result.ok ? (result.error ? `${t("channel_test_ok")} ${t("delivery_not_reached", { who: result.error })}` : t("channel_test_ok"))
      : t("channel_test_failed", { error: result.error ?? "" });
  }
  // a field the server refused is marked at the field (and named in the card)
  // (said once, in the card, by the field's label: tied to it here)
  const fieldProps = (kind: Kind, field: string) =>
    fieldError(`${kind}.${field}`, shownError)["aria-invalid"] ? { "aria-invalid": true as const, "aria-describedby": `channel-error-${kind}` } : {};

  return (
    <section className="page stack">
      {!embedded && <h1>{t("nav_system_channels")}</h1>}
      <p className="hint">{t("channels_intro")}</p>
      {!view.gui_external_url_set && (
        <p className="notice" data-role="no-gui-link">{t("channels_no_link")} <Link to="/reports?tab=settings">{t("channels_no_link_set")}</Link></p>
      )}
      <form ref={at.ref} className="stack" onSubmit={save} data-role="channels">
        {KINDS.map((kind) => {
          const c = form[kind] as unknown as Record<string, unknown>;
          const state = view.state.find((s) => s.channel === kind);
          const got = tested[kind];
          const result = lastAct === "test" && got && got.values === valuesOf(form, kind) ? got.result : null;
          const title = t(TITLE_KEYS[kind]);
          return (
            <div key={kind} className="card stack" data-channel={kind}>
              <div className="row card-head">
                <h2>{title}</h2>
                <label className="check">
                  <input type="checkbox" name={`${kind}_enabled`} checked={Boolean(c.enabled)}
                         aria-label={t("named_action", { action: t("channel_enabled"), name: title })}
                         onChange={(e) => set(kind, "enabled", e.target.checked)} />
                  {t("channel_enabled")}
                </label>
              </div>
              <Disclosure role="channel-fields" open={Boolean(c.enabled) || errorKind === kind} again={errorKind === kind ? shownError : null}
                          summary={t(!c.enabled && filled(kind) ? "channel_fields_filled" : "channel_fields")}>
              <p className="hint">{t(HINT_KEYS[kind])}</p>
              <div className="form-grid">
                {FIELDS[kind].map(([field, labelKey, secret]) => (
                  <label key={field}>
                    {t(labelKey)}
                    {field === "recipients" ? (
                      <textarea name={`${kind}_${field}`} rows={2} value={form.smtp.recipients} {...fieldProps(kind, field)}
                                onChange={(e) => set(kind, field, e.target.value)} />
                    ) : field === "port" ? (
                      <NumberInput name={`${kind}_${field}`} min={1} max={65535} value={form.smtp.port}
                                   invalid={Boolean(fieldProps(kind, field)["aria-invalid"])} describedBy={fieldProps(kind, field)["aria-describedby"]}
                                   onChange={(v) => set(kind, field, v)} />
                    ) : (
                      <input name={`${kind}_${field}`} type={secret ? "password" : "text"} autoComplete="off" {...fieldProps(kind, field)}
                             value={String(c[field] ?? "")} onChange={(e) => set(kind, field, e.target.value)} />
                    )}
                    {field === "recipients" && <span className="hint">{t("smtp_recipients_split", { n: String(splitList(form.smtp.recipients).length) })}</span>}
                    {secret && Boolean((view.channels[kind] as unknown as Record<string, unknown>)[field]) && <span className="hint">{t("channel_secret_hint")}</span>}
                  </label>
                ))}
                <label>
                  {t("channel_from")}
                  <select name={`${kind}_min_severity`} value={String(c.min_severity)} onChange={(e) => set(kind, "min_severity", e.target.value)}>
                    {SEVERITIES.map((s) => <option key={s} value={s}>{channelTakes(s)}</option>)}
                  </select>
                  <span className="hint">{t("channel_from_hint")}</span>
                </label>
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
                <button type="button" className="btn-quiet" disabled={testing !== null} aria-busy={testing === kind || undefined}
                        aria-label={t("named_action", { action: t("channel_test"), name: title })} onClick={() => void test(kind)}>{t("channel_test")}</button>
              </div>
              </Disclosure>
              {/* outside what folds: "test every channel" answers here too */}
              {result && <p className={!("message_key" in result) && result.ok ? "form-ok" : "form-error"} data-role="test-result" role="status">{sayResult(result, kind)}</p>}
              {shownError && errorKind === kind && <p className="form-error" id={`channel-error-${kind}`} data-field={shownError.field ?? ""} role="alert">{said(shownError)}</p>}
              {state?.last_error && (
                <p className="hint" data-role="channel-last-error">
                  {state.consecutive_failures === 0 ? t("delivery_not_reached", { who: state.last_error }) : t("channel_last_error", { error: state.last_error })}
                  {state.cooldown_until && ` · ${t("channel_resting", { until: formatTime(state.cooldown_until, lang) })}`}
                </p>
              )}
            </div>
          );
        })}
        {shownError && !errorKind && <p className="form-error" data-field={shownError.field ?? ""} role="alert">{t(shownError.message_key, shownError.params)}</p>}
        {shownError && errorKind && <p className="form-error" role="status">{t(error ? "channels_error_above" : "channels_test_error_above", { channel: t(TITLE_KEYS[errorKind]) })}</p>}
        <ConflictNote at={at} labels={Object.fromEntries(KINDS.map((k) => [k, t(TITLE_KEYS[k])]))} />
        {at.saved && lastAct === "save" && <p className="form-ok" role="status">{t("saved_ok")}</p>}
        {allNone && lastAct === "test" && <p className="hint" role="status" data-role="test-all-none">{t("channels_test_all_none")}</p>}
        <div className="actions">
          <button type="button" className="btn-quiet" disabled={testing !== null} aria-busy={testing === "all" || undefined} data-role="test-all" onClick={() => void testAll()}>
            {t("channels_test_all")}
          </button>
          <button type="submit" className="btn-primary" disabled={at.busy} aria-busy={at.busy || undefined}>{t("btn_save")}</button>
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
