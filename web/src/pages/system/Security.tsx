import { type FormEvent, useCallback, useEffect, useState } from "react";

import { type ApiError, call, setCsrfToken } from "../../api/client";
import type { SecurityView } from "../../api/generated";
import { NumberInput } from "../../components/NumberInput";
import { Purpose } from "../../components/ui";
import { t } from "../../i18n";
import { notifyMeChanged } from "../../shell/Shell";
import { registerNav } from "../../shell/nav";
import { ConflictNote, useSavedForm } from "../../shell/savedForm";
import { splitList } from "../../typed";
import { afterSave } from "./afterSave";
import { PasswordChange } from "../PasswordChange";

const readSecurity = () => call("system.security.get");

function Unread({ error, onRetry, role }: { error: ApiError; onRetry: () => void; role: string }) {
  return (
    <p className="form-error" role="alert" data-role={role}>
      {t(error.message_key, error.params)}{" "}
      <button type="button" className="btn-quiet inline-action" onClick={onRetry}>{t("btn_try_again")}</button>
    </p>
  );
}

/** Who may sign in from where. Its own part of the settings: a session limit saved meanwhile is no conflict. */
function AllowedAddresses({ requesterIp, again }: { requesterIp: string; again: number }) {
  const at = useSavedForm<SecurityView, { allowed_ips: string }>({
    read: readSecurity,
    write: (revision, f, extra) => call("system.security.update", {
      revision, allowed_ips: splitList(f.allowed_ips), confirm_lockout: extra === true,
    }),
    toForm: (v) => ({ allowed_ips: v.allowed_ips.join("\n") }),
  });
  const { form, error } = at;
  useEffect(() => { if (again) void at.refresh(); }, [again]);  // eslint-disable-line react-hooks/exhaustive-deps

  async function save(confirmLockout: boolean) {
    const kept = await at.submit(confirmLockout);
    afterSave(at.ref.current, kept !== null);
  }

  if (!form) return error ? <Unread error={error} onRetry={() => void at.reload()} role="allowed-unread" /> : <p className="card muted">{t("loading")}</p>;
  return (
    <form ref={at.ref} className="card" onSubmit={(e: FormEvent) => { e.preventDefault(); void save(false); }} data-role="allowed-addresses">
      <h2>{t("security_allowed_title")}</h2>
      <p className="muted">{t("security_allowed_intro")}</p>
      <label className="block">
        {t("security_allowed_label")}
        <textarea name="allowed_ips" rows={6} className="mono" value={form.allowed_ips}
                  onChange={(e) => { at.set({ allowed_ips: e.target.value }); if (error?.code === "would_lock_out") at.setError(null); }}
                  placeholder={"192.168.1.10\n10.0.0.0/8"} />
        <span className="hint">{t("security_your_address", { ip: requesterIp })}</span>
      </label>
      {error && (
        <div className="form-error" role="alert">
          {t(error.message_key, error.params)}
          {error.code === "would_lock_out" && (
            <button type="button" className="btn-quiet inline-action" disabled={at.busy} aria-busy={at.busy || undefined} onClick={() => void save(true)}>
              {t("security_save_anyway")}
            </button>
          )}
        </div>
      )}
      <ConflictNote at={at} labels={{ allowed_ips: t("security_allowed_label") }} />
      {at.saved && <p className="form-ok" role="status">{t("saved_ok")}</p>}
      <div className="actions spaced">
        <button type="submit" className="btn-primary" disabled={at.busy} aria-busy={at.busy || undefined}>{t("security_save_addresses")}</button>
      </div>
    </form>
  );
}

/** How long a sign-in lasts: unused, and at the longest. */
function SessionLimits({ again }: { again: number }) {
  const at = useSavedForm<SecurityView, { idle: number | null; hours: number | null }>({
    read: readSecurity,
    write: (revision, f) => call("system.security.session", { revision, idle_timeout_minutes: f.idle ?? NaN, lifetime_hours: f.hours ?? NaN }),
    toForm: (v) => ({ idle: v.idle_timeout_minutes, hours: v.lifetime_hours }),
  });
  const { form, error } = at;
  useEffect(() => { if (again) void at.refresh(); }, [again]);  // eslint-disable-line react-hooks/exhaustive-deps

  async function submit(e: FormEvent) {
    e.preventDefault();
    const kept = await at.submit();
    afterSave(at.ref.current, kept !== null);
  }

  if (!form) return error ? <Unread error={error} onRetry={() => void at.reload()} role="session-unread" /> : <p className="card muted">{t("loading")}</p>;
  const fieldOf = (name: string) => (error?.field?.endsWith(name) ? { invalid: true, describedBy: "session-limits-error" } : {});
  return (
    <form ref={at.ref} className="card" onSubmit={submit} data-role="session-limits">
      <h2>{t("security_session_title")}</h2>
      <div className="row">
        <label>
          {t("security_session_idle")}
          <NumberInput name="idle_timeout_minutes" min={5} max={480} value={form.idle} {...fieldOf("idle_timeout_minutes")}
                       onChange={(v) => at.set({ idle: v })} />
        </label>
        <label>
          {t("security_session_lifetime")}
          <NumberInput name="lifetime_hours" min={1} max={24} value={form.hours} {...fieldOf("lifetime_hours")}
                       onChange={(v) => at.set({ hours: v })} />
        </label>
      </div>
      <p className="hint">{t("security_session_hint")}</p>
      {error && <div className="form-error" role="alert" id="session-limits-error">{t(error.message_key, error.params)}</div>}
      <ConflictNote at={at} labels={{ idle: t("security_session_idle"), hours: t("security_session_lifetime") }} />
      {at.saved && <p className="form-ok" role="status">{t("saved_ok")}</p>}
      <div className="actions spaced">
        <button type="submit" className="btn-primary" disabled={at.busy} aria-busy={at.busy || undefined}>{t("security_session_save")}</button>
      </div>
    </form>
  );
}

