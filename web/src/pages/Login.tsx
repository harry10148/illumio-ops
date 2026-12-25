import { type FormEvent, useState } from "react";

import { type ApiError, call, setCsrfToken } from "../api/client";
import type { LoginResult } from "../api/generated";
import { t, useLang } from "../i18n";

// Said when the session ended by itself, or nobody answered; "please sign in" is what the page is anyway.
const ENDED = new Set(["err_session_idle", "err_session_lifetime", "err_network", "err_http_error"]);

interface Props {
  why?: string;
  /** Something not saved yet waits on the page behind this one. */
  kept?: boolean;
  onSignedIn: (result: LoginResult) => void;
}

export function Login({ why, kept, onSignedIn }: Props) {
  const lang = useLang();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    const env = await call("auth.login", { username, password, language: lang });
    setBusy(false);
    if (env.ok && env.data) {
      setCsrfToken(env.data.csrf_token);
      onSignedIn(env.data);
    } else {
      setError(env.error);
      setPassword("");
    }
  }

  return (
    <main className="center-page">
      <form className="card auth-card" onSubmit={submit}>
        <div className="brand">{t("app_name")}</div>
        <h1>{t("login_title")}</h1>
        {why && ENDED.has(why) && !error && <p role="status" data-role="session-ended">{t(why, { status: "" })}</p>}
        {kept && <p className="notice" data-role="session-kept">{t("login_kept")}</p>}
        <label>
          {t("login_username")}
          {/* a phone writes the first letter large by itself, and the name is then another one */}
          <input autoComplete="username" autoCapitalize="none" autoCorrect="off" spellCheck={false} autoFocus
                 value={username} onChange={(e) => setUsername(e.target.value)} required />
        </label>
        <label>
          {t("login_password")}
          <input
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
          />
        </label>
        {error && (
          <p className="form-error" role="alert">
            {t(error.message_key, error.params)}
          </p>
        )}
        <button type="submit" className="btn-primary" disabled={busy} aria-busy={busy || undefined}>
          {t("login_submit")}
        </button>
      </form>
    </main>
  );
}
