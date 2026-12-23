import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { type ApiError, call } from "../../api/client";
import type { BulkDeleted, Catalog, CatalogEntry, FlowCondition, ReportItem, ReportPage } from "../../api/generated";
import { formatTime } from "../../components/ProbeResults";
import { EmptyState, PageHead, TabPanel, Tabs, Tag } from "../../components/ui";
import { t, useLang } from "../../i18n";
import { useSearchParamsHere } from "../../shell/here";
import { registerNav } from "../../shell/nav";
import { confirmLeave } from "../../shell/unsaved";
import {
  EMAIL_KEYS,
  lookbackChoices,
  STATUS_KEYS,
  STATUS_TONES,
  TYPE_DESC_KEYS,
  TYPE_KEYS,
  periodText,
  word,
} from "./common";
import { ReportFilter, forgetChoices, namesApp } from "./ReportFilter";
import { CustomReports } from "./CustomReports";
import { Schedules } from "./Schedules";
import { ReportSettings } from "../system/ReportSettings";

const POLL_MS = 5000;
/** The date `days` before a date, both as YYYY-MM-DD. */
function dayBefore(date: string, days: number): string {
  return new Date(Date.parse(`${date}T00:00:00Z`) - days * 86_400_000).toISOString().slice(0, 10);
}

const LONG_SECONDS = 120;  // the last report of a type took at least this long: the generate panel says how long
type Tab = "templates" | "schedules" | "produced" | "settings";

function GenerateForm({ entry, catalog, onDone, customId, readsFlows = true }: {
  entry: CatalogEntry; catalog: Catalog; onDone: () => void; customId?: number;
  /** A custom report of event sections alone reads no traffic, whatever its period. */
  readsFlows?: boolean;
}) {
  const choices = lookbackChoices(entry.max_lookback);
  // A named period: whole days from the first the data reaches (the archive's, when it goes further back) to yesterday.
  const datesOffered = entry.earliest_day != null && (entry.max_lookback == null || entry.max_lookback > 1);
  const [days, setDays] = useState(choices.includes("7") ? "7" : (choices[choices.length - 1] ?? "1"));
  const [from, setFrom] = useState("");
  const [to, setTo] = useState(entry.latest_day);
  const [filter, setFilter] = useState<FlowCondition | null>(null);
  const [filterValid, setFilterValid] = useState(true);
  const [lang, setLang] = useState("");
  // The formats this type makes, all on by default.
  const [formats, setFormats] = useState<CatalogEntry["formats"]>(entry.formats);
  const [email, setEmail] = useState(false);
  const [recipients, setRecipients] = useState("");
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);

  // the first day of the chosen period, as the server counts it back from yesterday
  const start = days === "custom" ? from : dayBefore(entry.latest_day, Number(days) - 1);

  async function submit() {
    setBusy(true);
    const env = await call("reports.generate", {
      report_type: entry.report_type,
      ...(days === "custom" ? { period_from: from, period_to: to } : { lookback_days: Number(days) }),
      filter: entry.accepts_filter ? filter : null,
      lang: lang === "" ? null : (lang as "en" | "zh_TW"),
      formats,
      email,
      recipients: recipients.split(/[\s,;]+/).filter((r) => r !== ""),
      custom_id: customId ?? null,
    });
    setBusy(false);
    if (env.ok) {
      setError(null);
      onDone();
    } else setError(env.error);
  }

  return (
    <div className="stack" data-role="generate-form">
      <div className="row">
        <label>
          {t("gui_reports_lookback")}
          <select name="lookback_days" value={days} onChange={(e) => setDays(e.target.value)}>
            {choices.map((d) => <option key={d} value={d}>{t("gui_reports_days", { n: d })}</option>)}
            {datesOffered && <option value="custom">{t("gui_reports_custom_period")}</option>}
          </select>
        </label>
        {days === "custom" && (
          <>
            <label>
              {t("gui_reports_period_from")}
              <input type="date" name="period_from" value={from} min={entry.earliest_day ?? undefined}
                     max={to || entry.latest_day} onChange={(e) => setFrom(e.target.value)} />
            </label>
            <label>
              {t("gui_reports_period_to")}
              <input type="date" name="period_to" value={to} min={from || entry.earliest_day || undefined}
                     max={entry.latest_day} onChange={(e) => setTo(e.target.value)} />
            </label>
          </>
        )}
        <label>
          {t("gui_reports_language")}
          <select name="lang" value={lang} onChange={(e) => setLang(e.target.value)}>
            <option value="">{t("gui_reports_language_display")}</option>
            <option value="zh_TW">{t("gui_reports_language_zh")}</option>
            <option value="en">{t("gui_reports_language_en")}</option>
          </select>
        </label>
        {entry.formats.map((f) => (
          <label key={f}>
            <input type="checkbox" name={f} checked={formats.includes(f)}
              onChange={(e) => setFormats(e.target.checked ? entry.formats.filter((x) => x === f || formats.includes(x))
                : formats.filter((x) => x !== f))} /> {f.toUpperCase()}
          </label>
        ))}
      </div>
      {/* a report that took minutes the last time says so before it is asked for again */}
      {entry.last_seconds != null && entry.last_days != null && entry.last_seconds >= LONG_SECONDS && (
        <p className="hint" data-role="last-took">
          {t("gui_reports_last_took", { days: String(entry.last_days), minutes: String(Math.round(entry.last_seconds / 60)) })}
        </p>
      )}
      {readsFlows && entry.local_from != null && start !== "" && start < entry.local_from && (
        <p className="hint" data-role="pulls-period">{t("gui_reports_period_pulled", { first: entry.local_from })}</p>
      )}
      <div className="row">
        <label>
          <input type="checkbox" name="email" checked={email} disabled={!catalog.smtp_enabled}
            onChange={(e) => setEmail(e.target.checked)} /> {t("gui_reports_email")}
        </label>
        {!catalog.smtp_enabled && (
          <span className="hint">{t("gui_reports_email_needs_smtp")} <Link to="/system/channels">{t("gui_reports_channels_link")}</Link></span>
        )}
        {email && (
          <label>
            {t("gui_reports_recipients")}
            <input name="recipients" value={recipients} placeholder={t("gui_reports_recipients_hint")}
              onChange={(e) => setRecipients(e.target.value)} />
          </label>
        )}
      </div>
      {days === "custom" && (
        <p className="hint" data-role="period-hint">
          {t("gui_reports_period_hint", { first: entry.earliest_day ?? "", last: entry.latest_day })}
        </p>
      )}
      {entry.accepts_filter && (
        <ReportFilter value={filter} onChange={setFilter} requireApp={entry.requires_app} onValid={setFilterValid} />
      )}
      {error && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
      <div className="actions">
        <button type="button" className="btn-primary"
          disabled={busy || formats.length === 0 || !filterValid || (entry.requires_app && !namesApp(filter))
            || (days === "custom" && (from === "" || to === ""))} aria-busy={busy || undefined} onClick={() => void submit()}>
          {t("gui_reports_generate")}
        </button>
      </div>
    </div>
  );
}

