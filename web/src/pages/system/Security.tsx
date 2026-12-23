import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";

import { type ApiError, call, setCsrfToken } from "../../api/client";
import type { SecurityView } from "../../api/generated";
import { Purpose } from "../../components/ui";
import { t } from "../../i18n";
import { notifyMeChanged } from "../../shell/Shell";
import { registerNav } from "../../shell/nav";
import { useUnsavedChanges } from "../../shell/unsaved";
import { PasswordChange } from "../PasswordChange";

const toList = (text: string) => text.split(/[\s,]+/).map((s) => s.trim()).filter(Boolean);

interface AllowedProps {
  view: SecurityView;
  onSaved: (v: SecurityView) => void;
  onReload: () => void;
}

function AllowedAddresses({ view, onSaved, onReload }: AllowedProps) {
  const [text, setText] = useState(view.allowed_ips.join("\n"));
  const [error, setError] = useState<ApiError | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const formRef = useRef<HTMLFormElement>(null);
  useUnsavedChanges(text !== view.allowed_ips.join("\n"), formRef);

  async function save(confirmLockout: boolean) {
    setBusy(true);
    const env = await call("system.security.update", {
      revision: view.revision, allowed_ips: toList(text), confirm_lockout: confirmLockout,
    });
    setBusy(false);
    if (env.ok && env.data) {
      setError(null);
      setSaved(true);
      setText(env.data.allowed_ips.join("\n"));
      onSaved(env.data);
    } else {
      setSaved(false);
      setError(env.error);
    }
  }

  const submit = (e: FormEvent) => {
    e.preventDefault();
    void save(false);
  };

  return (
    <form ref={formRef} className="card" onSubmit={submit}>
      <h2>{t("security_allowed_title")}</h2>
      <p className="muted">{t("security_allowed_intro")}</p>
      <label className="block">
        {t("security_allowed_label")}
        <textarea name="allowed_ips" rows={6} className="mono" value={text}
                  onChange={(e) => { setText(e.target.value); setSaved(false); }}
                  placeholder={"192.168.1.10\n10.0.0.0/8"} />
        <span className="hint">{t("security_your_address", { ip: view.requester_ip })}</span>
      </label>
      {error && (
        <div className="form-error" role="alert">
          {t(error.message_key, error.params)}
          {error.code === "would_lock_out" && (
            <button type="button" className="btn-quiet inline-action" disabled={busy} aria-busy={busy || undefined} onClick={() => void save(true)}>
              {t("security_save_anyway")}
            </button>
          )}
          {error.code === "stale_revision" && (
            <button type="button" className="btn-quiet inline-action" onClick={onReload}>
              {t("btn_reload")}
            </button>
          )}
        </div>
      )}
      {saved && <p className="form-ok" role="status">{t("saved_ok")}</p>}
      <div className="actions spaced">
        <button type="submit" className="btn-primary" disabled={busy} aria-busy={busy || undefined}>{t("security_save_addresses")}</button>
      </div>
    </form>
  );
}

/** How long a sign-in lasts: unused, and at the longest. */
function SessionLimits({ view, onSaved, onReload }: AllowedProps) {
  const [idle, setIdle] = useState(String(view.idle_timeout_minutes));
  const [hours, setHours] = useState(String(view.lifetime_hours));
  const [error, setError] = useState<ApiError | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const formRef = useRef<HTMLFormElement>(null);
  useUnsavedChanges(idle !== String(view.idle_timeout_minutes) || hours !== String(view.lifetime_hours), formRef);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    const env = await call("system.security.session", {
      revision: view.revision, idle_timeout_minutes: Number(idle), lifetime_hours: Number(hours),
    });
    setBusy(false);
    setSaved(env.ok);
    setError(env.error);
    if (env.ok && env.data) onSaved(env.data);
  }

  return (
    <form ref={formRef} className="card" onSubmit={submit} data-role="session-limits">
      <h2>{t("security_session_title")}</h2>
      <div className="row">
        <label>
          {t("security_session_idle")}
          <input type="number" name="idle_timeout_minutes" min={5} max={480} step={1} required value={idle}
                 onChange={(e) => { setIdle(e.target.value); setSaved(false); }} />
        </label>
        <label>
          {t("security_session_lifetime")}
          <input type="number" name="lifetime_hours" min={1} max={24} step={1} required value={hours}
                 onChange={(e) => { setHours(e.target.value); setSaved(false); }} />
        </label>
      </div>
      <p className="hint">{t("security_session_hint")}</p>
      {error && (
        <div className="form-error" role="alert">
          {t(error.message_key, error.params)}
          {error.code === "stale_revision" && (
            <button type="button" className="btn-quiet inline-action" onClick={onReload}>{t("btn_reload")}</button>
          )}
        </div>
      )}
      {saved && <p className="form-ok" role="status">{t("saved_ok")}</p>}
      <div className="actions spaced">
        <button type="submit" className="btn-primary" disabled={busy} aria-busy={busy || undefined}>{t("security_session_save")}</button>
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

  const load = useCallback(async () => {
    const env = await call("system.security.get");
    if (env.ok && env.data) setView(env.data);
    else setError(env.error);
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <section className="page stack">
      <div className="page-title"><h1>{t("nav_system_security")}</h1><Purpose>{t("purpose_system_security")}</Purpose></div>
      {error && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
      {view && (
        <>
          {/* a rename saves the settings too: reload so the next save is not stale */}
          <div className="card-pair">
          <Username view={view} onChanged={() => { notifyMeChanged(); void load(); }} />
          <div>
            {/* a password change saves the settings too: reload so the next save is not stale */}
            <PasswordChange requireOld onChanged={() => { setChanged(true); notifyMeChanged(); void load(); }} />
            {changed && <p className="form-ok" role="status">{t("security_password_changed")}</p>}
          </div>
          </div>
          <SessionLimits view={view} onSaved={setView} onReload={() => void load()} />
          <AllowedAddresses view={view} onSaved={setView} onReload={() => void load()} />
        </>
      )}
    </section>
  );
}

registerNav({ section: "system", path: "/system/security", labelKey: "nav_system_security", order: 60, component: Security });
