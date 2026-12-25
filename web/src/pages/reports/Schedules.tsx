import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { type ApiError, call } from "../../api/client";
import type { Catalog, CustomReport, FlowCondition, ReportScheduleFields, SchedulesView, ScheduleItem } from "../../api/generated";
import { Confirm } from "../../components/Confirm";
import { NumberInput } from "../../components/NumberInput";
import { formatTime } from "../../components/ProbeResults";
import { Switch } from "../../components/ui";
import { t, useLang } from "../../i18n";
import { announce } from "../../shell/announce";
import { focusSoon } from "../../shell/focus";
import { STATUS_KEYS, STATUS_TONES, TYPE_KEYS, lookbackChoices, lookbackOptions, word } from "./common";
import { useNavigateHere, useSearchParamsHere } from "../../shell/here";
import { useAct } from "../../shell/requests";
import { confirmLeave, useUnsavedChanges } from "../../shell/unsaved";
import { mergeChanges } from "../../shell/savedForm";
import { splitList } from "../../typed";
import { notAddresses } from "./common";
import { FilterSummary, ReportFilter } from "./ReportFilter";

const WEEKDAY_KEYS = ["weekday_mon", "weekday_tue", "weekday_wed", "weekday_thu", "weekday_fri", "weekday_sat",
  "weekday_sun"];
const FREQUENCY_KEYS: Record<string, string> = {
  daily: "gui_reports_freq_daily", weekly: "gui_reports_freq_weekly", monthly: "gui_reports_freq_monthly",
};

const MONTH = "previous_month";  // the period choice that is not a number of days

function blank(type: string): ReportScheduleFields {
  return {
    name: "", enabled: true, report_type: type as ReportScheduleFields["report_type"], lookback_days: 7,
    frequency: "weekly", day_of_week: 0, day_of_month: null, hour: 8, minute: 0, formats: ["html", "xlsx"],
    email: false, recipients: [], lang: null, keep: 30, filter: null, period: "days",
  };
}

/** A lookback the type can read, when another type is picked: kept when the type reads that far, else the longest it
 * reads. A schedule as it was saved (two days, say) is never changed by opening it. */
function fitLookback(days: number, max: number | null | undefined): number {
  const choices = lookbackChoices(max);
  if (choices.length === 0 || max == null || days <= max) return days;
  return Number(choices[choices.length - 1]);
}

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);
const fieldsOf = (schedule: ScheduleItem["schedule"]): ReportScheduleFields => {
  const { id, ...fields } = schedule;
  void id;
  return fields;
};

function when(s: ReportScheduleFields): string {
  const time = `${String(s.hour).padStart(2, "0")}:${String(s.minute).padStart(2, "0")}`;
  if (s.frequency === "weekly") return t("gui_reports_when_weekly", { day: t(WEEKDAY_KEYS[s.day_of_week ?? 0] ?? "weekday_mon"), time });
  if (s.frequency === "monthly") return t("gui_reports_when_monthly", { day: String(s.day_of_month ?? 1), time });
  return t("gui_reports_when_daily", { time });
}

/** Server fields that are shown by another field's control: their errors go there. */
const ERROR_SLOTS: Record<string, string> = { period: "lookback_days", hour: "time", minute: "time", email: "formats" };

/** The schedule as the editor would send it. */
function outgoing(s: ReportScheduleFields, recipients: string, filter: FlowCondition | null, acceptsFilter: boolean,
  keep: number | null, dayOfMonth: number | null): ReportScheduleFields {
  return { ...s, filter: acceptsFilter ? filter : null, recipients: splitList(recipients),
           keep: keep ?? s.keep, day_of_month: s.frequency === "monthly" ? dayOfMonth ?? s.day_of_month : s.day_of_month };
}

/** initial: as it is saved; draft: what the form starts with, where that is more than what is saved; typed: always the
 * form as it is now, for whoever answers a save (what was typed meanwhile stays on the page, still unsaved). */