const UI_GROUP_KEYS: Record<string, string> = {
  assessment: "rpt_group_assessment", traffic: "rpt_group_traffic", policy: "rpt_group_policy",
  operations: "rpt_group_operations",
};
const TIERS = ["common", "topic"] as const;
const TIER_KEYS: Record<string, string> = { common: "rpt_tier_common", topic: "rpt_tier_topic" };
// The common templates in the order they are read (UI redesign spec §9.1); a test compares this with views.COMMON.
const COMMON_ORDER = ["weekly_overview", "security_risk", "ven_status", "new_connections", "audit"];
function tierEntries(catalog: Catalog, tier: string): CatalogEntry[] {
  const found = catalog.entries.filter((e) => e.tier === tier);
  if (tier !== "common") return found;
  const place = (e: CatalogEntry) => {
    const i = COMMON_ORDER.indexOf(e.report_type);
    return i < 0 ? COMMON_ORDER.length : i;
  };
  return [...found].sort((x, y) => place(x) - place(y));
}

// A period breaks between its two dates, and only when the row has no room: unbroken, it pushed the delete button
// out of the list's frame at 760 px (6.20.1)
function periodLines(start: string, end: string, lang: string) {
  const [from, to] = periodText(start, end, lang).split(" – ");
  if (to === undefined) return from;
  return <><span className="nowrap">{from} –</span>{" "}<span className="nowrap">{to}</span></>;
}

function retiredLabel(type: string, retired: Catalog["retired"]): string | null {
  const old = retired.find((item) => item.report_type === type);
  if (!old) return null;
  return old.merged_into
    ? t("gui_reports_retired_merged", { title: word(TYPE_KEYS, old.merged_into) })
    : t("gui_reports_retired_stopped");
}

