import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { type ApiError, call } from "../../api/client";
import type { BulkDeleted, Catalog, CatalogEntry, FlowCondition, ReportItem, ReportPage } from "../../api/generated";
import { formatTime } from "../../components/ProbeResults";
import { Confirm } from "../../components/Confirm";
import { EmptyState, PageHead, TabPanel, Tabs, Tag } from "../../components/ui";
import { t, useLang } from "../../i18n";
import { useSearchParamsHere } from "../../shell/here";
import { registerNav } from "../../shell/nav";
import { announce } from "../../shell/announce";
import { focusSoon } from "../../shell/focus";
import { useAct, useLatest } from "../../shell/requests";
import { useUnsavedChanges } from "../../shell/unsaved";
import { splitList } from "../../typed";
import {
  EMAIL_KEYS,
  notAddresses,
  useFocusWhenDone,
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

function GenerateForm({ entry, catalog, onDone, customId, readsFlows = true, onDirty }: {
  entry: CatalogEntry; catalog: Catalog; onDone: () => void; customId?: number;
  /** A custom report of event sections alone reads no traffic, whatever its period. */
  readsFlows?: boolean;
  /** Whether something is set that closing the form would drop. */
  onDirty?: (dirty: boolean) => void;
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
  const [busy, act] = useAct();
  const initialDays = choices.includes("7") ? "7" : (choices[choices.length - 1] ?? "1");
  // what was set here and not asked for yet: said before the page is left, asked before the form is closed
  const dirty = days !== initialDays || from !== "" || to !== entry.latest_day || filter !== null || lang !== ""
    || formats.length !== entry.formats.length || email || recipients.trim() !== "";
  useUnsavedChanges(dirty);
  useEffect(() => { onDirty?.(dirty); }, [dirty, onDirty]);
  useEffect(() => () => onDirty?.(false), [onDirty]);
  const badRecipients = email ? notAddresses(recipients) : [];

  // the first day of the chosen period, as the server counts it back from yesterday
  const start = days === "custom" ? from : dayBefore(entry.latest_day, Number(days) - 1);

  const submit = () => act(async () => {
    const env = await call("reports.generate", {
      report_type: entry.report_type,
      ...(days === "custom" ? { period_from: from, period_to: to } : { lookback_days: Number(days) }),
      filter: entry.accepts_filter ? filter : null,
      lang: lang === "" ? null : (lang as "en" | "zh_TW"),
      formats,
      email,
      recipients: email ? splitList(recipients) : [],
      custom_id: customId ?? null,
    });
    if (env.ok) {
      setError(null);
      onDirty?.(false);
      announce(t("gui_reports_generate_queued", { name: word(TYPE_KEYS, entry.report_type) }));
      onDone();
    } else setError(env.error);
  });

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
              aria-invalid={badRecipients.length > 0 || undefined} aria-describedby={badRecipients.length ? `recipients-bad-${entry.report_type}-${customId ?? ""}` : undefined}
              onChange={(e) => setRecipients(e.target.value)} />
            {badRecipients.length > 0 && (
              <span className="field-error" id={`recipients-bad-${entry.report_type}-${customId ?? ""}`} data-role="recipients-bad">
                {t("gui_reports_recipients_bad", { items: badRecipients.join("、") })}</span>
            )}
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
          data-role="generate-submit"
          disabled={busy || formats.length === 0 || !filterValid || badRecipients.length > 0 || (entry.requires_app && !namesApp(filter))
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
  // the open form's, whichever tier it is in: another template, in either, asks first
  const formDirty = useRef(false);
  return (
    <div className="rpt-tiers" data-role="report-catalog">
      {TIERS.filter((tier) => catalog.entries.some((e) => e.tier === tier)).map((tier) => (
        <section key={tier} className="rpt-tier" data-tier={tier}>
          <h2>{word(TIER_KEYS, tier)}</h2>
          <TierGrid entries={tierEntries(catalog, tier)} catalog={catalog} open={open} setOpen={setOpen} formDirty={formDirty}
                    onGenerated={onGenerated} />
        </section>
      ))}
    </div>
  );
}

/** One tier's cards. The settings to make a report open in a panel as wide as the page, after the last card of the
 * clicked card's row: inside a 260px card the filter's fields pushed past it onto the next card (6.15.1 on .106). The
 * panel is one keyed child of the grid, moved, never drawn anew, when the row it follows changes (a window resized, a
 * tablet turned): what was typed in it stays (review A32). Another template, or Close, asks first when it holds
 * something not asked for yet (A33). */
function TierGrid({ entries, catalog, open, setOpen, onGenerated, formDirty }: {
  entries: CatalogEntry[]; catalog: Catalog; open: string | null; setOpen: (v: string | null) => void;
  onGenerated: () => void; formDirty: { current: boolean };
}) {
  const grid = useRef<HTMLDivElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const [cols, setCols] = useState(1);
  const noteDirty = useCallback((d: boolean) => { formDirty.current = d; }, [formDirty]);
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
  const switchTo = (next: string | null) => {
    if (open !== null && formDirty.current && !window.confirm(t("unsaved_leave_confirm"))) return;
    formDirty.current = false;
    setOpen(next);
  };
  const children: ReactNode[] = [];
  entries.forEach((e, i) => {
    children.push(
      <div key={`card-${e.report_type}`} className="card stack rpt-card" data-report-type={e.report_type} data-available={String(e.available)}
           data-open={open === e.report_type ? "true" : undefined}>
        <div>
          <div className="rpt-card-head">
            <strong id={`rpt-card-${e.report_type}`}>{word(TYPE_KEYS, e.report_type)}</strong>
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
              aria-describedby={`rpt-card-${e.report_type}`}
              onClick={() => switchTo(open === e.report_type ? null : e.report_type)}>
              {t("gui_reports_generate_open")}
            </button>
            <Link to={`/reports?tab=schedules&new=${e.report_type}`} className="btn-text"
              aria-describedby={`rpt-card-${e.report_type}`}>{t("rpt_schedule_link")}</Link>
          </div>
        )}
        {e.report_type === "custom" && (
          <CustomReports generate={(customId, done, readsFlows, onDirty) => (
            <GenerateForm entry={e} catalog={catalog} customId={customId} readsFlows={readsFlows} onDirty={onDirty}
                          onDone={() => { done(); onGenerated(); }} />
          )} />
        )}
      </div>,
    );
    if (i === after && openEntry && openEntry.report_type !== "custom") {
      children.push(
        <div key="generate-panel" className="card stack rpt-generate" data-role="generate-panel" data-for={openEntry.report_type} ref={panel}>
          <div className="rpt-generate-head">
            <h3>{t("gui_reports_generate_title", { name: word(TYPE_KEYS, openEntry.report_type) })}</h3>
            <button type="button" className="btn-text" onClick={() => switchTo(null)}>{t("q_close")}</button>
          </div>
          <GenerateForm key={openEntry.report_type} entry={openEntry} catalog={catalog} onDirty={noteDirty}
                        onDone={() => { formDirty.current = false; setOpen(null); onGenerated(); }} />
        </div>,
      );
    }
  });
  return <div className="rpt-grid" ref={grid}>{children}</div>;
}

function reportName(r: ReportItem): string {
  return `${word(TYPE_KEYS, r.report_type)}${r.custom_name ? `：${r.custom_name}` : ""}`;
}

function History({ data, highlight, onChanged, retired }: {
  data: ReportPage; highlight: number | null; onChanged: () => Promise<void>; retired: Catalog["retired"];
}) {
  const lang = useLang();
  const marked = useRef<HTMLTableRowElement | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const [error, setError] = useState<ApiError | null>(null);
  // Several reports deleted at once (5.x bulk delete): picked on this page, confirmed, then what happened to each said.
  const [picked, setPicked] = useState<Map<number, string>>(new Map());
  const [confirming, setConfirming] = useState(false);
  const [confirmingOne, setConfirmingOne] = useState<{ id: number; created_at: string } | null>(null);
  const [busy, act] = useAct();
  const focusAfter = useFocusWhenDone(busy);
  const [outcome, setOutcome] = useState<BulkDeleted | null>(null);
  // the report a link names is brought into sight once, when it is first drawn: not again at each poll, over the head
  // of somebody reading further down (review C09)
  const shownFor = useRef<number | null>(null);
  useEffect(() => {
    if (highlight === null || shownFor.current === highlight || !marked.current) return;
    shownFor.current = highlight;
    marked.current.scrollIntoView({ block: "center" });
  }, [highlight, data]);
  // a report that left the list (deleted, another page) is no longer picked
  useEffect(() => {
    setPicked((now) => new Map([...now].filter(([id, createdAt]) =>
      data.items.some((r) => r.id === id && r.created_at === createdAt && r.status !== "running"))));
    setConfirmingOne((now) => now && data.items.some((r) => r.id === now.id && r.created_at === now.created_at)
      ? now : null);
  }, [data]);

  const afterDelete = () => focusAfter(() => box.current?.querySelector<HTMLElement>("[data-role=report-delete]:not(:disabled)")
    ?? box.current?.querySelector<HTMLElement>("[data-role=report-list-head]"));

  const remove = (report: ReportItem) => act(async () => {
    const env = await call("reports.delete", undefined, { report_id: String(report.id) }, { created_at: report.created_at });
    if (env.ok) {
      setConfirmingOne(null);
      setError(null);
      await onChanged();
      announce(t("gui_reports_deleted_one", { name: reportName(report) }));
      afterDelete();
    } else {
      setError(env.error);
      if (env.error?.code === "not_found") await onChanged();
    }
  });

  const removePicked = () => act(async () => {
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
    const ids: [number, ...number[]] = [first, ...rest];
    const created_at = Object.fromEntries(ids.flatMap((id) => {
      const captured = current.get(id);
      return captured === undefined ? [] : [[String(id), captured]];
    }));
    const env = await call("reports.bulk_delete", { ids, created_at });
    if (env.ok && env.data) {
      setError(null);
      setOutcome(env.data);
      setPicked(new Map());
      await onChanged();
      announce(t("gui_reports_bulk_result", { removed: String(env.data.removed.length),
        running: String(env.data.running.length), missing: String(env.data.missing.length) }));
      afterDelete();
    } else setError(env.error);
  });

  const pickable = data.items.filter((r) => r.status !== "running");
  const toggle = (id: number, on: boolean) => {
    const next = new Map(picked);
    const row = data.items.find((item) => item.id === id);
    if (on && row) next.set(id, row.created_at); else next.delete(id);
    setPicked(next);
    setConfirming(false);
  };

  // said above the list, or above the words that there is none: a bulk delete that emptied the page says what it did
  const said = (
    <>
      {error && <p className="form-error" role="alert" data-role="report-error">{t(error.message_key, error.params)}</p>}
      {outcome && (
        <p className="hint" data-role="bulk-outcome">{t("gui_reports_bulk_result", {
          removed: String(outcome.removed.length), running: String(outcome.running.length),
          missing: String(outcome.missing.length) })}</p>
      )}
    </>
  );
  if (data.items.length === 0) {
    return <div ref={box}>{said}<EmptyState text={t("gui_reports_none")}><Link to="/reports">{t("gui_reports_none_next")}</Link></EmptyState></div>;
  }
  return (
    <div className="stack" ref={box}>
      {said}
      <div className="row" data-role="bulk-actions">
        {confirming ? (
          <Confirm role="bulk-delete-confirm" busy={busy} text={t("gui_reports_delete_confirm", { n: String(picked.size) })}
            action={t("gui_reports_delete")} onConfirm={() => void removePicked()}
            onCancel={() => { setConfirming(false); focusSoon("[data-role=bulk-delete]"); }} />
        ) : (
          <button type="button" className="btn-danger" data-role="bulk-delete" disabled={picked.size === 0 || busy}
            onClick={() => { setOutcome(null); setConfirming(true); }}>
            {t("gui_reports_delete_selected", { n: String(picked.size) })}
          </button>
        )}
      </div>
      <div className="table-wrap">
        <table className="table" data-role="report-list" data-narrow="cards">
          <thead>
            <tr data-role="report-list-head" tabIndex={-1}>
              <th>
                <input type="checkbox" name="pick-all" aria-label={t("gui_reports_select_all")}
                  checked={pickable.length > 0 && pickable.every((r) => picked.get(r.id) === r.created_at)} disabled={pickable.length === 0}
                  onChange={(e) => { setPicked(new Map(e.target.checked ? pickable.map((r) => [r.id, r.created_at]) : [])); setConfirming(false); }} />
              </th>
              <th>{t("gui_reports_col_report")}</th><th>{t("gui_reports_col_period")}</th>
              <th>{t("gui_reports_col_trigger")}</th><th>{t("gui_reports_col_status")}</th>
              <th>{t("gui_reports_col_files")}</th><th>{t("gui_reports_col_email")}</th>
              <th><span className="sr-only">{t("table_actions")}</span></th>
            </tr>
          </thead>
          <tbody>
            {data.items.map((r: ReportItem) => {
              const name = reportName(r);
              const made = formatTime(r.created_at, lang);
              return (
              <tr key={r.id} data-report-id={r.id} data-status={r.status} data-highlight={r.id === highlight ? "true" : undefined}
                ref={r.id === highlight ? marked : undefined} className={r.id === highlight ? "notice" : undefined}>
                <td>
                  <input type="checkbox" name={`pick-${r.id}`} aria-label={t("gui_reports_select_of", { name, at: made })}
                    checked={picked.get(r.id) === r.created_at} disabled={r.status === "running"}
                    onChange={(e) => toggle(r.id, e.target.checked)} />
                </td>
                <td data-label={t("gui_reports_col_report")}><div>
                  <div className="rpt-row-title" data-role="report-title">
                    <strong>{name}</strong>
                    {retiredLabel(r.report_type, retired) && (
                      <span className="hint" data-role="retired-report-label"> · {retiredLabel(r.report_type, retired)}</span>
                    )}
                    {r.trigger === "schedule" && r.schedule_name && <span className="hint"> · {r.schedule_name}</span>}
                  </div>
                  <div className="hint" data-role="report-made">
                    {t("gui_reports_made_at", { at: made })} · {r.pce_label}
                  </div>
                  {r.conclusion && <div className="hint" data-role="report-conclusion">{r.conclusion}</div>}
                </div></td>
                <td data-label={t("gui_reports_col_period")}><div>{periodLines(r.period_start, r.period_end, lang)}</div></td>
                <td className="nowrap" data-label={t("gui_reports_col_trigger")}>
                  {r.trigger === "schedule" ? (r.schedule_name ? t("gui_reports_trigger_schedule")
                    : t("gui_reports_schedule_deleted")) : t("gui_reports_trigger_manual")}
                </td>
                <td data-label={t("gui_reports_col_status")}><div>
                  <span className="badge nowrap" data-tone={STATUS_TONES[r.status]}>{word(STATUS_KEYS, r.status)}</span>
                  {r.error_key && <div className="hint">{t(r.error_key)}</div>}
                  {r.error_detail && <div className="hint">{r.error_detail}</div>}
                </div></td>
                <td className="nowrap" data-label={t("gui_reports_col_files")}><div>
                  {r.files.map((f) => {
                    const kind = f.split(".").pop()?.toUpperCase() ?? f;
                    if ((r.missing_files ?? []).includes(f)) {
                      return <div key={f} className="hint" data-role="report-file-missing" title={t("gui_reports_file_missing_hint")}>
                        {t("gui_reports_file_missing", { format: kind })}</div>;
                    }
                    return (
                      <div key={f}>
                        {f.toLowerCase().endsWith(".html") && (
                          <>
                            <a href={`/reports/view/${r.id}/${encodeURIComponent(f)}`} target="_blank" rel="noopener noreferrer"
                              data-role="report-open" title={t("gui_reports_open_hint")}
                              aria-label={t("gui_reports_open_of", { name, at: made })}>{t("gui_reports_open")}</a>
                            {" · "}
                          </>
                        )}
                        <a href={`/reports/files/${r.id}/${encodeURIComponent(f)}`} download
                          aria-label={t("gui_reports_download_of", { format: kind, name, at: made })}>{kind}</a>
                      </div>
                    );
                  })}
                </div></td>
                <td data-label={t("gui_reports_col_email")}><div>
                  {r.email_status ? word(EMAIL_KEYS, r.email_status) : ""}
                  {r.email_detail && <div className="hint">{r.email_status === "sent" ? t("delivery_not_reached", { who: r.email_detail }) : r.email_detail}</div>}
                </div></td>
                <td>
                  {confirmingOne?.id === r.id ? (
                    <Confirm role="report-delete-confirm" busy={busy}
                      text={t("gui_reports_delete_confirm_one", { name, at: made })} action={t("gui_reports_delete_one")}
                      onConfirm={() => void remove(r)}
                      onCancel={() => { setConfirmingOne(null); focusSoon(() => box.current?.querySelector<HTMLElement>(`[data-report-id="${r.id}"] [data-role=report-delete]`)); }} />
                  ) : <button type="button" className="btn-danger" data-role="report-delete" disabled={r.status === "running" || busy}
                    aria-label={t("gui_reports_delete_of_report", { name, at: made })}
                    onClick={() => setConfirmingOne({ id: r.id, created_at: r.created_at })}>{t("gui_reports_delete")}</button>}
                </td>
              </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

const TABS: Tab[] = ["templates", "schedules", "produced", "settings"];

export function Reports() {
  const [params, setParams] = useSearchParamsHere();
  // The PCE may have been switched since this page was last open: read the choices again. In the first render (a
  // lazy state initializer), before the forms' own effects read them.
  useState(() => { forgetChoices(); return null; });
  const highlight = params.get("id") ? Number(params.get("id")) : null;
  const raw = params.get("tab");
  // An email link names a report (?id=): it opens on the produced list
  const tab: Tab = raw === "schedules" || raw === "settings" ? raw : raw === "produced" || params.get("id") ? "produced" : "templates";
  // the history's page is in the address: shared, reloaded and come back to as it was (rule 11)
  const page = Math.max(1, Number(params.get("page")) || 1);
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [catalogError, setCatalogError] = useState<ApiError | null>(null);
  const [data, setData] = useState<ReportPage | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [linked, setLinked] = useState<ReportItem | null>(null);
  // A tab once opened stays drawn, hidden: what is typed on one (a report's settings, a schedule) is still there when
  // the user comes back from looking something up on another.
  const [visited, setVisited] = useState<Set<Tab>>(() => new Set([tab]));
  useEffect(() => { setVisited((v) => (v.has(tab) ? v : new Set([...v, tab]))); }, [tab]);
  const beginCatalog = useLatest();
  const beginList = useLatest();

  const loadCatalog = useCallback(async () => {
    const latest = beginCatalog();
    const env = await call("reports.catalog");
    if (!latest()) return;
    if (env.ok && env.data) { setCatalog(env.data); setCatalogError(null); } else setCatalogError(env.error);
  }, [beginCatalog]);
  const pageRef = useRef(page);
  pageRef.current = page;
  /** The page shown now (not the one this was made for): an earlier answer that comes back last is dropped. */
  const loadList = useCallback(async () => {
    const latest = beginList();
    const asked = pageRef.current;
    const env = await call("reports.list", undefined, undefined, { page: String(asked) });
    if (!latest()) return;
    if (env.ok && env.data) {
      setData(env.data);
      setError(null);
      // a page past the last (its last report just deleted) is answered with the last: the address follows
      if (env.data.page !== asked) {
        setParams((now) => { if (env.data && env.data.page > 1) now.set("page", String(env.data.page)); else now.delete("page"); return now; },
          { replace: true });
      }
    } else setError(env.error);
  }, [beginList, setParams]);
  const load = useCallback(async () => { await Promise.all([loadCatalog(), loadList()]); }, [loadCatalog, loadList]);

  useEffect(() => { void loadCatalog(); }, [loadCatalog]);
  useEffect(() => { void loadList(); }, [loadList, page]);
  // An email link names one report: show it even when it is not on this page of the list.
  useEffect(() => {
    if (highlight === null || !data || data.items.some((r) => r.id === highlight)) {
      setLinked(null);
      return;
    }
    let live = true;  // an answer for a list since redrawn (the report now on its page) is not added a second time
    void call("reports.get", undefined, { report_id: String(highlight) }).then((env) => {
      if (!live) return;
      if (env.ok && env.data) setLinked(env.data);
      else setError(env.error);
    });
    return () => { live = false; };
  }, [highlight, data]);
  const going = (r: ReportItem) => r.status === "queued" || r.status === "running" || r.email_status === "sending";
  // the report a link names is followed as well, when it is on no page shown (review C09)
  const busy = (data?.items.some(going) ?? false) || (linked !== null && going(linked));
  useEffect(() => {
    if (!busy) return undefined;
    const timer = window.setInterval(() => void loadList(), POLL_MS);
    return () => window.clearInterval(timer);
  }, [busy, loadList]);

  const setPage = (n: number) => setParams((now) => { if (n > 1) now.set("page", String(n)); else now.delete("page"); return now; });
  const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;
  const shown = page;
  // the list of another page than the address asks for, until its answer is in: marked, not passed off as this one's
  const stale = data !== null && data.page !== page;
  const listFailed = error && (
    <p className="form-error" role="alert" data-role="report-list-error">
      {t("gui_reports_list_failed")} {t(error.message_key, error.params)}{" "}
      <button type="button" className="btn-quiet" onClick={() => void loadList()}>{t("btn_try_again")}</button>
    </p>
  );
  const list = (
    <>
      {listFailed}
      {data ? (
        <>
          {stale && <p className="hint" data-role="report-list-updating">{t("loading")}</p>}
          <div aria-busy={stale || undefined} data-stale={stale || undefined} className={stale ? "muted" : undefined}>
          <History data={linked && !data.items.some((r) => r.id === linked.id) ? { ...data, items: [linked, ...data.items] } : data} highlight={highlight}
            retired={catalog?.retired ?? []} onChanged={loadList} />
          </div>
          {pages > 1 && (
            <div className="row" data-role="report-pager">
              <button type="button" className="btn-quiet" disabled={shown <= 1} onClick={() => setPage(shown - 1)}>{t("page_prev")}</button>
              <span className="hint">{t("page_of", { page: String(shown), pages: String(pages) })}</span>
              <button type="button" className="btn-quiet" disabled={shown >= pages} onClick={() => setPage(shown + 1)}>{t("page_next")}</button>
            </div>
          )}
        </>
      ) : !error && <p className="muted" data-role="loading">{t("loading")}</p>}
    </>
  );
  // the templates and the schedules need the catalog: one that could not be read is said, with a way to try again
  const needsCatalog = (body: (c: Catalog) => ReactNode) => catalog ? body(catalog) : catalogError ? (
    <p className="form-error" role="alert" data-role="catalog-error">
      {t("gui_reports_catalog_failed")} {t(catalogError.message_key, catalogError.params)}{" "}
      <button type="button" className="btn-quiet" onClick={() => void loadCatalog()}>{t("btn_try_again")}</button>
    </p>
  ) : <p className="muted" data-role="loading">{t("loading")}</p>;
  const tabItem = (id: Tab, key: string) => ({ value: id, label: t(key), attrs: { "data-tab": id } });
  const panel = (id: Tab, body: ReactNode) => visited.has(id) || id === tab
    ? <div key={id} hidden={id !== tab} data-tab-panel={id}>{body}</div> : null;
  return (
    <section className="page stack" data-role="reports-page">
      <PageHead title={t("nav_reports")} purpose={t("purpose_reports")} />
      {/* nothing typed on a tab is lost by opening another (each stays drawn): no question asked; the history's page
          goes along */}
      <Tabs id="reports" value={tab} label={t("nav_reports")} onChange={(id) => {
        if (id === tab) return;
        setParams((now) => {
          const next = new URLSearchParams();
          if (id !== "templates") next.set("tab", id);
          const p = now.get("page");
          if (p) next.set("page", p);
          return next;
        });
      }}
            items={[tabItem("templates", "rpt_tab_templates"), tabItem("schedules", "gui_reports_tab_schedules"),
                    tabItem("produced", "rpt_tab_produced"), tabItem("settings", "rpt_tab_settings")]} />
      <TabPanel id="reports" value={tab} className="stack">
      {TABS.map((id) => panel(id, id === "schedules" ? needsCatalog((c) => <Schedules catalog={c} />)
        : id === "templates" ? needsCatalog((c) => (
          // what was asked for is followed on its own tab, not in a second copy of the list under the templates
          <CatalogView catalog={c} onGenerated={() => {
            // the answer can come after another tab was opened: that one stays
            if (!new URLSearchParams(window.location.search).has("tab")) setParams({ tab: "produced" });
            void load();
          }} />
        ))
        : id === "produced" ? list : <ReportSettings embedded />))}
      </TabPanel>
    </section>
  );
}

registerNav({ section: "watch", path: "/reports", labelKey: "nav_reports", order: 30, component: Reports });
