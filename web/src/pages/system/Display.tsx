import { type FormEvent, useEffect, useState } from "react";
import { useLocation } from "react-router-dom";

import { call } from "../../api/client";
import type { DisplayView } from "../../api/generated";
import { FieldError, fieldError } from "../../components/FieldError";
import { Purpose } from "../../components/ui";
import { t } from "../../i18n";
import { useNavigateHere } from "../../shell/here";
import { notifyMeChanged } from "../../shell/Shell";
import { registerNav } from "../../shell/nav";
import { ConflictNote, SaveRow, useSavedForm } from "../../shell/savedForm";

// Suggestions only: any value the server accepts can be typed (an IANA name, UTC+N).
const ZONES = ["local", "UTC", "Asia/Taipei", "Asia/Tokyo", "Asia/Seoul", "Asia/Shanghai", "Asia/Hong_Kong",
  "Asia/Singapore", "Asia/Kolkata", "Europe/London", "Europe/Berlin", "America/New_York", "America/Chicago",
  "America/Los_Angeles", "Australia/Sydney"];

const TEXTS = { language: "display_language", timezone: "display_timezone" } as const;

export function Display() {
  // A new language mounts every page again (App): the save it came from is carried by this page's own history entry,
  // so only this page, reached by that save, still says it; read once, then dropped (a reload does not say it again).
  const navigate = useNavigateHere();
  const { state } = useLocation();
  const [carried, setCarried] = useState(Boolean((state as { saved?: boolean } | null)?.saved));
  const at = useSavedForm<DisplayView, { language: DisplayView["language"]; timezone: string }>({
    read: () => call("system.display.get"),
    write: (revision, form) => call("system.display.update", { revision, language: form.language, timezone: form.timezone.trim() }),
    toForm: (view) => ({ language: view.language, timezone: view.timezone }),
  });
  const { view, form, error } = at;

  useEffect(() => {
    if ((window.history.state as { usr?: { saved?: boolean } } | null)?.usr?.saved) navigate("/system/display", { replace: true, state: null });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function save(e: FormEvent) {
    e.preventDefault();
    const before = view?.language;
    const kept = await at.submit();
    if (!kept) return;
    if (kept.language !== before) navigate("/system/display", { replace: true, state: { saved: true } });
    notifyMeChanged(); // the app reloads the dictionary for the new language
  }
  const set = (change: Partial<{ language: DisplayView["language"]; timezone: string }>) => { at.set(change); setCarried(false); };

  return (
    <section className="page">
      <div className="page-title"><h1>{t("nav_system_display")}</h1><Purpose>{t("purpose_system_display")}</Purpose></div>
      {error && error.field !== "timezone" && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
      {view && form && (
        <form ref={at.ref} className="card form-grid" onSubmit={save}>
          <label>
            {t("display_language")}
            <select name="language" value={form.language} onChange={(e) => set({ language: e.target.value as DisplayView["language"] })}>
              <option value="en">English</option>
              <option value="zh_TW">繁體中文</option>
            </select>
            <span className="hint">{t("display_language_hint")}</span>
          </label>
          <label>
            {t("display_timezone")}
            <input name="timezone" value={form.timezone} list="timezones" autoComplete="off" spellCheck={false}
                   {...fieldError("timezone", error)} onChange={(e) => set({ timezone: e.target.value })} />
            <FieldError name="timezone" error={error} />
            <datalist id="timezones">
              {ZONES.map((z) => <option key={z} value={z} />)}
            </datalist>
            <span className="hint">{t("display_timezone_hint", { zone: view.server_zone })}</span>
          </label>
          <ConflictNote at={at} labels={{ language: t(TEXTS.language), timezone: t(TEXTS.timezone) }}
                        value={(key, theirs) => key === "language" ? (theirs.language === "zh_TW" ? "繁體中文" : "English") : theirs.timezone} />
          <SaveRow at={{ busy: at.busy, conflict: at.conflict, saved: at.saved || (carried && !at.dirty) }} />
        </form>
      )}
    </section>
  );
}

registerNav({ section: "system", path: "/system/display", labelKey: "nav_system_display", order: 80, component: Display });
