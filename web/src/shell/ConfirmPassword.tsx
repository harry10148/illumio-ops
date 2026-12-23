// The password asked for again, over whatever page is open: an operation that changes what the PCE enforces, who gets
// in or where records go, more than ten minutes after it was last typed (web/stepup.py). The operation then goes on.
import { type FormEvent, useEffect, useRef, useState } from "react";

import { type ApiError, call, onPasswordNeeded } from "../api/client";
import { t } from "../i18n";

export function ConfirmPassword({ username }: { username: string }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const answer = useRef<((ok: boolean) => void) | null>(null);
  const [password, setPassword] = useState("");
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);

  function finish(ok: boolean) {
    answer.current?.(ok);
    answer.current = null;
    setPassword("");
    setError(null);
    dialog.current?.close();
  }

  useEffect(() => {
    onPasswordNeeded(() => new Promise<boolean>((resolve) => {
      answer.current = resolve;
      dialog.current?.showModal();
    }));
    return () => {
      onPasswordNeeded(null);
      answer.current?.(false);
      answer.current = null;
    };
  }, []);

  async function submit(e: FormEvent) {
    e.preventDefault();
    e.stopPropagation();
    setBusy(true);
    const env = await call("auth.confirm", { password });
    setBusy(false);
    if (env.ok) {
      finish(true);
    } else {
      setPassword("");
      setError(env.error);
    }
  }

  return (
    <dialog ref={dialog} className="confirm-password" aria-labelledby="confirm-password-title" data-role="confirm-password"
            onCancel={(e) => { e.preventDefault(); finish(false); }}>
      <form className="auth-card" onSubmit={submit}>
        <h2 id="confirm-password-title">{t("confirm_password_title")}</h2>
        <p>{t("confirm_password_why")}</p>
        <input type="text" name="username" autoComplete="username" value={username} readOnly hidden />
        <label>
          {t("login_password")}
          <input type="password" name="password" autoComplete="current-password" autoFocus required maxLength={1024}
                 value={password} onChange={(e) => setPassword(e.target.value)} aria-invalid={error ? true : undefined} />
        </label>
        {error && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
        <div className="actions">
          <button type="submit" className="btn-primary" disabled={busy} aria-busy={busy || undefined}>{t("confirm_password_go")}</button>
          <button type="button" className="btn-quiet" onClick={() => finish(false)}>{t("btn_cancel")}</button>
        </div>
      </form>
    </dialog>
  );
}
