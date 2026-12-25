// The SIEM DLQ (P7): what a destination would not take, the line as it was formatted. Resend sends the stored line
// to the destination as it is set up now; purge removes it (selected, all, or older than some days); export downloads
// every line (or those whose error contains a text) as JSON lines; "Show" opens one line in full.
//
// The destination, the error text and the page are in the address (a link back, Back, a reload keep them). What is
// confirmed is what is done: the confirmation keeps the conditions and the count it showed, sends them, and the server
// refuses when another number matches by then (review A05); a selection is of the page it was made on (A06).
import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { type ApiError, call } from "../../api/client";
import type { DlqDetail, DlqPage, SiemSettingsView } from "../../api/generated";
import { Confirm } from "../../components/Confirm";
import { NumberInput } from "../../components/NumberInput";
import { formatTime } from "../../components/ProbeResults";
import { Purpose } from "../../components/ui";
import { t, useLang } from "../../i18n";
import { announce } from "../../shell/announce";
import { focusSoon } from "../../shell/focus";
import { useBackForward, useSearchParamsHere } from "../../shell/here";
import { registerNav } from "../../shell/nav";
import { useAct, useLatest } from "../../shell/requests";

const PAGE = 50;
const SOURCE_KEYS: Record<string, string> = {
  audit: "siem_cursor_audit", alerts: "siem_cursor_alerts", detections: "siem_cursor_detections", detection_updates: "siem_cursor_detection_updates",
  new_connections: "siem_cursor_new_connections", operations: "siem_cursor_operations",
};

type Kind = "resend" | "resend_all" | "purge" | "purge_all" | "purge_older";
/** What a confirmation was asked about: sent as it was, whatever the page shows by the time it is answered. */
interface Asked { kind: Kind; dest: string; error: string; count: number; ids: number[]; days: number }

