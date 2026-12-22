import { type FormEvent, useEffect, useRef, useState } from "react";
import { Link, Navigate } from "react-router-dom";

import { type ApiError, call } from "../../api/client";
import type { ReportSettingsView } from "../../api/generated";
import { t } from "../../i18n";
import { registerNav } from "../../shell/nav";
import { useUnsavedChanges } from "../../shell/unsaved";
import { RhcSection } from "./RhcSection";

export function ReportSettings({ embedded = false }: { embedded?: boolean }) {
  const [view, setView] = useState<ReportSettingsView | null>(null);
  const [url, setUrl] = useState("");
  const [error, setError] = useState<ApiError | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const formRef = useRef<HTMLFormElement>(null);
  useUnsavedChanges(Boolean(view && (url !== view.gui_external_url)), formRef);

  useEffect(() => {
    void call("system.reports.get").then((env) => {
      if (env.ok && env.data) {
        setView(env.data);
        setUrl(env.data.gui_external_url);
      } else setError(env.error);
    });
  }, []);

  async function save(e: FormEvent) {
    e.preventDefault();
    if (!view) return;
    setBusy(true);
    const env = await call("system.reports.update", { revision: view.revision, gui_external_url: url, retention_days: view.retention_days });
    setBusy(false);
    if (env.ok && env.data) {
      setView(env.data);
      setUrl(env.data.gui_external_url);
      setError(null);
      setSaved(true);
    } else {
      setError(env.error);
      setSaved(false);
    }
  }

  return (
    <section className="page stack" data-role="report-settings">
      {embedded ? <h2>{t("nav_system_reports")}</h2> : <h1>{t("nav_system_reports")}</h1>}
      {error && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
      {view && (
        <form ref={formRef} className="card form-grid" onSubmit={save}>
          <label className="span-all field-url">
            {t("gui_reports_external_url")}
            <input name="gui_external_url" value={url} placeholder="https://illumio-ops.example.com:5443"
              onChange={(e) => { setUrl(e.target.value); setSaved(false); }} />
            <span className="hint">{t("gui_reports_external_url_hint")}</span>
          </label>
          <p className="hint span-all" data-role="report-retention">
            {t("gui_reports_retention_now", { n: String(view.retention_days) })} <Link to="/system/collection#retention">{t("retention_change")}</Link>
          </p>
          <div className="actions span-all">
            <button type="submit" className="btn-primary" disabled={busy} aria-busy={busy || undefined}>{t("btn_save")}</button>
            {saved && <span className="form-ok" role="status">{t("saved_ok")}</span>}
          </div>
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
