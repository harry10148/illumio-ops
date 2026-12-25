import { useState } from "react";

import { AUTH_REQUIRED_EVENT, type Envelope } from "../../api/client";
import { Purpose } from "../../components/ui";
import { t } from "../../i18n";
import { announce } from "../../shell/announce";
import { registerNav } from "../../shell/nav";

export function Diagnostics() {
  const [keep, setKeep] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [done, setDone] = useState("");  // the name the file was saved under: a download can go by unseen

  async function download() {
    if (busy) return;
    setBusy(true);
    setError("");
    setDone("");
    try {
      const response = await fetch("/system/diagnostics/export" + (keep ? "?keep_names=1" : ""));
      if (!response.ok && response.headers.get("Content-Type")?.startsWith("application/json")) {
        const result: Envelope<null> = await response.json();
        if (response.status === 401) window.dispatchEvent(new CustomEvent(AUTH_REQUIRED_EVENT, { detail: result.error?.message_key }));
        const why = result.error ? t(result.error.message_key, result.error.params) : t("diag_failed");
        setError(why);
        announce(why);
        return;
      }
      if (!response.ok || !response.headers.get("Content-Type")?.startsWith("application/zip")) throw new Error();
      const link = document.createElement("a");
      link.download = response.headers.get("Content-Disposition")?.match(/filename="([^"]+)"/)?.[1] ?? "diagnostics.zip";
      link.href = URL.createObjectURL(await response.blob());
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
      setDone(link.download);
      announce(t("diag_done", { name: link.download }));
    } catch {
      setError(t("diag_failed"));
      announce(t("diag_failed"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="page">
      <div className="page-title"><h1>{t("nav_system_diagnostics")}</h1><Purpose>{t("diag_purpose")}</Purpose></div>
      <div className="card stack" data-role="diagnostics">
        <div>
          <h2>{t("diag_holds_title")}</h2>
          <ul>{["diag_holds_system", "diag_holds_state", "diag_holds_settings", "diag_holds_logs"].map((k) => <li key={k}>{t(k)}</li>)}</ul>
        </div>
        <p>{t("diag_excludes")}</p>
        <p data-role="diag-names">{t(keep ? "diag_kept" : "diag_masked")}</p>
        <label className="check">
          <input type="checkbox" name="keep_names" checked={keep} disabled={busy} onChange={(e) => setKeep(e.target.checked)} />
          <span>{t("diag_keep")} <span className="hint">{t("diag_private")}</span></span>
        </label>
        {error && <p className="form-error" role="alert">{error}</p>}
        {done && <p className="form-ok" role="status">{t("diag_done", { name: done })}</p>}
        <div className="actions">
          <button className="btn-primary" type="button" disabled={busy} aria-busy={busy || undefined} onClick={() => void download()}>
            {t(busy ? "diag_busy" : "diag_download")}
          </button>
        </div>
      </div>
    </section>
  );
}

registerNav({ section: "system", path: "/system/diagnostics", labelKey: "nav_system_diagnostics", order: 75, state: true, component: Diagnostics });
