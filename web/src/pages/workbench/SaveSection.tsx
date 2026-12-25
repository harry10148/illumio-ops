// Save the workbench's analysis segment as a section of a custom report (spec §6.5.3 存成排程報表, P6e): its
// conditions, view and grouping without the period — the report gives the period each time it is made. A save is sent
// once (the server refuses the same section twice as well); what is typed while it is under way stays, and a title or
// name typed and not saved is asked about before the page is left.
import { type FormEvent, useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { type ApiError, call } from "../../api/client";
import type { CustomReport, CustomSectionAdd } from "../../api/generated";
import { t } from "../../i18n";
import { announce } from "../../shell/announce";
import { useAct } from "../../shell/requests";
import { confirmLeave, useUnsavedChanges } from "../../shell/unsaved";
import type { Req } from "./conditions";

const NEW = "new";

export function SaveSection({ req }: { req: Req }) {
  const [open, setOpen] = useState(false);
  const [reports, setReports] = useState<CustomReport[] | null>(null);
  const [target, setTarget] = useState(NEW);
  const [name, setName] = useState("");
  const [title, setTitle] = useState("");
  const [saved, setSaved] = useState<CustomReport | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [listFailed, setListFailed] = useState(false);
  const [busy, act] = useAct();
  const dirty = open && (title.trim() !== "" || (target === NEW && name.trim() !== ""));
  useUnsavedChanges(dirty);

  useEffect(() => {
    if (!open || reports || listFailed) return;
    void call("custom_reports.list").then((env) => {
      if (env.ok && env.data) setReports(env.data.reports);
      else { setError(env.error); setListFailed(true); }
    });
  }, [open, reports, listFailed]);

  const save = (e: FormEvent) => {
    e.preventDefault();
    return act(async () => {
      setError(null);
      const sent = { target, name, title };
      const env = await call("custom_reports.add_section", {
        report_id: sent.target === NEW ? null : Number(sent.target), name: sent.target === NEW ? sent.name : null,
        title: sent.title, request: req as CustomSectionAdd["request"],
      });
      if (env.ok && env.data) {
        const into = env.data;
        setSaved(into);
        setReports(null);
        // what was typed while it was saved stays; a new report is the one the next section goes into
        setTitle((now) => (now === sent.title ? "" : now));
        if (sent.target === NEW) {
          setTarget((now) => (now === NEW ? String(into.id) : now));
          setName((now) => (now === sent.name ? "" : now));
        }
        announce(t("cust_saved", { name: into.name, n: String(into.sections.length) }));
      } else setError(env.error);
    });
  };

  if (!open) {
    return (
      <button type="button" className="btn-quiet" data-role="save-section" onClick={() => { setOpen(true); setSaved(null); }}>
        {t("cust_save_section")}
      </button>
    );
  }
  return (
    <form className="card stack" data-role="save-section-form" onSubmit={(e) => void save(e)}>
      <p className="hint">{t("cust_save_hint")}</p>
      <div className="row">
        <label>
          {t("cust_into")}
          <select name="custom-target" value={target} onChange={(e) => setTarget(e.target.value)}>
            <option value={NEW}>{t("cust_new_report")}</option>
            {(reports ?? []).map((r) => <option key={r.id} value={String(r.id)}>{r.name}</option>)}
          </select>
        </label>
        {target === NEW && (
          <label>
            {t("cust_name")}
            <input name="custom-name" value={name} maxLength={120} required onChange={(e) => setName(e.target.value)} />
          </label>
        )}
        <label>
          {t("cust_section_title")}
          <input name="section-title" value={title} maxLength={120} required onChange={(e) => setTitle(e.target.value)} />
        </label>
      </div>
      {error && (
        <p className="form-error" role="alert" data-role="save-section-error">
          {listFailed && <>{t("cust_list_failed")} </>}{t(error.message_key, error.params)}
          {listFailed && <> <button type="button" className="btn-quiet" onClick={() => { setError(null); setListFailed(false); }}>{t("btn_try_again")}</button></>}
        </p>
      )}
      {saved && (
        <p className="hint" data-role="save-section-done">
          {t("cust_saved", { name: saved.name, n: String(saved.sections.length) })} <Link to="/reports">{t("nav_reports")}</Link>
        </p>
      )}
      <div className="row">
        <button type="submit" className="btn-primary" disabled={busy} aria-busy={busy || undefined}>{t("cust_save")}</button>
        <button type="button" className="btn-quiet" onClick={() => {
          if (dirty && !confirmLeave()) return;
          setOpen(false);
          setTitle("");
          setName("");
        }}>{t("q_close")}</button>
      </div>
    </form>
  );
}