/** Templates in two parts — the common ones, then the ones by topic — each a grid of cards. A card names its kind
 * (assessment, traffic, policy, operations) in a small tag, notes when making it queries the PCE, and shows how
 * many schedules make it and how many copies are kept. */
function CatalogView({ catalog, onGenerated }: { catalog: Catalog; onGenerated: () => void }) {
  const [open, setOpen] = useState<string | null>(null);
  return (
    <div className="rpt-tiers" data-role="report-catalog">
      {TIERS.filter((tier) => catalog.entries.some((e) => e.tier === tier)).map((tier) => (
        <section key={tier} className="rpt-tier" data-tier={tier}>
          <h2>{word(TIER_KEYS, tier)}</h2>
          <TierGrid entries={tierEntries(catalog, tier)} catalog={catalog} open={open} setOpen={setOpen}
                    onGenerated={onGenerated} />
        </section>
      ))}
    </div>
  );
}

/** One tier's cards. The settings to make a report open in a panel as wide as the page, after the last card of the
 * clicked card's row: inside a 260px card the filter's fields pushed past it onto the next card (6.15.1 on .106). */
function TierGrid({ entries, catalog, open, setOpen, onGenerated }: {
  entries: CatalogEntry[]; catalog: Catalog; open: string | null; setOpen: (v: string | null) => void;
  onGenerated: () => void;
}) {
  const grid = useRef<HTMLDivElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const [cols, setCols] = useState(1);
  useEffect(() => {
    const el = grid.current;
    if (!el) return;
    const measure = () => setCols(Math.max(1, getComputedStyle(el).gridTemplateColumns.split(" ").filter(Boolean).length));
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  const openIndex = entries.findIndex((e) => e.report_type === open);
  const openEntry = openIndex >= 0 ? entries[openIndex] : undefined;
  const after = openIndex < 0 ? -1 : Math.min(entries.length - 1, Math.floor(openIndex / cols) * cols + cols - 1);
  useEffect(() => {
    if (openEntry) panel.current?.scrollIntoView({ block: "nearest", behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  }, [openEntry]);
  return (
    <div className="rpt-grid" ref={grid}>
      {entries.map((e, i) => (
        <Fragment key={e.report_type}>
          <div className="card stack rpt-card" data-report-type={e.report_type} data-available={String(e.available)}
               data-open={open === e.report_type ? "true" : undefined}>
            <div>
              <div className="rpt-card-head">
                <strong>{word(TYPE_KEYS, e.report_type)}</strong>
                <span data-role="rpt-group"><Tag tone="muted">{word(UI_GROUP_KEYS, e.ui_group)}</Tag></span>
              </div>
              <div className="hint">{word(TYPE_DESC_KEYS, e.report_type)}</div>
            </div>
            <div className="row">
              {e.mode === "on_demand" &&
                // a note, not a state tag: it may wrap (on CI's fonts it is wider than a card at 1440)
                <span className="badge" data-tone="muted" title={t("rpt_mode_on_demand_hint")}>● {t("rpt_mode_on_demand")}</span>}
              <span className="hint" data-role="rpt-counts">
                {t("rpt_card_counts", { schedules: String(e.schedules), copies: String(e.copies) })}
              </span>
            </div>
            {!e.available && e.reason_key && (
              <div className="notice" data-role="unavailable">
                {t(e.reason_key)}{" "}
                <Link to="/system/collection">{t("gui_reports_collection_link")}</Link>
              </div>
            )}
            {e.report_type !== "custom" && (
              <div className="row">
                <button type="button" className="btn-quiet" disabled={!e.available} aria-expanded={open === e.report_type}
                  onClick={() => setOpen(open === e.report_type ? null : e.report_type)}>
                  {t("gui_reports_generate_open")}
                </button>
                <Link to={`/reports?tab=schedules&new=${e.report_type}`} className="btn-text">{t("rpt_schedule_link")}</Link>
              </div>
            )}
            {e.report_type === "custom" && (
              <CustomReports generate={(customId, done, readsFlows) => (
                <GenerateForm entry={e} catalog={catalog} customId={customId} readsFlows={readsFlows}
                              onDone={() => { done(); onGenerated(); }} />
              )} />
            )}
          </div>
          {i === after && openEntry && openEntry.report_type !== "custom" && (
            <div className="card stack rpt-generate" data-role="generate-panel" data-for={openEntry.report_type} ref={panel}>
              <div className="rpt-generate-head">
                <h3>{t("gui_reports_generate_title", { name: word(TYPE_KEYS, openEntry.report_type) })}</h3>
                <button type="button" className="btn-text" onClick={() => setOpen(null)}>{t("q_close")}</button>
              </div>
              <GenerateForm key={openEntry.report_type} entry={openEntry} catalog={catalog}
                            onDone={() => { setOpen(null); onGenerated(); }} />
            </div>
          )}
        </Fragment>
      ))}
    </div>
  );
}

function History({ data, highlight, onChanged, retired }: {
  data: ReportPage; highlight: number | null; onChanged: () => void; retired: Catalog["retired"];
}) {
  const lang = useLang();
  const marked = useRef<HTMLTableRowElement | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  // Several reports deleted at once (5.x bulk delete): picked on this page, confirmed, then what happened to each said.
  const [picked, setPicked] = useState<Map<number, string>>(new Map());
  const [confirming, setConfirming] = useState(false);
  const [confirmingOne, setConfirmingOne] = useState<{ id: number; created_at: string } | null>(null);
  const [deletingId, setDeletingId] = useState<number | null>(null);
  const [bulkDeleting, setBulkDeleting] = useState(false);
  const [outcome, setOutcome] = useState<BulkDeleted | null>(null);
  useEffect(() => {
    marked.current?.scrollIntoView({ block: "center" });
  }, [highlight, data]);
  // a report that left the list (deleted, another page) is no longer picked
  useEffect(() => {
    setPicked((now) => new Map([...now].filter(([id, createdAt]) =>
      data.items.some((r) => r.id === id && r.created_at === createdAt && r.status !== "running"))));
    setConfirmingOne((now) => now && data.items.some((r) => r.id === now.id && r.created_at === now.created_at)
      ? now : null);
  }, [data]);

  async function remove(report: { id: number; created_at: string }) {
    const { id, created_at } = report;
    if (deletingId !== null) return;
    setDeletingId(id);
    const env = await call("reports.delete", undefined, { report_id: String(id) }, { created_at });
    setDeletingId(null);
    if (env.ok) {
      setConfirmingOne(null);
      setError(null);
      onChanged();
    } else {
      setError(env.error);
      if (env.error?.code === "not_found") onChanged();
    }
  }

  async function removePicked() {
    if (bulkDeleting) return;
    const current = new Map([...picked].filter(([id, createdAt]) =>
      data.items.some((report) => report.id === id && report.created_at === createdAt && report.status !== "running")));
    if (current.size !== picked.size) {
      setPicked(current);
      setConfirming(false);
      return;
    }
    setConfirming(false);
    const [first, ...rest] = [...current.keys()];
    if (first === undefined) return;
    setBulkDeleting(true);
    const ids: [number, ...number[]] = [first, ...rest];
    const created_at = Object.fromEntries(ids.flatMap((id) => {
      const captured = current.get(id);
      return captured === undefined ? [] : [[String(id), captured]];
    }));
    const env = await call("reports.bulk_delete", { ids, created_at });
    setBulkDeleting(false);
    if (env.ok && env.data) {
      setError(null);
      setOutcome(env.data);
      setPicked(new Map());
      onChanged();
    } else setError(env.error);
  }

  const pickable = data.items.filter((r) => r.status !== "running");
  const toggle = (id: number, on: boolean) => {
    const next = new Map(picked);
    const row = data.items.find((item) => item.id === id);
    if (on && row) next.set(id, row.created_at); else next.delete(id);
    setPicked(next);
    setConfirming(false);
  };

  if (data.items.length === 0) {
    return <EmptyState text={t("gui_reports_none")}><Link to="/reports">{t("gui_reports_none_next")}</Link></EmptyState>;
  }
  return (
    <>
      {error && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
      <div className="row" data-role="bulk-actions">
        {confirming ? (
          <>
            <span>{t("gui_reports_delete_confirm", { n: String(picked.size) })}</span>
            <button type="button" className="btn-danger" data-role="bulk-delete-confirm" disabled={bulkDeleting || deletingId !== null} aria-busy={bulkDeleting || undefined} onClick={() => void removePicked()}>
              {t("gui_reports_delete")}
            </button>
            <button type="button" className="btn-quiet" onClick={() => setConfirming(false)}>{t("btn_cancel")}</button>
          </>
        ) : (
          <button type="button" className="btn-danger" data-role="bulk-delete" disabled={picked.size === 0}
            onClick={() => { setOutcome(null); setConfirming(true); }}>
            {t("gui_reports_delete_selected", { n: String(picked.size) })}
          </button>
        )}
        {outcome && (
          <span className="hint" role="status" data-role="bulk-outcome">{t("gui_reports_bulk_result", {
            removed: String(outcome.removed.length), running: String(outcome.running.length),
            missing: String(outcome.missing.length) })}</span>
        )}
      </div>
      <div className="table-wrap">
        <table className="table" data-role="report-list">
          <thead>
            <tr>
              <th>
                <input type="checkbox" name="pick-all" aria-label={t("gui_reports_select_all")}
                  checked={pickable.length > 0 && pickable.every((r) => picked.get(r.id) === r.created_at)} disabled={pickable.length === 0}
                  onChange={(e) => { setPicked(new Map(e.target.checked ? pickable.map((r) => [r.id, r.created_at]) : [])); setConfirming(false); }} />
              </th>
              <th>{t("gui_reports_col_report")}</th><th>{t("gui_reports_col_period")}</th>
              <th>{t("gui_reports_col_trigger")}</th><th>{t("gui_reports_col_status")}</th>
              <th>{t("gui_reports_col_files")}</th><th>{t("gui_reports_col_email")}</th><th />
            </tr>
          </thead>
          <tbody>
            {data.items.map((r: ReportItem) => (
              <tr key={r.id} data-report-id={r.id} data-status={r.status} data-highlight={r.id === highlight ? "true" : undefined}
                ref={r.id === highlight ? marked : undefined} className={r.id === highlight ? "notice" : undefined}>
                <td>
                  <input type="checkbox" name={`pick-${r.id}`} aria-label={t("gui_reports_select_one")}
                    checked={picked.get(r.id) === r.created_at} disabled={r.status === "running"}
                    onChange={(e) => toggle(r.id, e.target.checked)} />
                </td>
                <td>
                  <div className="rpt-row-title" data-role="report-title">
                    <strong>{word(TYPE_KEYS, r.report_type)}{r.custom_name ? `：${r.custom_name}` : ""}</strong>
                    {retiredLabel(r.report_type, retired) && (
                      <span className="hint" data-role="retired-report-label"> · {retiredLabel(r.report_type, retired)}</span>
                    )}
                    {r.trigger === "schedule" && r.schedule_name && <span className="hint"> · {r.schedule_name}</span>}
                  </div>
                  <div className="hint" data-role="report-made">
                    {t("gui_reports_made_at", { at: formatTime(r.created_at, lang) })} · {r.pce_label}
                  </div>
                  {r.conclusion && <div className="hint" data-role="report-conclusion">{r.conclusion}</div>}
                </td>
                <td>{periodLines(r.period_start, r.period_end, lang)}</td>
                <td className="nowrap">
                  {r.trigger === "schedule" ? (r.schedule_name ? t("gui_reports_trigger_schedule")
                    : t("gui_reports_schedule_deleted")) : t("gui_reports_trigger_manual")}
                </td>
                <td>
                  <span className="badge nowrap" data-tone={STATUS_TONES[r.status]}>{word(STATUS_KEYS, r.status)}</span>
                  {r.error_key && <div className="hint">{t(r.error_key)}</div>}
                  {r.error_detail && <div className="hint">{r.error_detail}</div>}
                </td>
                <td className="nowrap">
                  {r.files.map((f) => (
                    <div key={f}>
                      <a href={`/reports/files/${r.id}/${encodeURIComponent(f)}`} download>{f.split(".").pop()?.toUpperCase()}</a>
                      {f.toLowerCase().endsWith(".html") && (
                        <>
                          {" · "}
                          <a href={`/reports/view/${r.id}/${encodeURIComponent(f)}`} target="_blank" rel="noopener noreferrer"
                            data-role="report-open" title={t("gui_reports_open_hint")}>{t("gui_reports_open")}</a>
                        </>
                      )}
                    </div>
                  ))}
                </td>
                <td>
                  {r.email_status ? word(EMAIL_KEYS, r.email_status) : ""}
                  {r.email_detail && <div className="hint">{r.email_status === "sent" ? t("delivery_not_reached", { who: r.email_detail }) : r.email_detail}</div>}
                </td>
                <td>
                  {confirmingOne?.id === r.id ? <>
                    <span>{t("gui_reports_delete_confirm_one")}</span>{" "}
                    <button type="button" className="btn-danger" data-role="report-delete-confirm" disabled={deletingId !== null || bulkDeleting} aria-busy={deletingId === r.id || undefined} onClick={() => void remove(confirmingOne)}>
                      {t("gui_reports_delete_one")}
                    </button>{" "}
                    <button type="button" className="btn-quiet" onClick={() => setConfirmingOne(null)}>{t("btn_cancel")}</button>
                  </> : <button type="button" className="btn-danger" disabled={r.status === "running"}
                    onClick={() => setConfirmingOne({ id: r.id, created_at: r.created_at })}>{t("gui_reports_delete")}</button>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

export function Reports() {
  const [params, setParams] = useSearchParamsHere();
  // The PCE may have been switched since this page was last open: read the choices again. In the first render (a
  // lazy state initializer), before the forms' own effects read them.
  useState(() => { forgetChoices(); return null; });
  const highlight = params.get("id") ? Number(params.get("id")) : null;
  const raw = params.get("tab");
  // An email link names a report (?id=): it opens on the produced list
  const tab: Tab = raw === "schedules" || raw === "settings" ? raw : raw === "produced" || params.get("id") ? "produced" : "templates";
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [page, setPage] = useState(1);
  const [data, setData] = useState<ReportPage | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [linked, setLinked] = useState<ReportItem | null>(null);

  const load = useCallback(async () => {
    const [cat, list] = await Promise.all([call("reports.catalog"), call("reports.list", undefined, undefined, { page: String(page) })]);
    if (cat.ok && cat.data) setCatalog(cat.data);
    if (list.ok && list.data) {
      setData(list.data);
      setError(null);
    } else setError(list.error ?? cat.error);
  }, [page]);

  useEffect(() => { void load(); }, [load]);
  // An email link names one report: show it even when it is not on this page of the list.
  useEffect(() => {
    if (highlight === null || !data || data.items.some((r) => r.id === highlight)) {
      setLinked(null);
      return;
    }
    void call("reports.get", undefined, { report_id: String(highlight) }).then((env) => {
      if (env.ok && env.data) setLinked(env.data);
      else setError(env.error);
    });
  }, [highlight, data]);
  const busy = data?.items.some((r) => r.status === "queued" || r.status === "running" || r.email_status === "sending") ?? false;
  useEffect(() => {
    if (!busy) return undefined;
    const timer = window.setInterval(() => void load(), POLL_MS);
    return () => window.clearInterval(timer);
  }, [busy, load]);

  const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;
  const list = data && (
    <>
      <History data={linked ? { ...data, items: [linked, ...data.items] } : data} highlight={highlight}
        retired={catalog?.retired ?? []}
        onChanged={() => void load()} />
      {pages > 1 && (
        <div className="row">
          <button type="button" className="btn-quiet" disabled={page <= 1} onClick={() => setPage(page - 1)}>{t("page_prev")}</button>
          <span className="hint">{t("page_of", { page: String(page), pages: String(pages) })}</span>
          <button type="button" className="btn-quiet" disabled={page >= pages} onClick={() => setPage(page + 1)}>{t("page_next")}</button>
        </div>
      )}
    </>
  );
  const tabItem = (id: Tab, key: string) => ({ value: id, label: t(key), attrs: { "data-tab": id } });
  return (
    <section className="page stack" data-role="reports-page">
      <PageHead title={t("nav_reports")} purpose={t("purpose_reports")} />
      <Tabs id="reports" value={tab} label={t("nav_reports")} onChange={(id) => { if (id !== tab && confirmLeave()) setParams(id === "templates" ? {} : { tab: id }); }}
            items={[tabItem("templates", "rpt_tab_templates"), tabItem("schedules", "gui_reports_tab_schedules"),
                    tabItem("produced", "rpt_tab_produced"), tabItem("settings", "rpt_tab_settings")]} />
      <TabPanel id="reports" value={tab} className="stack">
      {error && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
      {tab === "schedules" && (
        <>
          {catalog && <Schedules catalog={catalog} />}
        </>
      )}
      {tab === "templates" && (
        <>
          {/* what was asked for is followed on its own tab, not in a second copy of the list under the templates */}
          {catalog && <CatalogView catalog={catalog} onGenerated={() => {
            setPage(1);
            // the answer can come after another tab was opened: that one stays
            if (!new URLSearchParams(window.location.search).has("tab")) setParams({ tab: "produced" });
            void load();
          }} />}
        </>
      )}
      {tab === "produced" && list}
      {tab === "settings" && <ReportSettings embedded />}
      </TabPanel>
    </section>
  );
}

registerNav({ section: "watch", path: "/reports", labelKey: "nav_reports", order: 30, component: Reports });
