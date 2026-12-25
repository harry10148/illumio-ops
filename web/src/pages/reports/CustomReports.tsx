// Custom reports (spec §6.5.5, P6e): reports made of sections saved from the workbench — each listed with its
// sections, made now, renamed, sections removed or reopened in the workbench; a report a schedule still makes is not deleted.
// A section is removed or reopened with the report's version the page shows: a second click, or a report another
// administrator changed in the meantime, is refused and said, never acted on the section that moved into its place.
import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";

import { type ApiError, call } from "../../api/client";
import type { CustomReport } from "../../api/generated";
import { Confirm } from "../../components/Confirm";
import { t } from "../../i18n";
import { announce } from "../../shell/announce";
import { focusSoon } from "../../shell/focus";
import { useNavigateHere } from "../../shell/here";
import { useAct, useLatest } from "../../shell/requests";
import { useFocusWhenDone } from "./common";

const VIEW_KEYS: Record<string, string> = { detail: "cust_view_detail", ranking: "cust_view_ranking" };
const MODE_KEYS: Record<string, string> = { flows: "cust_mode_flows", events: "cust_mode_events" };

/** The generate form of one custom report; onDirty: whether something is typed in it that closing it would drop. */
export type GenerateCustom = (customId: number, done: () => void, readsFlows: boolean, onDirty: (dirty: boolean) => void) => ReactNode;