export function Dlq() {
  const lang = useLang();
  const [params, setParams] = useSearchParamsHere();
  const dest = params.get("destination") ?? "";
  const filter = (params.get("error") ?? "").trim();
  const pageNo = Math.max(1, Number(params.get("page") ?? 1) || 1);
  const offset = (pageNo - 1) * PAGE;
  const key = JSON.stringify([dest, filter, offset]);
  const [typed, setTyped] = useState(filter);
  const [settings, setSettings] = useState<SiemSettingsView | null>(null);
  const [page, setPage] = useState<DlqPage | null>(null);
  const [pageFor, setPageFor] = useState<string | null>(null);  // the conditions `page` answers
  const [picked, setPicked] = useState<number[]>([]);
  const [error, setError] = useState<ApiError | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const focusTo = useRef<string | null>(null);
  const [asked, setAsked] = useState<Asked | null>(null);
  const [busy, act] = useAct();
  const [olderDays, setOlderDays] = useState<number | null>(30);
  const [detail, setDetail] = useState<DlqDetail | null>(null);
  const latest = useLatest();
  const latestDetail = useLatest();

  const update = useCallback((changes: Record<string, string | null>) => setParams(() => {
    const next = new URLSearchParams(window.location.search);
    for (const [k, v] of Object.entries({ page: null, ...changes })) {
      if (v === null || v === "") next.delete(k);
      else next.set(k, v);
    }
    return next;
  }, { replace: "error" in changes }), [setParams]);

  // Back or a link changes the error text in the address: the box says it too
  // (not when the address takes what the box sent: what is typed after it stays)
  const sent = useRef<string | null>(null);
  useEffect(() => {
    if (sent.current === filter) { sent.current = null; return; }
    setTyped((was) => (was.trim() === filter ? was : filter));
  }, [filter]);
  useBackForward((p) => { sent.current = null; setTyped(p.get("error") ?? ""); });
  useEffect(() => {
    if (typed.trim() === filter) return;
    const timer = window.setTimeout(() => { sent.current = typed.trim(); update({ error: typed.trim() }); }, 300);
    return () => window.clearTimeout(timer);
  }, [typed, filter, update]);

  const load = useCallback(async () => {
    const mine = latest();
    const env = await call("siem.dlq.list", undefined, undefined,
                           { destination_id: dest, limit: String(PAGE), offset: String(offset), error: filter });
    if (!mine()) return;
    if (env.ok && env.data) {
      const data = env.data;
      // the last page emptied (purged, resent): the last page there still is
      if (data.items.length === 0 && data.total > 0 && offset > 0) { update({ page: String(Math.ceil(data.total / PAGE)) }); return; }
      setPage(data);
      setPageFor(key);
      setError(null);
    } else { setPage(null); setPageFor(null); setError(env.error); }
  }, [dest, offset, filter, key, latest, update]);
  useEffect(() => { void load(); }, [load]);
  // another page or other conditions: a selection and a question about the ones before are not about these
  useEffect(() => { setPicked([]); setAsked(null); }, [key]);
  useEffect(() => {
    void call("siem.settings.get").then((env) => { if (env.ok && env.data) setSettings(env.data); });
  }, []);

  async function show(id: number) {
    const mine = latestDetail();
    const env = await call("siem.dlq.get", undefined, { dead_id: String(id) });
    if (!mine()) return;
    if (env.ok && env.data) { setDetail(env.data); setError(null); focusSoon("[data-role=dlq-detail] h2"); }
    else { setDetail(null); setError(env.error); }
  }

  const current = page && pageFor === key ? page : null;  // what is shown is what the conditions shown found
  const items = current?.items ?? [];
  const shownIds = new Set(items.map((x) => x.id));
  const pickedHere = picked.filter((id) => shownIds.has(id));

  const ask = (kind: Kind) => {
    if (!current) return;
    setDone(null);
    setAsked({ kind, dest, error: filter, count: kind === "purge" || kind === "resend" ? pickedHere.length : current.total,
               ids: pickedHere, days: olderDays ?? 0 });
  };

  const run = (a: Asked) => act(async () => {
    setAsked(null);
    setDetail(null);
    const all = a.kind === "resend_all" || a.kind === "purge_all";
    const body = { ids: a.kind === "resend" || a.kind === "purge" ? a.ids : null, destination_id: a.dest || null,
                   older_than_days: a.kind === "purge_older" ? a.days : null, error: a.error || null,
                   expect_count: all ? a.count : null };
    let said: string | null = null;
    let refused: ApiError | null = null;
    if (a.kind.startsWith("resend")) {
      const env = await call("siem.dlq.resend", body);
      if (env.ok && env.data) {
        said = t("siem_dlq_resent", { sent: String(env.data.sent), failed: String(env.data.failed), changed: String(env.data.changed),
                                      skipped: String(env.data.skipped), remaining: String(env.data.remaining) })
               + (env.data.error ? ` ${t("siem_dlq_last_error", { error: env.data.error })}` : "");
      } else refused = env.error;
    } else {
      const env = await call("siem.dlq.purge", body);
      if (env.ok && env.data) said = t("siem_dlq_purged", { n: String(env.data.deleted) });
      else refused = env.error;
    }
    setPicked([]);
    await load();  // the list as it is now, refused or not (what the refusal counted is in it)
    setDone(said);
    if (refused) setError(refused);
    if (said) announce(said);
    focusTo.current = said ? "[data-role=dlq-done]" : "[data-role=dlq-error]";
  });
  // the message is drawn after the answer's render, which may come after the next frame: focused once it is there
  useEffect(() => {
    if (focusTo.current && document.querySelector(focusTo.current)) { focusSoon(focusTo.current); focusTo.current = null; }
  });

  const exportQuery = new URLSearchParams(Object.entries({ destination_id: dest, error: filter }).filter(([, v]) => v !== "")).toString();
  const exportHref = `/siem/dlq/export${exportQuery ? `?${exportQuery}` : ""}`;
  const total = current?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / PAGE));
  const question = (a: Asked) => (a.kind === "purge_older" ? t("siem_dlq_confirm_purge_older", { days: String(a.days) })
    : t(a.kind === "resend_all" ? "siem_dlq_confirm_resend_all" : a.kind === "purge_all" ? "siem_dlq_confirm_purge_all"
        : a.kind === "resend" ? "siem_dlq_confirm_resend" : "siem_dlq_confirm_purge", { n: String(a.count) }))
      + (a.error ? ` ${t("siem_dlq_confirm_filter", { error: a.error })}` : "");
  const answer = (a: Asked) => a.kind === "resend_all" ? t("siem_dlq_resend_all") : a.kind === "purge_all" ? t("siem_dlq_purge_all")
    : a.kind === "purge_older" ? t("siem_dlq_purge_older", { days: String(a.days) })
    : a.kind === "resend" ? t("siem_dlq_resend", { n: String(a.count) }) : t("siem_dlq_purge", { n: String(a.count) });

  return (
    <section className="page stack">
      <div className="page-title"><h1>{t("siem_dlq_title")}</h1><Purpose>{t("purpose_siem_dlq")}</Purpose></div>
      <p className="hint">{t("siem_dlq_intro")} <Link to="/siem">{t("nav_siem")}</Link></p>
      <div className="row">
        <label>{t("siem_col_destination")}
          <select name="dlq_destination" value={dest} onChange={(e) => update({ destination: e.target.value })}>
            <option value="">{t("siem_dlq_all_destinations")}</option>
            {(settings?.siem.destinations ?? []).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
            {dest && settings && !settings.siem.destinations.some((d) => d.id === dest) && <option value={dest}>{dest}</option>}
          </select>
        </label>
        <label>{t("siem_dlq_filter_error")}
          <input name="dlq_error" type="search" value={typed} maxLength={200} placeholder={t("siem_dlq_filter_error_hint")}
                 onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); update({ error: typed.trim() }); } }}
                 onChange={(e) => setTyped(e.target.value)} />
        </label>
        <a className="btn-quiet" href={exportHref} data-role="dlq-export">{filter ? t("siem_dlq_export_filtered") : t("siem_dlq_export")}</a>
      </div>
      {error && (
        <p className="form-error" role="alert" data-role="dlq-error">
          {t(error.message_key, error.params)}{" "}
          {!current && <button type="button" className="btn-quiet inline-action" onClick={() => void load()}>{t("btn_try_again")}</button>}
        </p>
      )}
      {done && <p className="form-ok" role="status" data-role="dlq-done">{done}</p>}
      {page && pageFor !== key && !error && <p className="hint" role="status" data-role="dlq-updating">{t("siem_dlq_updating")}</p>}
      {current && current.total === 0 && <p className="muted" data-role="dlq-empty">{filter ? t("siem_dlq_none_match") : t("siem_dlq_empty")}</p>}
      {detail && (
        <div className="card stack" data-role="dlq-detail">
          <div className="row">
            <h2>{detail.external_id}</h2>
            <button type="button" className="btn-quiet" onClick={() => setDetail(null)}>{t("q_close")}</button>
          </div>
          <dl className="kv-list">
            <dt>{t("siem_col_destination")}</dt><dd>{detail.destination}</dd>
            <dt>{t("siem_col_source")}</dt><dd>{t(SOURCE_KEYS[detail.source] ?? detail.source)}</dd>
            <dt>{t("siem_dlq_col_when")}</dt><dd>{formatTime(detail.quarantined_at, lang)}</dd>
            {detail.event_time && <><dt>{t("siem_dlq_event_time")}</dt><dd>{formatTime(detail.event_time, lang)}</dd></>}
            <dt>{t("siem_col_error")}</dt><dd className="wrap">{detail.error}</dd>
            <dt>{t("siem_dlq_col_attempts")}</dt><dd>{detail.attempts}</dd>
          </dl>
          <p className="hint">{t("siem_dlq_full_line", { n: detail.payload.length.toLocaleString() })}</p>
          <code className="cmd" data-role="dlq-payload">{detail.payload}</code>
        </div>
      )}
      {current && total > 0 && (
        <>
          <div className="row">
            <button type="button" className="btn-quiet" disabled={busy || pickedHere.length === 0} aria-busy={busy || undefined} onClick={() => ask("resend")} data-role="dlq-resend">{t("siem_dlq_resend", { n: String(pickedHere.length) })}</button>
            <button type="button" className="btn-danger" disabled={busy || pickedHere.length === 0} aria-busy={busy || undefined} onClick={() => ask("purge")} data-role="dlq-purge">{t("siem_dlq_purge", { n: String(pickedHere.length) })}</button>
            <button type="button" className="btn-quiet" disabled={busy} aria-busy={busy || undefined} onClick={() => ask("resend_all")} data-role="dlq-resend-all">{t("siem_dlq_resend_all")}</button>
            <button type="button" className="btn-danger" disabled={busy} aria-busy={busy || undefined} onClick={() => ask("purge_all")} data-role="dlq-purge-all">{t("siem_dlq_purge_all")}</button>
            <label className="row">{t("siem_dlq_older_than")}
              <NumberInput name="dlq_older_days" min={1} max={3650} value={olderDays} onChange={setOlderDays} />
            </label>
            <button type="button" className="btn-danger" disabled={busy || olderDays === null || olderDays < 1 || olderDays > 3650} aria-busy={busy || undefined} onClick={() => ask("purge_older")}
                    data-role="dlq-purge-older">{t("siem_dlq_purge_older", { days: String(olderDays ?? "") })}</button>
          </div>
          {asked && (
            <div className="notice" data-role="dlq-confirm">
              <Confirm text={question(asked)} action={answer(asked)} busy={busy} role="dlq-confirm-row"
                       onConfirm={() => void run(asked)} onCancel={() => setAsked(null)} />
            </div>
          )}
          <div className="table-wrap">
            <table className="table" data-role="dlq-rows" data-narrow="cards">
              <thead><tr><th><input type="checkbox" aria-label={t("siem_dlq_pick_all")} checked={items.length > 0 && pickedHere.length === items.length}
                                    onChange={(e) => setPicked(e.target.checked ? items.map((x) => x.id) : [])} /></th>
                <th>{t("siem_dlq_col_when")}</th><th>{t("siem_col_destination")}</th><th>{t("siem_col_source")}</th>
                <th>{t("siem_dlq_col_record")}</th><th>{t("siem_col_error")}</th><th>{t("siem_dlq_col_attempts")}</th>
                <th>{t("siem_dlq_col_line")}</th></tr></thead>
              <tbody>
                {items.map((x) => (
                  <tr key={x.id} data-id={x.id}>
                    <td data-label={t("siem_dlq_pick")}><input type="checkbox" checked={picked.includes(x.id)} aria-label={x.external_id}
                               onChange={(e) => setPicked(e.target.checked ? [...picked, x.id] : picked.filter((p) => p !== x.id))} /></td>
                    <td className="nowrap" data-label={t("siem_dlq_col_when")}>{formatTime(x.quarantined_at, lang)}</td>
                    <td data-label={t("siem_col_destination")}>{x.destination}</td>
                    <td data-label={t("siem_col_source")}>{t(SOURCE_KEYS[x.source] ?? x.source)}</td>
                    <td className="nowrap" data-label={t("siem_dlq_col_record")}>{x.external_id}{x.event_time ? <div className="hint">{formatTime(x.event_time, lang)}</div> : null}
                      <div><button type="button" className="btn-quiet" onClick={() => void show(x.id)} data-role="dlq-show"
                                   aria-label={t("siem_dlq_show_named", { name: x.external_id })}>{t("siem_dlq_show")}</button></div>
                    </td>
                    <td className="wrap" data-label={t("siem_col_error")}>{x.error}</td>
                    <td className="num" data-label={t("siem_dlq_col_attempts")}>{x.attempts}</td>
                    <td className="wrap" data-label={t("siem_dlq_col_line")}><code>{x.preview}</code>
                      {x.length > x.preview.length && <span className="hint"> {t("siem_dlq_cut", { n: x.length.toLocaleString() })}</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      {current && total > 0 && (
        <div className="row" data-role="dlq-pager">
          <button type="button" className="btn-quiet" disabled={pageNo <= 1} onClick={() => update({ page: String(pageNo - 1) })}>{t("siem_dlq_prev")}</button>
          <span className="hint">{t("siem_dlq_range", { from: String(offset + 1), to: String(offset + items.length), total: String(total) })}</span>
          <button type="button" className="btn-quiet" disabled={pageNo >= pages} onClick={() => update({ page: String(pageNo + 1) })}>{t("siem_dlq_next")}</button>
        </div>
      )}
    </section>
  );
}

registerNav({ section: "settings", path: "/siem/dlq", labelKey: "siem_dlq_title", order: 11, component: Dlq, hidden: true, under: "/siem" });
