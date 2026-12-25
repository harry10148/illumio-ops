import { Link, Navigate } from "react-router-dom";

import { call } from "../../api/client";
import type { ReportSettingsView } from "../../api/generated";
import { FieldError, fieldError } from "../../components/FieldError";
import { t } from "../../i18n";
import { registerNav } from "../../shell/nav";
import { ConflictNote, SaveRow, useSavedForm } from "../../shell/savedForm";
import { RhcSection } from "./RhcSection";

export function ReportSettings({ embedded = false }: { embedded?: boolean }) {
  // retention: set on another page and saved with this one's; in the form so that a change made there meanwhile is kept
  const at = useSavedForm<ReportSettingsView, { url: string; retention: number }>({
    read: () => call("system.reports.get"),
    write: (revision, form) => call("system.reports.update", { revision, gui_external_url: form.url, retention_days: form.retention }),
    toForm: (view) => ({ url: view.gui_external_url, retention: view.retention_days }),
  });
  const { view, form, error } = at;

  return (
    <section className="page stack" data-role="report-settings">
      {embedded ? <h2>{t("nav_system_reports")}</h2> : <h1>{t("nav_system_reports")}</h1>}
      {error && error.field !== "gui_external_url" && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
      {view && form && (
        <form ref={at.ref} className="card form-grid" onSubmit={(e) => { e.preventDefault(); void at.submit(); }}>
          <label className="span-all field-url">
            {t("gui_reports_external_url")}
            <input name="gui_external_url" value={form.url} placeholder="https://illumio-ops.example.com:5443" inputMode="url"
              autoCapitalize="none" spellCheck={false} {...fieldError("gui_external_url", error)} onChange={(e) => at.set({ url: e.target.value })} />
            <FieldError name="gui_external_url" error={error} />
            <span className="hint">{t("gui_reports_external_url_hint")}</span>
          </label>
          <p className="hint span-all" data-role="report-retention">
            {t("gui_reports_retention_now", { n: String(view.retention_days) })} <Link to="/system/collection#retention">{t("retention_change")}</Link>
          </p>
          <ConflictNote at={at} labels={{ url: t("gui_reports_external_url") }} value={(_, theirs) => theirs.url} />
          <SaveRow at={at} />
        </form>
      )}
      <RhcSection />
    </section>
  );
}

/** Report settings (retention, the link address, Rule Hit Count) live on a tab of the Reports page. */
function ReportSettingsRedirect() {
  return <Navigate to="/reports?tab=settings" replace />;
}

registerNav({ section: "system", path: "/system/reports", labelKey: "nav_system_reports", order: 90,
              component: ReportSettingsRedirect, hidden: true });