function One({ rep, reload, generate }: {
  rep: CustomReport; reload: () => Promise<void>; generate: GenerateCustom;
}) {
  const navigate = useNavigateHere();
  const location = useLocation();
  const box = useRef<HTMLDivElement>(null);
  const [renaming, setRenaming] = useState(false);
  const [name, setName] = useState(rep.name);
  const [making, setMaking] = useState(false);
  const formDirty = useRef(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [removing, setRemoving] = useState<number | null>(null);  // the section whose removal is being asked
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, act] = useAct();
  const focusAfter = useFocusWhenDone(busy);
  // what was asked about is no longer what the list shows: the question goes, it is asked again on the new list
  useEffect(() => { setRemoving(null); }, [rep.version]);

  const focusIn = (selector: string) => focusSoon(() => box.current?.querySelector<HTMLElement>(selector));
  /** A refusal because the report changed: the list is read again, and the reason stays in sight. */
  const refused = async (err: ApiError | null) => {
    setError(err);
    if (err?.code === "stale_version" || err?.code === "not_found") await reload();
    focusIn("[data-role=custom-name]");
  };

  const remove = (index: number) => act(async () => {
    const title = rep.sections[index]?.title ?? "";
    const env = await call("custom_reports.remove_section", { version: rep.version },
      { report_id: String(rep.id), index: String(index) });
    setRemoving(null);
    if (!env.ok) { await refused(env.error); return; }
    setError(null);
    await reload();
    announce(t("cust_section_removed", { title, name: rep.name }));
    // the section that took its place, else the one before it
    focusAfter(() => {
      const left = box.current?.querySelectorAll<HTMLElement>("[data-role=custom-section-remove]");
      return left?.[Math.min(index, left.length - 1)] ?? box.current?.querySelector<HTMLElement>("[data-role=custom-name]");
    });
  });

  const open = (index: number) => act(async () => {
    const env = await call("custom_reports.section_request", undefined, { report_id: String(rep.id), index: String(index) },
      { version: rep.version });
    if (!env.ok || !env.data) { await refused(env.error); return; }
    navigate(`/investigate?${new URLSearchParams({ q: JSON.stringify(env.data.request) }).toString()}`,
      { state: { from: location.pathname + location.search } });
  });

  const rename = () => act(async () => {
    const env = await call("custom_reports.rename", { name }, { report_id: String(rep.id) });
    if (!env.ok) { await refused(env.error); return; }
    setError(null);
    setRenaming(false);
    await reload();
    announce(t("cust_renamed", { name }));
    focusAfter(() => box.current?.querySelector<HTMLElement>("[data-role=custom-rename]"));
  });

  const removeReport = () => act(async () => {
    const env = await call("custom_reports.delete", undefined, { report_id: String(rep.id) });
    setConfirmDelete(false);
    if (!env.ok) { await refused(env.error); return; }
    announce(t("cust_deleted", { name: rep.name }));
    const list = box.current?.closest("[data-role=custom-reports]");
    await reload();
    focusSoon(() => list?.querySelector<HTMLElement>("[data-role=custom-name]") ?? list?.closest<HTMLElement>(".rpt-card")
      ?.querySelector<HTMLElement>("strong"));
  });

  const scheduled = rep.schedules.length > 0 ? ` ${t("cust_remove_section_scheduled", { names: rep.schedules.join("、") })}` : "";
  return (
    <div className="stack cust-report" data-role="custom-report" data-custom-id={rep.id} ref={box}>
      <div className="row spaced">
        {renaming ? (
          <form className="row" onSubmit={(e) => { e.preventDefault(); void rename(); }}>
            <input name="custom-name" aria-label={t("cust_rename_of", { name: rep.name })} value={name} maxLength={120}
                   onChange={(e) => setName(e.target.value)} />
            <button type="submit" className="btn-quiet" disabled={busy} aria-busy={busy || undefined}>{t("cust_save")}</button>
          </form>
        ) : <strong data-role="custom-name">{rep.name}</strong>}
        <div className="row">
          <button type="button" className="btn-quiet" data-role="custom-rename" aria-label={t("cust_rename_of", { name: rep.name })}
                  onClick={() => { setName(rep.name); setRenaming(!renaming); }}>{t("cust_rename")}</button>
          {confirmDelete ? (
            <Confirm role="custom-delete-confirm" text={t("cust_delete_confirm", { name: rep.name })} action={t("cust_delete_report")}
                     busy={busy} onConfirm={() => void removeReport()}
                     onCancel={() => { setConfirmDelete(false); focusIn("[data-role=custom-delete]"); }} />
          ) : <button type="button" className="btn-danger" data-role="custom-delete" aria-label={t("cust_delete_of", { name: rep.name })}
                      onClick={() => setConfirmDelete(true)}>
            {t("cust_delete")}
          </button>}
          <button type="button" className="btn-quiet" data-role="custom-generate-open" aria-expanded={making}
            aria-label={t("cust_generate_of", { name: rep.name })}
            onClick={() => {
              if (making && formDirty.current && !window.confirm(t("unsaved_leave_confirm"))) return;
              formDirty.current = false;
              setMaking(!making);
            }}>
            {t("gui_reports_generate_open")}
          </button>
        </div>
      </div>
      {rep.schedules.length > 0 && <p className="hint">{t("cust_scheduled", { names: rep.schedules.join("、") })}</p>}
      <ol className="cust-sections" data-role="custom-sections">
        {rep.sections.map((s, i) => (
          <li key={`${rep.version}|${i}`} data-role="custom-section">
            {s.title} <span className="hint">（{t(MODE_KEYS[s.segment.mode] ?? s.segment.mode)}・{t(VIEW_KEYS[s.segment.view] ?? s.segment.view)}）</span>{" "}
            <button type="button" className="btn-quiet" data-role="custom-section-open" title={t("cust_open_section_hint")}
              aria-label={t("cust_open_section_of", { title: s.title })} disabled={busy} onClick={() => void open(i)}>
              {t("cust_open_section")}
            </button>{" "}
            {rep.sections.length > 1 && (removing === i ? (
              <Confirm role="custom-section-remove-confirm" busy={busy}
                text={t("cust_remove_section_confirm", { title: s.title, name: rep.name }) + scheduled}
                action={t("cust_remove_section")} onConfirm={() => void remove(i)}
                onCancel={() => { setRemoving(null); focusSoon(() => box.current?.querySelectorAll("[data-role=custom-section]")[i]
                  ?.querySelector<HTMLElement>("[data-role=custom-section-remove]")); }} />
            ) : (
              <button type="button" className="btn-text" data-role="custom-section-remove" disabled={busy}
                aria-label={t("cust_remove_section_of", { title: s.title })} onClick={() => setRemoving(i)}>
                {t("cust_remove_section")}
              </button>
            ))}
          </li>
        ))}
      </ol>
      {error && <p className="form-error" role="alert" data-role="custom-error">{t(error.message_key, error.params)}</p>}
      {making && generate(rep.id, () => { formDirty.current = false; void reload(); }, rep.sections.some((s) => s.segment.mode === "flows"),
        (dirty) => { formDirty.current = dirty; })}
    </div>
  );
}

export function CustomReports({ generate }: { generate: GenerateCustom }) {
  const [reports, setReports] = useState<CustomReport[] | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const begin = useLatest();
  const load = useCallback(async () => {
    const latest = begin();
    const env = await call("custom_reports.list");
    if (!latest()) return;
    if (env.ok && env.data) {
      setReports(env.data.reports);
      setError(null);
    } else setError(env.error);
  }, [begin]);
  useEffect(() => { void load(); }, [load]);

  // a list that could not be read is said, never drawn as no reports
  const failed = error && (
    <p className="form-error" role="alert" data-role="custom-list-error">
      {t("cust_list_failed")} {t(error.message_key, error.params)}{" "}
      <button type="button" className="btn-quiet" onClick={() => void load()}>{t("btn_try_again")}</button>
    </p>
  );
  if (!reports) return failed || <p className="muted">{t("loading")}</p>;
  return (
    <div className="stack" data-role="custom-reports">
      {failed}
      {reports.length === 0 && (
        <p className="muted" data-role="custom-none">{t("cust_none")} <Link to="/investigate">{t("nav_workbench")}</Link></p>
      )}
      {reports.map((r) => <One key={r.id} rep={r} reload={load} generate={generate} />)}
    </div>
  );
}