/** 5.x changed the admin name in its security settings; here it takes the current password and, like a password
 * change, signs everyone else out. */
function Username({ view, onChanged }: { view: SecurityView; onChanged: () => void }) {
  const [name, setName] = useState(view.username);
  const [password, setPassword] = useState("");
  const [error, setError] = useState<ApiError | null>(null);
  const [done, setDone] = useState(false);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    const env = await call("auth.username", { username: name, current_password: password });
    setBusy(false);
    setPassword("");
    if (env.ok && env.data) {
      setCsrfToken(env.data.csrf_token);
      setError(null);
      setDone(true);
      onChanged();
    } else {
      setDone(false);
      setError(env.error);
    }
  }

  return (
    <form className="card" onSubmit={submit} data-role="username-change">
      <h2>{t("security_account_title")}</h2>
      <label className="block">
        {t("login_username")}
        <input name="username" aria-invalid={error?.field === "username" || undefined} autoComplete="username" value={name} maxLength={256}
               onChange={(e) => { setName(e.target.value); setDone(false); }} />
        {error?.field === "username" && <span className="field-error" role="alert">{t(error.message_key, error.params)}</span>}
      </label>
      <label className="block">
        {t("pw_old")}
        <input name="current_password" aria-invalid={error?.field === "current_password" || undefined} type="password" autoComplete="current-password" value={password}
               onChange={(e) => setPassword(e.target.value)} />
        {error?.field === "current_password" && <span className="field-error" role="alert">{t(error.message_key, error.params)}</span>}
      </label>
      <p className="hint">{t("security_username_hint")}</p>
      <p className="hint">{t("security_shared_seen")}</p>
      {error && error.field !== "username" && error.field !== "current_password" && (
        <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>
      )}
      {done && <p className="form-ok" role="status">{t("security_username_changed")}</p>}
      <div className="actions spaced">
        <button type="submit" className="btn-primary"
                disabled={busy || !password || name.trim() === "" || name.trim() === view.username} aria-busy={busy || undefined}>
          {t("security_username_save")}
        </button>
      </div>
    </form>
  );
}

export function Security() {
  const [view, setView] = useState<SecurityView | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [changed, setChanged] = useState(false);
  // a rename or a password change saves the settings too: the forms below take the new revision, nothing typed lost
  const [again, setAgain] = useState(0);

  const load = useCallback(async () => {
    const env = await call("system.security.get");
    if (env.ok && env.data) { setView(env.data); setError(null); }
    else setError(env.error);
  }, []);

  useEffect(() => {
    void load();
  }, [load]);
  const savedElsewhere = () => { notifyMeChanged(); void load(); setAgain((n) => n + 1); };

  return (
    <section className="page stack">
      <div className="page-title"><h1>{t("nav_system_security")}</h1><Purpose>{t("purpose_system_security")}</Purpose></div>
      {error && !view && <Unread error={error} onRetry={() => void load()} role="security-unread" />}
      {!view && !error && <p className="muted">{t("loading")}</p>}
      {view && (
        <>
          <div className="card-pair">
          <Username view={view} onChanged={savedElsewhere} />
          <div>
            <PasswordChange requireOld onEdit={() => setChanged(false)} onChanged={() => { setChanged(true); savedElsewhere(); }} />
            {changed && <p className="form-ok" role="status">{t("security_password_changed")}</p>}
          </div>
          </div>
          <SessionLimits again={again} />
          <AllowedAddresses requesterIp={view.requester_ip} again={again} />
        </>
      )}
    </section>
  );
}

registerNav({ section: "system", path: "/system/security", labelKey: "nav_system_security", order: 60, component: Security });
