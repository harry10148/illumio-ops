import { type FormEvent, useEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";

import { type ApiError, call } from "../../api/client";
import type { DisplayView } from "../../api/generated";
import { Purpose } from "../../components/ui";
import { t } from "../../i18n";
import { useNavigateHere } from "../../shell/here";
import { notifyMeChanged } from "../../shell/Shell";
import { registerNav } from "../../shell/nav";
import { useUnsavedChanges } from "../../shell/unsaved";

// Suggestions only: any value the server accepts can be typed (an IANA name, UTC+N).
const ZONES = ["local", "UTC", "Asia/Taipei", "Asia/Tokyo", "Asia/Seoul", "Asia/Shanghai", "Asia/Hong_Kong",
  "Asia/Singapore", "Asia/Kolkata", "Europe/London", "Europe/Berlin", "America/New_York", "America/Chicago",
  "America/Los_Angeles", "Australia/Sydney"];

export function Display() {
  const [view, setView] = useState<DisplayView | null>(null);
  const [language, setLanguage] = useState<DisplayView["language"]>("en");
  const [timezone, setTimezone] = useState("");
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  // A new language mounts every page again (App): the save it came from is carried by this page's own history entry,
  // so only this page, reached by that save, still says it; read once, then dropped (a reload does not say it again).
  const navigate = useNavigateHere();
  const { state } = useLocation();
  const [saved, setSaved] = useState(Boolean((state as { saved?: boolean } | null)?.saved));
  const formRef = useRef<HTMLFormElement>(null);
  useUnsavedChanges(Boolean(view && (language !== view.language || timezone !== view.timezone)), formRef);

  useEffect(() => {
    if ((window.history.state as { usr?: { saved?: boolean } } | null)?.usr?.saved) navigate("/system/display", { replace: true, state: null });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    void call("system.display.get").then((env) => {
      if (env.ok && env.data) {
        setView(env.data);
        setLanguage(env.data.language);
        setTimezone(env.data.timezone);
      } else setError(env.error);
    });
  }, []);

  async function save(e: FormEvent) {
    e.preventDefault();
    if (!view) return;
    setBusy(true);
    const env = await call("system.display.update", { revision: view.revision, language, timezone: timezone.trim() });
    setBusy(false);
    if (env.ok && env.data) {
      setView(env.data);
      setError(null);
      setSaved(true);
      if (env.data.language !== view.language) navigate("/system/display", { replace: true, state: { saved: true } });
      notifyMeChanged(); // the app reloads the dictionary for the new language
    } else { setError(env.error); setSaved(false); }
  }

  return (
    <section className="page">
      <div className="page-title"><h1>{t("nav_system_display")}</h1><Purpose>{t("purpose_system_display")}</Purpose></div>
      {error && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
      {view && (
        <form ref={formRef} className="card form-grid" onSubmit={save}>
          <label>
            {t("display_language")}
            <select name="language" value={language} onChange={(e) => { setLanguage(e.target.value as DisplayView["language"]); setSaved(false); }}>
              <option value="en">English</option>
              <option value="zh_TW">繁體中文</option>
            </select>
            <span className="hint">{t("display_language_hint")}</span>
          </label>
          <label>
            {t("display_timezone")}
            <input name="timezone" value={timezone} list="timezones" autoComplete="off" spellCheck={false}
                   aria-invalid={error?.field === "timezone"} onChange={(e) => { setTimezone(e.target.value); setSaved(false); }} />
            <datalist id="timezones">
              {ZONES.map((z) => <option key={z} value={z} />)}
            </datalist>
            <span className="hint">{t("display_timezone_hint", { zone: view.server_zone })}</span>
          </label>
          {saved && <p className="form-ok" role="status">{t("saved_ok")}</p>}
          <div className="actions">
            <button type="submit" className="btn-primary" disabled={busy} aria-busy={busy || undefined}>{t("btn_save")}</button>
          </div>
        </form>
      )}
    </section>
  );
}

registerNav({ section: "system", path: "/system/display", labelKey: "nav_system_display", order: 80, component: Display });
