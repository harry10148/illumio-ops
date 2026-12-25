import { type FormEvent, useState } from "react";

import { type ApiError, call, setCsrfToken } from "../api/client";
import { t } from "../i18n";

interface Props {
  requireOld: boolean;
  onChanged: () => void;
  /** Something is typed again: a "changed" said beside the form is about the change before. */
  onEdit?: () => void;
}

const LIMITS = { min: "12", max: "512" };

export function PasswordChange({ requireOld, onChanged, onEdit }: Props) {
  const [oldPassword, setOld] = useState("");
  const [newPassword, setNew] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    const env = await call("auth.password", {
      old_password: requireOld ? oldPassword : null,
      new_password: newPassword,
      confirm_password: confirm,
    });
    setBusy(false);
    if (env.ok && env.data) {
      setCsrfToken(env.data.csrf_token);
      // the passwords typed are not left in the boxes, nor an earlier refusal under them (review C30)
      setOld("");
      setNew("");
      setConfirm("");
      setError(null);
      onChanged();
    } else {
      setError(env.error);
    }
  }

  return (
    <form className="card auth-card" onSubmit={submit}>
      {/* inside the Security page (the old password is asked for) this is a section, not the page */}
      {requireOld ? <h2>{t("pw_change_title")}</h2> : <h1>{t("pw_change_title")}</h1>}
      {!requireOld && <p className="muted">{t("pw_change_intro")}</p>}
      {requireOld && (
        <label>
          {t("pw_old")}
          <input type="password" autoComplete="current-password" value={oldPassword}
                 onChange={(e) => { setOld(e.target.value); onEdit?.(); }} required />
        </label>
      )}
      <label>
        {t("pw_new")}
        <input type="password" autoComplete="new-password" value={newPassword}
               onChange={(e) => { setNew(e.target.value); onEdit?.(); }} required minLength={12} maxLength={512} />
        <span className="hint">{t("pw_rule", LIMITS)}</span>
      </label>
      <label>
        {t("pw_confirm")}
        <input type="password" autoComplete="new-password" value={confirm}
               onChange={(e) => { setConfirm(e.target.value); onEdit?.(); }} required />
      </label>
      {error && (
        <p className="form-error" role="alert">
          {t(error.message_key, error.params)}
        </p>
      )}
      <button type="submit" className="btn-primary" disabled={busy} aria-busy={busy || undefined}>
        {t("pw_submit")}
      </button>
    </form>
  );
}
