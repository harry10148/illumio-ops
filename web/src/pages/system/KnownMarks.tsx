import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { type ApiError, call } from "../../api/client";
import type { KnownView } from "../../api/generated";
import { Confirm } from "../../components/Confirm";
import { formatTime } from "../../components/ProbeResults";
import { t, useLang } from "../../i18n";
import { announce } from "../../shell/announce";
import { useAct } from "../../shell/requests";

/** Detections marked known from an alert (spec §6.5.8): still recorded, grouped instead of sent. Each says the host by
 * its name (never its href), which detection it covers and the alert it was set from. */
export function KnownMarks() {
  const lang = useLang();
  const [items, setItems] = useState<KnownView[] | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [confirming, setConfirming] = useState<number | null>(null);
  const [running, act] = useAct();  // a second press while the first is on its way sends nothing
  useEffect(() => {
    void call("system.lateral.known").then((env) => {
      if (env.ok && env.data) setItems(env.data.items);
      else setError(env.error);
    });
  }, []);
  const remove = (m: KnownView) => act(async () => {
    const env = await call("system.lateral.known_delete", undefined, { mark_id: String(m.id) });
    if (env.ok && env.data) {
      setItems(env.data.items); setConfirming(null);
      announce(t("lateral_known_removed_named", { detector: m.detector_name, subject: m.subject_name }));
    } else setError(env.error);
  });
  return (
    <div className="card stack" data-role="known-detections">
      <h2>{t("lateral_known_title")}</h2>
      <p className="hint">{t("lateral_known_hint")}</p>
      {error && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
      {items === null && !error && <p className="muted" data-role="known-loading">{t("loading")}</p>}
      {items !== null && items.length === 0 && <p className="muted">{t("lateral_known_none")}</p>}
      {items !== null && items.length > 0 && (
        <ul className="stack">
          {items.map((m) => (
            <li key={m.id} data-known={m.id}>
              <strong>{m.detector_name}</strong>{" "}
              {m.fingerprint ? (m.what ?? m.subject_name) : t("lateral_known_scope_all", { subject: m.subject_name })}
              <p>{m.reason}</p>
              <p className="hint">
                {t("alert_note_by", { who: m.created_by, at: formatTime(m.created_at, lang) })}
                {m.alert_id !== null && <>{" "}<Link to={`/alerts/${m.alert_id}`} data-role="known-alert">{t("lateral_known_from_alert", { id: String(m.alert_id) })}</Link></>}
              </p>
              {confirming === m.id
                ? <Confirm text={t("lateral_known_remove_confirm_named", { detector: m.detector_name, subject: m.subject_name })}
                           action={t("lateral_known_remove")} busy={running} role="known-delete-confirm"
                           onConfirm={() => void remove(m)} onCancel={() => setConfirming(null)} />
                : <button type="button" className="btn-text" data-role="known-delete"
                          aria-label={t("lateral_known_remove_named", { detector: m.detector_name, subject: m.subject_name })}
                          onClick={() => setConfirming(m.id)}>{t("lateral_known_remove")}</button>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