function Editor({ initial, draft, typed, catalog, smtp, onSave, onCancel, error, busy, conflict }: {
  initial: ReportScheduleFields; draft: ReportScheduleFields | null; typed: { current: ReportScheduleFields | null };
  catalog: Catalog; smtp: boolean; error: ApiError | null; busy: boolean; conflict: ReactNode;
  onSave: (sent: ReportScheduleFields) => void; onCancel: () => void;
}) {
  const [start] = useState(draft ?? initial);
  const [s, setS] = useState<ReportScheduleFields>(start);
  const [recipients, setRecipients] = useState(start.recipients.join(", "));
  const [filter, setFilter] = useState<FlowCondition | null>(start.filter ?? null);
  const [filterValid, setFilterValid] = useState(true);
  const [keep, setKeep] = useState<number | null>(start.keep);
  const [dayOfMonth, setDayOfMonth] = useState<number | null>(start.day_of_month ?? 1);
  const box = useRef<HTMLDivElement>(null);
  const entry = catalog.entries.find((c) => c.report_type === s.report_type);
  const now = outgoing(s, recipients, filter, Boolean(entry?.accepts_filter), keep, dayOfMonth);
  typed.current = now;
  const baseline = outgoing(initial, initial.recipients.join(", "), initial.filter ?? null, Boolean(
    catalog.entries.find((c) => c.report_type === initial.report_type)?.accepts_filter), initial.keep, initial.day_of_month ?? 1);
  const dirty = !same(now, baseline) || recipients !== initial.recipients.join(", ") || keep === null
    || (s.frequency === "monthly" && dayOfMonth === null);
  useUnsavedChanges(dirty);
  // a filter left wrong on a type that takes none is not sent, and does not hold the form back (review C05)
  const filterOk = !entry?.accepts_filter || filterValid;
  const badRecipients = s.email ? notAddresses(recipients) : [];
  const [customs, setCustoms] = useState<CustomReport[] | null>(null);
  // An error that names a field this form is showing goes next to that field. Any other error (none named, or one
  // with no place here, such as a recipient the server rejected: schedule.recipients.0) stays at the bottom, so no
  // error is ever dropped.
  const placed: Record<string, boolean> = {
    name: true, report_type: true, custom_id: s.report_type === "custom", lookback_days: true, frequency: true,
    day_of_week: s.frequency === "weekly", day_of_month: s.frequency === "monthly", time: true, lang: true,
    formats: true, recipients: s.email, filter: Boolean(entry?.accepts_filter), keep: true,
  };
  const errorField = error?.field?.startsWith("schedule.")
    ? (error.field.slice("schedule.".length).split(".")[0] ?? null) : null;
  const slot = errorField === null ? null : ERROR_SLOTS[errorField] ?? errorField;
  const inline = slot !== null && placed[slot] === true;
  const errorId = (name: string) => `schedule-error-${name}`;
  const fieldError = (name: string) => error && inline && slot === name
    ? <span className="field-error" id={errorId(name)} data-field={error.field} role="alert">{t(error.message_key, error.params)}</span> : null;
  /** For the control: marked wrong and tied to what is said about it. */
  const invalid = (name: string) => (error && inline && slot === name
    ? { "aria-invalid": true as const, "aria-describedby": errorId(name) } : {});
  useEffect(() => {
    if (s.report_type !== "custom" || customs) return;
    void call("custom_reports.list").then((env) => { if (env.ok && env.data) setCustoms(env.data.reports); });
  }, [s.report_type, customs]);
  const set = (patch: Partial<ReportScheduleFields>) => setS({ ...s, ...patch });
  const freq = (f: ReportScheduleFields["frequency"]) => set({
    frequency: f, day_of_week: f === "weekly" ? (s.day_of_week ?? 0) : null,
    day_of_month: f === "monthly" ? (s.day_of_month ?? 1) : null,
    period: f === "monthly" ? s.period : "days",  // the previous month is a monthly schedule's period
  });
  const toggleFormat = (f: ReportScheduleFields["formats"][number], on: boolean) =>
    // An empty list is sent as is: the server refuses it and names the field.
    set({ formats: (on ? [...new Set([...s.formats, f])] : s.formats.filter((x) => x !== f)) as ReportScheduleFields["formats"] });
  return (
    <div className="card form-grid" data-role="schedule-editor" ref={box}>
      <label>
        {t("gui_reports_sched_name")}
        <input name="name" {...invalid("name")} value={s.name} maxLength={80} onChange={(e) => set({ name: e.target.value })} />
      </label>
      {fieldError("name")}
      <label>
        {t("gui_reports_col_report")}
        <select name="report_type" {...invalid("report_type")} value={s.report_type}
          onChange={(e) => {
            const next = catalog.entries.find((c) => c.report_type === e.target.value);
            set({ report_type: e.target.value as ReportScheduleFields["report_type"],
                  // only a custom report names one: switching away must not send it (the server refuses it)
                  custom_id: e.target.value === "custom" ? s.custom_id : null,
                  lookback_days: fitLookback(s.lookback_days, next?.max_lookback),
                  // keep the chosen formats the new type also makes; none left: all it makes
                  formats: (s.formats.filter((f) => next?.formats.includes(f)).length
                    ? s.formats.filter((f) => next?.formats.includes(f)) : next?.formats ?? s.formats) as ReportScheduleFields["formats"] });
          }}>
          {/* a schedule of a type that is no longer made (Rule Hit Count): shown as what it is, to be changed */}
          {!catalog.entries.some((c) => c.report_type === s.report_type) && (
            <option value={s.report_type} disabled>{word(TYPE_KEYS, s.report_type)}</option>
          )}
          {catalog.entries.map((c) => (
            <option key={c.report_type} value={c.report_type} disabled={!c.available && c.report_type !== initial.report_type}>
              {word(TYPE_KEYS, c.report_type)}
            </option>
          ))}
        </select>
      </label>
      {fieldError("report_type")}
      {s.report_type === "custom" && (
        <label>
          {t("cust_which")}
          <select name="custom_id" {...invalid("custom_id")} value={s.custom_id ?? ""}
            onChange={(e) => set({ custom_id: e.target.value === "" ? null : Number(e.target.value) })}>
            <option value="">{t("cust_pick")}</option>
            {(customs ?? []).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
        </label>
      )}
      {s.report_type === "custom" && fieldError("custom_id")}
      <label>
        {t("gui_reports_lookback")}
        <select name="lookback_days" {...invalid("lookback_days")} value={s.period === "previous_month" ? MONTH : String(s.lookback_days)}
          onChange={(e) => set(e.target.value === MONTH ? { period: "previous_month" }
            : { period: "days", lookback_days: Number(e.target.value) })}>
          {lookbackOptions(entry?.max_lookback, s.lookback_days).map((d) => (
            <option key={d} value={d}>{entry?.max_lookback != null && Number(d) > entry.max_lookback
              ? t("gui_reports_days_beyond", { n: d, max: String(entry.max_lookback) }) : t("gui_reports_days", { n: d })}</option>
          ))}
          {s.frequency === "monthly" && <option value={MONTH}>{t("gui_reports_period_previous_month")}</option>}
        </select>
      </label>
      {fieldError("lookback_days")}
      <label>
        {t("gui_reports_frequency")}
        <select name="frequency" {...invalid("frequency")} value={s.frequency} onChange={(e) => freq(e.target.value as ReportScheduleFields["frequency"])}>
          {Object.keys(FREQUENCY_KEYS).map((f) => <option key={f} value={f}>{word(FREQUENCY_KEYS, f)}</option>)}
        </select>
      </label>
      {fieldError("frequency")}
      {s.frequency === "weekly" && (
        <label>
          {t("gui_reports_day_of_week")}
          <select name="day_of_week" {...invalid("day_of_week")} value={String(s.day_of_week ?? 0)} onChange={(e) => set({ day_of_week: Number(e.target.value) })}>
            {WEEKDAY_KEYS.map((k, i) => <option key={k} value={i}>{t(k)}</option>)}
          </select>
          {fieldError("day_of_week")}
        </label>
      )}
      {s.frequency === "monthly" && (
        <label>
          {t("gui_reports_day_of_month")}
          <NumberInput name="day_of_month" min={1} max={31} value={dayOfMonth} onChange={setDayOfMonth}
            invalid={Boolean(invalid("day_of_month")["aria-invalid"])} describedBy={invalid("day_of_month")["aria-describedby"]} />
          <span className="hint">{t("gui_reports_day_of_month_hint")}</span>
          {fieldError("day_of_month")}
        </label>
      )}
      <label>
        {t("gui_reports_time")}
        <input name="time" {...invalid("time")} type="time" value={`${String(s.hour).padStart(2, "0")}:${String(s.minute).padStart(2, "0")}`}
          onChange={(e) => { const [h, m] = e.target.value.split(":"); set({ hour: Number(h), minute: Number(m) }); }} />
        <span className="hint">{t("gui_reports_time_hint")}</span>
      </label>
      {fieldError("time")}
      <label>
        {t("gui_reports_language")}
        <select name="lang" {...invalid("lang")} value={s.lang ?? ""} onChange={(e) => set({ lang: e.target.value === "" ? null : (e.target.value as "en" | "zh_TW") })}>
          <option value="">{t("gui_reports_language_display")}</option>
          <option value="zh_TW">{t("gui_reports_language_zh")}</option>
          <option value="en">{t("gui_reports_language_en")}</option>
        </select>
      </label>
      {fieldError("lang")}
      <div className="row span-all">
        {(entry?.formats ?? ["html", "xlsx"]).map((f) => (
          <label key={f}><input type="checkbox" name={f} checked={s.formats.includes(f)}
            onChange={(e) => toggleFormat(f, e.target.checked)} /> {f.toUpperCase()}</label>
        ))}
        <label><input type="checkbox" name="email" checked={s.email} onChange={(e) => set({ email: e.target.checked })} /> {t("gui_reports_email")}</label>
        {fieldError("formats")}
        {s.email && !smtp && (
          <span className="hint">{t("gui_reports_email_needs_smtp")} <Link to="/system/channels">{t("gui_reports_channels_link")}</Link></span>
        )}
      </div>
      {s.email && (
        <label className="span-all">
          {t("gui_reports_recipients")}
          <input name="recipients" {...invalid("recipients")} {...(badRecipients.length ? { "aria-invalid": true, "aria-describedby": "schedule-recipients-bad" } : {})}
            value={recipients} placeholder={t("gui_reports_recipients_hint")}
            onChange={(e) => setRecipients(e.target.value)} />
          {fieldError("recipients")}
          {badRecipients.length > 0 && (
            <span className="field-error" id="schedule-recipients-bad" data-role="recipients-bad">
              {t("gui_reports_recipients_bad", { items: badRecipients.join("、") })}</span>
          )}
        </label>
      )}
      {entry?.accepts_filter && (
        <ReportFilter value={filter} onChange={setFilter} requireApp={entry.requires_app} onValid={setFilterValid} />
      )}
      {entry?.accepts_filter && fieldError("filter")}
      <label>
        {t("gui_reports_keep")}
        <NumberInput name="keep" min={1} max={365} value={keep} onChange={setKeep}
          invalid={Boolean(invalid("keep")["aria-invalid"])} describedBy={invalid("keep")["aria-describedby"]} />
      </label>
      {fieldError("keep")}
      <label>
        <input type="checkbox" name="enabled" checked={s.enabled} onChange={(e) => set({ enabled: e.target.checked })} /> {t("gui_reports_enabled")}
      </label>
      {error && !inline && <p className="form-error span-all" role="alert" data-role="schedule-error">{t(error.message_key, error.params)}</p>}
      {conflict}
      <div className="actions span-all">
        <button type="button" className="btn-primary" data-role="schedule-save" disabled={!filterOk || busy || badRecipients.length > 0 || Boolean(conflict)} aria-busy={busy || undefined}
          onClick={() => {
            // a number box left empty or out of range is said at the box, not sent
            const wrong = box.current?.querySelector<HTMLInputElement>("input[name=keep]:invalid, input[name=day_of_month]:invalid");
            if (wrong) { wrong.reportValidity(); wrong.focus(); return; }
            onSave(now);
          }}>{t("btn_save")}</button>
        <button type="button" className="btn-quiet" onClick={() => { if (!dirty || window.confirm(t("unsaved_leave_confirm"))) onCancel(); }}>{t("btn_cancel")}</button>
      </div>
    </div>
  );
}

type Editing = {
  key: string;            // the editor's own: kept when a new schedule, once saved, goes on as that schedule
  id: string | null;      // null: not saved yet
  fields: ReportScheduleFields;  // as saved, or as it starts
  draft: ReportScheduleFields | null;  // what the form starts with instead: typed, and not saved yet
  revision: number;       // of the settings file it was read at
};
/** Fields that only mean something together are one change: a frequency with another save's weekday is neither's. */
const TOGETHER = {
  name: ["name"], what: ["report_type", "custom_id", "filter", "formats"],
  when: ["frequency", "day_of_week", "day_of_month", "hour", "minute", "period", "lookback_days"],
  mail: ["email", "recipients"], lang: ["lang"], keep: ["keep"], enabled: ["enabled"],
} as const satisfies Record<string, readonly (keyof ReportScheduleFields)[]>;
type Part = keyof typeof TOGETHER;
type Parts = Record<Part, Partial<ReportScheduleFields>>;
const PART_KEYS: Record<Part, string> = {
  name: "gui_reports_sched_name", what: "gui_reports_col_report", when: "gui_reports_frequency", mail: "gui_reports_email",
  lang: "gui_reports_language", keep: "gui_reports_keep", enabled: "gui_reports_enabled",
};
const partsOf = (f: ReportScheduleFields) => Object.fromEntries(Object.entries(TOGETHER)
  .map(([part, keys]) => [part, Object.fromEntries(keys.map((k) => [k, f[k]]))])) as Parts;
const wholeOf = (parts: Parts) => Object.assign({}, ...Object.values(parts)) as ReportScheduleFields;

/** `mine`, with what only somebody else changed since `before`; asked: the parts both changed, kept as mine. */
function mergeSchedules(mine: ReportScheduleFields, before: ReportScheduleFields, theirs: ReportScheduleFields) {
  const { merged, keys } = mergeChanges(partsOf(mine), partsOf(before), partsOf(theirs));
  return { fields: wholeOf(merged), asked: keys as Part[] };
}

function partText(part: Part, s: ReportScheduleFields): string {
  switch (part) {
    case "name": return s.name;
    case "what": return `${word(TYPE_KEYS, s.report_type)}（${s.formats.map((f) => f.toUpperCase()).join("、")}）`;
    case "when": return `${when(s)}（${s.period === "previous_month" ? t("gui_reports_period_previous_month")
      : t("gui_reports_days", { n: String(s.lookback_days) })}）`;
    case "mail": return s.email ? (s.recipients.join("、") || t("lateral_switch_on")) : t("lateral_switch_off");
    case "lang": return t(s.lang === "zh_TW" ? "gui_reports_language_zh" : s.lang === "en" ? "gui_reports_language_en" : "gui_reports_language_display");
    case "keep": return String(s.keep);
    case "enabled": return t(s.enabled ? "lateral_switch_on" : "lateral_switch_off");
  }
}
type Conflict = { theirs: ReportScheduleFields; revision: number; asked: Part[] };

let opened = 0;

export function Schedules({ catalog }: { catalog: Catalog }) {
  const lang = useLang();
  const navigate = useNavigateHere();  // after a run's answer: not once the user has left
  const [view, setView] = useState<SchedulesView | null>(null);
  const [editing, setEditingState] = useState<Editing | null>(null);
  const editingNow = useRef<Editing | null>(null);
  const setEditing = (next: Editing | null) => { editingNow.current = next; setEditingState(next); };
  const [error, setError] = useState<ApiError | null>(null);
  const [conflict, setConflict] = useState<Conflict | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const [ran, setRan] = useState<{ id: number; name: string } | null>(null);
  const [busy, act] = useAct();
  const list = useRef<HTMLDivElement>(null);
  // where the focus goes once a write is through: the buttons are disabled until then, and a disabled one takes none
  const focusNext = useRef<(() => HTMLElement | null | undefined) | null>(null);
  useEffect(() => {
    if (busy || !focusNext.current) return;
    focusSoon(focusNext.current);
    focusNext.current = null;
  }, [busy]);

  const load = useCallback(async (): Promise<SchedulesView | null> => {
    const env = await call("report_schedules.list");
    if (env.ok && env.data) {
      setView(env.data);
      setError(null);
      return env.data;
    }
    setError(env.error);
    return null;
  }, []);
  useEffect(() => { void load(); }, [load]);
  const typed = useRef<ReportScheduleFields | null>(null);
  const open = (id: string | null, fields: ReportScheduleFields, revision: number, draft: ReportScheduleFields | null = null) => {
    setDeleting(null);
    setConflict(null);
    setError(null);
    setRan(null);
    setEditing({ key: `e${++opened}`, id, fields, draft, revision });
  };
  // "Schedule it" on a report's card (?new=<type>) opens the form on that report, mailed when mail is set up. The
  // address then drops it: a reload or a cancelled form does not open it again. A form being edited is asked about.
  const [params, setParams] = useSearchParamsHere();
  const asked = params.get("new");
  useEffect(() => {
    if (!asked || !view) return;
    if (catalog.entries.some((e) => e.report_type === asked && e.available) && (!editingNow.current || confirmLeave())) {
      open(null, { ...blank(asked), name: word(TYPE_KEYS, asked), email: view.smtp_enabled }, view.revision);
    }
    setParams((now) => { now.delete("new"); return now; }, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [asked, view, catalog, setParams]);

  /** A write at the revision it was read at. The settings file has one revision for everything in it: refused because
   * anything else was saved meanwhile, it is sent again at the new one when this schedule is as it was read
   * (`before`); when the schedule itself was changed, the caller is told (null) with what it is now. */
  async function write(id: string | null, revision: number, before: ReportScheduleFields | null,
    send: (revision: number) => ReturnType<typeof call<"report_schedules.update">>):
    Promise<{ view: SchedulesView } | { theirs: ReportScheduleFields | null; revision: number } | { error: ApiError | null }> {
    let env = await send(revision);
    if (!env.ok && env.error?.code === "stale_revision") {
      const now = await load();
      if (!now) return { error: env.error };
      const theirs = id === null ? null : now.items.find((x) => x.schedule.id === id)?.schedule;
      if (id !== null && !theirs) return { error: { code: "not_found", message_key: "gui_reports_sched_gone", params: {}, field: null } as ApiError };
      if (id === null || (before !== null && theirs && same(fieldsOf(theirs), before))) env = await send(now.revision);
      else return { theirs: theirs ? fieldsOf(theirs) : null, revision: now.revision };
    }
    if (env.ok && env.data) return { view: env.data };
    return { error: env.error };
  }

  /** over: the other save, once "mine" was chosen over it. What only that save changed is kept either way. */
  const save = (fields: ReportScheduleFields, over?: Conflict) => act(async () => {
    const ed = editingNow.current;
    if (!ed) return;
    let sent = over ? mergeSchedules(fields, ed.fields, over.theirs).fields : fields;
    let base = over ? over.theirs : ed.fields;
    const send = (revision: number) => ed.id
      ? call("report_schedules.update", { revision, schedule: sent }, { schedule_id: ed.id })
      : call("report_schedules.create", { revision, schedule: sent });
    let out = await write(ed.id, over?.revision ?? ed.revision, base, send);
    if ("theirs" in out && out.theirs) {
      const { fields: both, asked } = mergeSchedules(sent, base, out.theirs);
      if (asked.length > 0) { setConflict({ theirs: out.theirs, revision: out.revision, asked }); setError(null); return; }
      sent = both;
      base = out.theirs;
      out = await write(ed.id, out.revision, base, send);
    }
    if (!("view" in out)) {
      setError("error" in out ? out.error : { code: "stale_revision", message_key: "gui_reports_sched_changed", params: { name: fields.name }, field: null } as ApiError);
      return;
    }
    const saved = out.view;
    const before = new Set((view?.items ?? []).map((x) => x.schedule.id));
    const id = ed.id ?? saved.items.find((x) => !before.has(x.schedule.id))?.schedule.id ?? null;
    setView(saved);
    setError(null);
    setConflict(null);
    if (editingNow.current?.key !== ed.key) return;  // closed meanwhile
    const now = typed.current ?? fields;
    if (same(now, fields)) {
      setEditing(null);
      announce(t("gui_reports_sched_saved", { name: fields.name }));
      focusNext.current = () => list.current?.querySelector<HTMLElement>(`[data-schedule-id="${id ?? ""}"] [data-role=schedule-edit]`)
        ?? list.current?.querySelector<HTMLElement>("[data-role=schedule-add]");
    } else {
      // What was typed while it was saved stays, still unsaved; the next save is of this schedule, at its revision. The
      // form is drawn again only when the save took something over that the form does not show.
      setEditing({ key: same(sent, fields) ? ed.key : `e${++opened}`, id, fields: sent,
                   draft: mergeSchedules(now, fields, sent).fields, revision: saved.revision });
      announce(t("gui_reports_sched_saved_more", { name: fields.name }));
    }
  });
  /** What both changed as somebody else saved it; the rest of what was typed stays, unsaved. */
  const takeTheirs = (c: Conflict) => {
    const ed = editingNow.current;
    if (!ed || !typed.current) return;
    const mine = partsOf(mergeSchedules(typed.current, ed.fields, c.theirs).fields), other = partsOf(c.theirs);
    for (const part of c.asked) mine[part] = other[part];
    open(ed.id, c.theirs, c.revision, wholeOf(mine));
  };

  const toggle = async (item: ScheduleItem): Promise<boolean> => {
    let ok = false;
    await act(async () => {
      if (!view) return;
      const fields = fieldsOf(item.schedule);
      const out = await write(item.schedule.id, view.revision, fields, (revision) =>
        call("report_schedules.update", { revision, schedule: { ...fields, enabled: !fields.enabled } }, { schedule_id: item.schedule.id }));
      if ("view" in out) { setView(out.view); setError(null); ok = true; }
      else setError("error" in out ? out.error : { code: "stale_revision", message_key: "gui_reports_sched_changed", params: { name: item.schedule.name }, field: null } as ApiError);
    });
    return ok;
  };

  const remove = (item: ScheduleItem) => act(async () => {
    if (!view) return;
    const out = await write(item.schedule.id, view.revision, fieldsOf(item.schedule), (revision) =>
      call("report_schedules.delete", { revision }, { schedule_id: item.schedule.id }));
    setDeleting(null);
    if ("view" in out) {
      setView(out.view);
      setError(null);
      announce(t("gui_reports_sched_deleted", { name: item.schedule.name }));
      focusNext.current = () => list.current?.querySelector<HTMLElement>("[data-role=schedule-add]");
    } else setError("error" in out ? out.error : { code: "stale_revision", message_key: "gui_reports_sched_changed", params: { name: item.schedule.name }, field: null } as ApiError);
  });

  const runNow = (item: ScheduleItem) => act(async () => {
    setRan(null);
    const env = await call("report_schedules.run_now", {}, { schedule_id: item.schedule.id });
    if (!env.ok || !env.data) { setError(env.error); return; }
    setError(null);
    announce(t("gui_reports_sched_ran", { name: item.schedule.name }));
    // an editor opened meanwhile is not taken away: the report is pointed at instead
    if (editingNow.current) setRan({ id: env.data.id, name: item.schedule.name });
    else navigate(`/reports?id=${env.data.id}`);
  });

  if (!view) {
    return error ? (
      <p className="form-error" role="alert" data-role="schedules-error">{t("gui_reports_sched_list_failed")} {t(error.message_key, error.params)}{" "}
        <button type="button" className="btn-quiet" onClick={() => void load()}>{t("btn_try_again")}</button></p>
    ) : <p className="muted">{t("loading")}</p>;
  }
  const first = catalog.entries[0]?.report_type ?? "lateral_posture";
  const conflictBox = conflict && editing && (
    <div className="form-error stack span-all" role="alert" data-role="schedule-conflict">
      <p>{t("conflict_said")}</p>
      <ul className="plain-list">
        {conflict.asked.map((part) => (
          <li key={part}><strong>{t(PART_KEYS[part])}</strong> {t("conflict_theirs")} {partText(part, conflict.theirs)}</li>
        ))}
      </ul>
      <div className="row">
        <button type="button" className="btn-quiet" data-role="schedule-keep-mine" disabled={busy}
          onClick={() => typed.current && void save(typed.current, conflict)}>{t("conflict_keep_mine")}</button>
        <button type="button" className="btn-quiet" data-role="schedule-take-theirs" disabled={busy}
          onClick={() => takeTheirs(conflict)}>{t("conflict_take_theirs")}</button>
      </div>
    </div>
  );
  return (
    <div className="stack" data-role="schedules" ref={list}>
      {!editing && (
        <div className="actions">
          <button type="button" className="btn-primary" data-role="schedule-add" disabled={busy} onClick={() => open(null, blank(first), view.revision)}>
            {t("gui_reports_sched_add")}
          </button>
        </div>
      )}
      {ran && (
        <p className="hint" role="status" data-role="schedule-ran">
          {t("gui_reports_sched_ran", { name: ran.name })} <Link to={`/reports?id=${ran.id}`}>{t("gui_reports_sched_ran_open")}</Link>
        </p>
      )}
      {editing && (
        <Editor key={editing.key} initial={editing.fields} draft={editing.draft} typed={typed} catalog={catalog} smtp={view.smtp_enabled} error={error} busy={busy}
          conflict={conflictBox}
          onSave={(f) => void save(f)} onCancel={() => { setEditing(null); setError(null); setConflict(null); }} />
      )}
      {!editing && error && <p className="form-error" role="alert" data-role="schedule-list-error">{t(error.message_key, error.params)}</p>}
      {view.items.length === 0 ? <p className="muted">{t("gui_reports_sched_none")}</p> : (
        <div className="table-wrap">
          <table className="table" data-role="schedule-list" data-narrow="cards">
            <thead>
              <tr>
                <th>{t("gui_reports_sched_name")}</th><th>{t("gui_reports_col_report")}</th><th>{t("gui_reports_frequency")}</th>
                <th>{t("gui_reports_next_run")}</th><th>{t("gui_reports_last_result")}</th><th>{t("gui_reports_enabled")}</th>
                <th><span className="sr-only">{t("table_actions")}</span></th>
              </tr>
            </thead>
            <tbody>
              {view.items.map((item) => {
                const s = item.schedule;
                const locked = editing !== null || busy;  // an editor open, or a write under way: nothing else starts
                return (
                  <tr key={s.id} data-schedule-id={s.id}>
                    <td data-label={t("gui_reports_sched_name")}><strong>{s.name}</strong></td>
                    <td data-label={t("gui_reports_col_report")}><div>
                      {word(TYPE_KEYS, s.report_type)}
                      <div className="hint">{s.period === "previous_month" ? t("gui_reports_period_previous_month")
                        : t("gui_reports_days", { n: String(s.lookback_days) })}</div>
                      <FilterSummary value={s.filter} />
                    </div></td>
                    <td data-label={t("gui_reports_frequency")}><div>{when(s)}{s.email && <div className="hint">{t("gui_reports_email")}</div>}</div></td>
                    <td data-label={t("gui_reports_next_run")}>{item.next_run ? formatTime(item.next_run, lang) : t("gui_reports_disabled")}</td>
                    <td data-label={t("gui_reports_last_result")}><div>
                      {item.last_status ? (
                        <Link to={`/reports?id=${item.last_report_id ?? ""}`} aria-label={t("gui_reports_sched_last_of", { name: s.name, status: word(STATUS_KEYS, item.last_status) })}>
                          <span className="badge" data-tone={STATUS_TONES[item.last_status]}>{word(STATUS_KEYS, item.last_status)}</span>
                        </Link>
                      ) : t("gui_reports_never_run")}
                      {item.consecutive_failures > 1 && (
                        <div className="hint">{t("gui_reports_failures", { n: String(item.consecutive_failures) })}</div>
                      )}
                    </div></td>
                    <td data-label={t("gui_reports_enabled")}><Switch label={t("gui_reports_enabled_of", { name: s.name })} name="schedule_enabled" checked={s.enabled}
                      disabled={editing !== null || busy} onChange={() => toggle(item)} /></td>
                    <td className="nowrap">
                      {deleting === s.id ? (
                        <Confirm role="schedule-delete-confirm" busy={busy} text={t("gui_reports_schedule_delete_confirm", { name: s.name })}
                          action={t("gui_reports_schedule_delete")} onConfirm={() => void remove(item)}
                          onCancel={() => { setDeleting(null); focusSoon(() => list.current?.querySelector<HTMLElement>(`[data-schedule-id="${s.id}"] [data-role=schedule-delete]`)); }} />
                      ) : <>
                        <button type="button" className="btn-quiet" data-role="schedule-run" disabled={locked} aria-busy={busy || undefined}
                          aria-label={t("gui_reports_run_now_of", { name: s.name })} onClick={() => void runNow(item)}>{t("gui_reports_run_now")}</button>
                        <button type="button" className="btn-quiet" data-role="schedule-edit" disabled={locked}
                          aria-label={t("gui_reports_edit_of", { name: s.name })} onClick={() => open(s.id, fieldsOf(s), view.revision)}>{t("btn_edit")}</button>
                        <button type="button" className="btn-danger" data-role="schedule-delete" disabled={locked}
                          aria-label={t("gui_reports_delete_of", { name: s.name })} onClick={() => setDeleting(s.id)}>{t("gui_reports_delete")}</button>
                      </>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
