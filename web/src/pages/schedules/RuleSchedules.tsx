// Rule scheduling (UI redesign spec §4.5, sample 05): enable or disable an active PCE rule or rule set by a weekly
// window or an expiry; the engine checks every five minutes and provisions with the write key.
//
// A schedule switches firewall policy at the time it names, so the page is strict about which time that is and about
// what was confirmed: a new schedule is in the display zone and says so, one made elsewhere keeps its own zone (also
// while edited), a time the zone skips is said to be none, and an edit or a delete is refused when somebody else has
// changed the schedule since it was opened (6.31.0 review A14, A48–A50, C27).
import "./schedules.css";

import { type FormEvent, type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { type ApiError, call } from "../../api/client";
import type {
  DeleteResult, Expiry, RuleSchedulesView, RunView, ScheduleView, TargetHit, WeekRow, Weekly,
} from "../../api/generated";
import { Confirm } from "../../components/Confirm";
import { FieldError, fieldError } from "../../components/FieldError";
import { DataTable, DetailPane, KpiStrip, PageHead, Panel, Tag, shortTime } from "../../components/ui";
import { t, useLang } from "../../i18n";
import { announce } from "../../shell/announce";
import { focusSoon } from "../../shell/focus";
import { registerNav } from "../../shell/nav";
import { useAct, useLatest } from "../../shell/requests";
import { confirmLeave, useUnsavedChanges } from "../../shell/unsaved";
import { formatTime, formatTimeSeconds, zoneName } from "../../time";
import { endDays, fromLocalIn, sameClock, skippedDate, toLocalIn } from "./zoned";

type Day = "mon" | "tue" | "wed" | "thu" | "fri" | "sat" | "sun";
const DAYS: Day[] = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
const DAY_KEYS: Record<Day, string> = {
  mon: "rs_day_mon", tue: "rs_day_tue", wed: "rs_day_wed", thu: "rs_day_thu", fri: "rs_day_fri", sat: "rs_day_sat",
  sun: "rs_day_sun",
};
const ACTION_KEYS: Record<string, string> = {
  enable: "rs_run_enable", disable: "rs_run_disable", expire: "rs_run_expire", skip_draft: "rs_run_skip_draft",
  draft_enable: "rs_run_draft_enable", draft_disable: "rs_run_draft_disable", draft_expire: "rs_run_draft_expire",
  not_found: "rs_run_not_found", error: "rs_run_error", note: "rs_run_note", note_cleared: "rs_run_note_cleared",
};
const RESULT_KEYS: Record<string, string> = { ok: "rs_result_ok", failed: "rs_result_failed", skipped: "rs_result_skipped" };
const LIVE_KEYS: Record<string, string> = { enabled: "rs_live_enabled", disabled: "rs_live_disabled", unknown: "rs_live_unknown" };
const PREVIEW_KEYS: Record<string, string> = {
  rs_preview_weekly_enable: "rs_preview_weekly_enable", rs_preview_weekly_disable: "rs_preview_weekly_disable",
  rs_preview_expiry: "rs_preview_expiry",
};
const OUTCOME_KEYS: Record<string, string> = {
  switched: "rs_check_switched", failed: "rs_check_failed", skipped: "rs_check_skipped", none: "rs_check_none",
};
const REFRESH_MS = 60_000;

function word(map: Record<string, string>, value: string): string {
  const key = map[value];
  return key ? t(key) : value;
}

function runDetail(value: string): string {
  const keys: Record<string, string> = {
    rs_detail_draft_only: "rs_detail_draft_only", draft_only: "rs_detail_draft_only",
    draft_pending: "rs_detail_draft_pending", no_write_key: "rs_detail_no_write_key",
    pce_switched: "rs_detail_pce_switched",
  };
  const translate = (detail: string): string => {
    if (keys[detail]) return t(keys[detail] ?? detail);
    const needs = "needs unprovisioned objects: ";
    if (detail.startsWith(needs)) return t("rs_detail_needs_unprovisioned", { objects: detail.slice(needs.length) });
    const remains = detail.match(/^draft change remains \(put back refused: (.*)\); needs unprovisioned objects: (.*)$/s);
    if (remains) return t("rs_detail_draft_remains", { detail: remains[1] ?? "", objects: remains[2] ?? "" });
    const note = "note not cleared: HTTP ";
    if (detail.startsWith(note)) return t("rs_detail_note_not_cleared", { detail: detail.slice(note.length) });
    return detail;
  };
  const separator = value.indexOf("; ");
  if (separator >= 0 && value.slice(0, separator).startsWith("by ")) {
    return `${value.slice(0, separator)}; ${translate(value.slice(separator + 2))}`;
  }
  return translate(value);
}

function daysText(days: readonly string[]): string {
  return DAYS.filter((d) => days.includes(d)).map((d) => t(DAY_KEYS[d])).join("");
}

/** What a schedule switches, as every sentence about it names it (a rule's number repeats across rule sets). */
function targetName(s: { is_ruleset: boolean; name: string; ruleset_name: string }): string {
  return s.is_ruleset ? t("rs_whole_ruleset", { name: s.name }) : `${s.name} · ${s.ruleset_name}`;
}

/** The sentence a plan reads as, from the same key and parameters the server gives (domain/rule_schedule.preview). */
function previewText(key: string, params: Record<string, string>, provision = true): string {
  const p = { ...params };
  if (p.days !== undefined) p.days = daysText(p.days.split(","));
  if (p.next_day !== undefined) p.next_day = p.next_day === "1" ? t("rs_next_day") : "";
  if (!provision) {
    if (key === "rs_preview_weekly_enable") return t("rs_preview_weekly_enable_draft", p);
    if (key === "rs_preview_weekly_disable") return t("rs_preview_weekly_disable_draft", p);
    return t("rs_preview_expiry_draft", p);
  }
  return t(PREVIEW_KEYS[key] ?? "rs_preview_expiry", p);
}

function weeklyOf(s: ScheduleView): Weekly | null {
  return "days" in s.plan ? s.plan : null;
}

/** A plan in words, in its own zone; the zone named when it is not the display zone. */
function planText(plan: Weekly | Expiry): string {
  const other = !sameClock(plan.timezone, zoneName());
  if ("days" in plan) {
    const text = `${daysText(plan.days)} ${plan.start}–${plan.end}`;
    return other ? `${text}（${plan.timezone}）` : text;
  }
  const text = t("rs_type_expiry_text", { at: formatTime(plan.expire_at) });
  return other ? `${text}（${toLocalIn(plan.expire_at, plan.timezone).replace("T", " ")} ${plan.timezone}）` : text;
}

function modeText(provision: boolean): string {
  return t(provision ? "rs_mode_provision" : "rs_mode_draft");
}

/** This week's windows, on the display zone's days (the server places them where the engine switches: a schedule in
 * another zone, or across that zone's midnight, falls where it happens). Solid enables, striped disables; the words
 * beside each row say it too. */
function Week({ items, week, zone }: { items: ScheduleView[]; week: WeekRow[]; zone: string }) {
  const byId = new Map(items.map((s) => [s.id, s]));
  const rows = week.flatMap((w) => {
    const s = byId.get(w.schedule_id);
    const plan = s ? weeklyOf(s) : null;
    return s && plan ? [{ s, plan, bars: w.bars }] : [];
  });
  if (rows.length === 0) return <p className="muted">{t("rs_week_none")}</p>;
  return (
    <div className="rs-week" data-role="rs-week">
      <div className="rs-week-row rs-week-head" aria-hidden="true"><span />{DAYS.map((d) => <span key={d}>{t(DAY_KEYS[d])}</span>)}</div>
      {rows.map(({ s, plan, bars }) => {
        const enable = plan.action === "enable_in_window";
        const said = bars.map((b) => `${t(DAY_KEYS[b.day])} ${b.start}–${b.end}`).join("、");
        return (
          <div key={s.id} className="rs-week-row" data-role="rs-week-row" data-id={s.id}>
            <span className="rs-week-name" title={s.summary}>
              <span>{targetName(s)}</span>
              <span className="rs-week-what" data-action={enable ? "enable" : "disable"}>
                {t(enable ? "rs_enable_in_window" : "rs_disable_in_window")}
                {!sameClock(plan.timezone, zone) && <> · {t("rs_week_own_zone", { zone: plan.timezone, at: `${daysText(plan.days)} ${plan.start}–${plan.end}` })}</>}
              </span>
              <span className="sr-only">{said || t("rs_week_none_this_week")}</span>
            </span>
            {DAYS.map((d) => (
              <span key={d} className="rs-week-cell" aria-hidden="true">
                {bars.filter((b) => b.day === d).map((b) => (
                  <i key={`${b.start}-${b.end}`} data-action={enable ? "enable" : "disable"} data-bar={`${b.start}-${b.end}`}
                     title={`${t(DAY_KEYS[b.day])} ${b.start}–${b.end}`} style={{ left: `${b.left}%`, width: `${b.width}%` }} />
                ))}
              </span>
            ))}
          </div>
        );
      })}
      <p className="hint" data-role="rs-week-legend">{t("rs_week_legend", { zone })}</p>
    </div>
  );
}

// ── the plan being written ───────────────────────────────────────────

interface Fields {
  kind: "weekly" | "expiry";
  days: Day[];
  start: string;
  end: string;
  action: "enable_in_window" | "disable_in_window";
  expireAt: string;  // as the box shows it, in the plan's zone
  provision: boolean;
}

const OFFICE: Fields = { kind: "weekly", days: ["mon", "tue", "wed", "thu", "fri"], start: "09:00", end: "18:00",
  action: "enable_in_window", expireAt: "", provision: false };

function fieldsOf(plan: Weekly | Expiry, provision: boolean): Fields {
  if ("days" in plan) {
    return { kind: "weekly", days: DAYS.filter((d) => plan.days.includes(d)), start: plan.start, end: plan.end,
      action: plan.action, expireAt: "", provision };
  }
  return { ...OFFICE, kind: "expiry", expireAt: toLocalIn(plan.expire_at, plan.timezone), provision };
}

/** What "I changed this" is about: the fields of the kind chosen, and the mode. */
function keyOf(f: Fields): string {
  const days = DAYS.filter((d) => f.days.includes(d));
  return JSON.stringify(f.kind === "weekly"
    ? { kind: f.kind, days, start: f.start, end: f.end, action: f.action, provision: f.provision }
    : { kind: f.kind, expireAt: f.expireAt, provision: f.provision });
}

interface Built {
  plan: Weekly | Expiry | null;  // null: not one yet (no day, the same start and end, no time, a skipped time)
  expireLocal: string | null;    // an expiry as typed, for the server to read in the plan's zone
  skipped: boolean;
}

/** The plan to send. An expiry not touched is sent as it is kept (to the second), never as read back from the box. */
function build(f: Fields, zone: string, base: Weekly | Expiry | null): Built {
  if (f.kind === "weekly") {
    const ok = f.days.length > 0 && f.start !== "" && f.end !== "" && f.start !== f.end;
    return { plan: ok ? { kind: "weekly", days: DAYS.filter((d) => f.days.includes(d)) as Weekly["days"], start: f.start,
      end: f.end, timezone: zone, action: f.action } : null, expireLocal: null, skipped: false };
  }
  if (base && "expire_at" in base && base.timezone === zone && f.expireAt === toLocalIn(base.expire_at, zone)) {
    return { plan: base, expireLocal: null, skipped: false };
  }
  if (!f.expireAt) return { plan: null, expireLocal: null, skipped: false };
  const at = fromLocalIn(f.expireAt, zone);
  return at ? { plan: { kind: "expiry", expire_at: at, timezone: zone }, expireLocal: f.expireAt.slice(0, 16), skipped: false }
    : { plan: null, expireLocal: null, skipped: true };
}

/** The editor's fields, in `zone`. */
function PlanFields({ fields, set, zone, built }: {
  fields: Fields; set: (change: Partial<Fields>) => void; zone: string; built: Built;
}) {
  const display = zoneName();
  const other = !sameClock(zone, display);
  const skippedError: ApiError | null = built.skipped
    ? { code: "time_skipped", message_key: "rs_err_time_skipped", field: "expire_at",
      params: { at: fields.expireAt.replace("T", " "), zone } }
    : null;
  const weeklySkip = fields.kind === "weekly"
    ? ([{ hhmm: fields.start, days: fields.days }, { hhmm: fields.end, days: endDays(fields.days, fields.start, fields.end) }]
      .map(({ hhmm, days }) => ({ hhmm, date: skippedDate(days, hhmm, zone) }))
      .find((x) => x.date !== null) ?? null)
    : null;
  const instant = built.plan && "expire_at" in built.plan ? built.plan.expire_at : null;
  const preview = built.plan
    ? "days" in built.plan
      ? previewText(built.plan.action === "enable_in_window" ? "rs_preview_weekly_enable" : "rs_preview_weekly_disable",
        { days: built.plan.days.join(","), start: built.plan.start, end: built.plan.end,
          next_day: built.plan.start > built.plan.end ? "1" : "0" }, fields.provision)
      : previewText("rs_preview_expiry", { at: toLocalIn(built.plan.expire_at, zone).replace("T", " "), timezone: zone },
        fields.provision)
    : "";
  const noEnter = (e: { key: string; preventDefault: () => void }) => { if (e.key === "Enter") e.preventDefault(); };
  return (
    <>
      <div className="chips-row" role="group" aria-label={t("rs_col_type")}>
        <button type="button" className="chip-btn" aria-pressed={fields.kind === "weekly"} onClick={() => set({ kind: "weekly" })}>{t("rs_type_weekly")}</button>
        <button type="button" className="chip-btn" aria-pressed={fields.kind === "expiry"} onClick={() => set({ kind: "expiry" })}>{t("rs_type_expiry")}</button>
      </div>
      {other && <p className="hint" data-role="rs-own-zone">{t("rs_own_zone", { zone, display })}</p>}
      {fields.kind === "weekly" ? (
        <>
          <div className="chips-row" role="group" aria-label={t("rs_days")}>
            {DAYS.map((d) => (
              <label key={d} className="check">
                <input type="checkbox" name={`rs_day_${d}`} checked={fields.days.includes(d)} onKeyDown={noEnter}
                       onChange={(e) => set({ days: e.target.checked ? [...fields.days, d] : fields.days.filter((x) => x !== d) })} />
                {t(DAY_KEYS[d])}
              </label>
            ))}
          </div>
          <div className="row">
            <label>{t("rs_start")}<input type="time" name="rs_start" value={fields.start} onChange={(e) => set({ start: e.target.value })} /></label>
            <label>{t("rs_end")}<input type="time" name="rs_end" value={fields.end} onChange={(e) => set({ end: e.target.value })} /></label>
            <span className="hint" data-role="rs-zone">{fields.start > fields.end ? t("rs_across_midnight", { zone }) : t("rs_in_zone", { zone })}</span>
          </div>
          {weeklySkip?.date && (
            <p className="hint" data-role="rs-weekly-skipped">
              {t("rs_weekly_skipped", { date: weeklySkip.date, at: weeklySkip.hhmm, zone })}
            </p>
          )}
          <div className="row" role="radiogroup" aria-label={t("rs_col_action")}>
            <label className="check"><input type="radio" name="rs_action" checked={fields.action === "enable_in_window"}
              onChange={() => set({ action: "enable_in_window" })} />{t("rs_enable_in_window")}</label>
            <label className="check"><input type="radio" name="rs_action" checked={fields.action === "disable_in_window"}
              onChange={() => set({ action: "disable_in_window" })} />{t("rs_disable_in_window")}</label>
          </div>
        </>
      ) : (
        <div className="stack">
          <label>{t("rs_expire_at", { zone })}
            <input type="datetime-local" name="rs_expire_at" value={fields.expireAt}
                   onChange={(e) => set({ expireAt: e.target.value })} {...fieldError("expire_at", skippedError)} />
          </label>
          <FieldError name="expire_at" error={skippedError} />
          {instant && new Date(instant).getTime() <= Date.now() && <p className="hint" data-role="rs-expiry-past">{t("rs_expiry_past")}</p>}
          {instant && other && (
            <p className="hint" data-role="rs-expiry-display">{t("rs_expiry_in_display", { at: formatTime(instant), zone: display })}</p>
          )}
        </div>
      )}
      <label className="check"><input type="checkbox" name="rs_provision" checked={fields.provision} onKeyDown={noEnter}
        onChange={(e) => set({ provision: e.target.checked })} />{t("rs_provision_when")}</label>
      <p className="hint">{t("rs_provision_hint")}</p>
      {preview && <p data-role="rs-preview">{t("rs_preview_label")}{preview}{t("rs_preview_note")}</p>}
    </>
  );
}

/** The fields, and a ref that always holds them as they are now (what an answer is compared with). */
function useFields(initial: Fields): [Fields, (change: Partial<Fields>) => void, (next: Fields) => void, { current: Fields }] {
  const [fields, setFields] = useState(initial);
  const now = useRef(fields);
  now.current = fields;
  const set = useCallback((change: Partial<Fields>) => setFields((f) => ({ ...f, ...change })), []);
  return [fields, set, setFields, now];
}

// ── a new schedule ───────────────────────────────────────────────────

function NewSchedule({ writeKey, unread, onCreated }: {
  writeKey: boolean;
  /** The schedules there are have not been read: none is added on top of what may already be there. */
  unread: boolean;
  /** draft: what was typed after Create was pressed (not sent): the editor of the new schedule takes it up. */
  onCreated: (item: ScheduleView, draft: Fields | null) => void;
}) {
  const [zone] = useState(zoneName);  // the display zone as the form opened; named beside every box
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<TargetHit[] | null>(null);
  const [limited, setLimited] = useState(false);
  const [found, setFound] = useState<{ pce_url: string; org_id: string } | null>(null);
  const latestSearch = useLatest();
  const [target, setTarget] = useState<TargetHit | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [fields, set, , now] = useFields(OFFICE);
  const [busy, act] = useAct();
  const built = build(fields, zone, null);
  useUnsavedChanges(target !== null || keyOf(fields) !== keyOf(OFFICE));

  async function search(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setTarget(null);  // a new search: the earlier pick is no longer on screen (Codex review of plan B)
    setHits(null);
    const latest = latestSearch();
    const env = await call("rule_schedules.targets", undefined, undefined, { q });
    if (!latest()) return;  // a newer search was sent: this answer is not on screen (review round 2)
    if (env.ok && env.data) {
      setHits(env.data.items);
      setLimited(env.data.limited);
      setFound({ pce_url: env.data.pce_url ?? "", org_id: env.data.org_id ?? "" });
      announce(env.data.limited ? t("rs_targets_limited", { n: String(env.data.items.length) })
        : env.data.items.length === 0 ? t("rs_targets_none") : t("rs_targets_found", { n: String(env.data.items.length) }));
    } else setError(env.error);
  }

  // a pending draft holds a schedule that provisions (its whole rule set would go live): said beside the target
  const held = fields.provision && Boolean(target?.draft_pending);
  const valid = target !== null && built.plan !== null;

  const create = () => act(async () => {
    if (!target || !built.plan) return;
    const sent = keyOf(fields);
    setError(null);
    const env = await call("rule_schedules.create", { href: target.href, plan: built.plan, name: target.name,
      ruleset_name: target.ruleset_name, summary: target.summary, pce_url: found?.pce_url ?? "", org_id: found?.org_id ?? "",
      provision: fields.provision, expire_local: built.expireLocal });
    if (env.ok && env.data) {
      announce(t("rs_created", { name: targetName(env.data) }));
      onCreated(env.data, keyOf(now.current) === sent ? null : now.current);
    } else {
      setError(env.error);
      if (env.error) announce(t(env.error.message_key, env.error.params));
    }
  });

  return (
    <div className="stack" data-role="rs-new">
      <h2 tabIndex={-1}>{t("rs_new_title")}</h2>
      {unread && <p className="hint" data-role="rs-new-unread">{t("rs_new_unread")}</p>}
      <form className="row" onSubmit={(e) => void search(e)}>
        <label className="block">
          {t("rs_target_search")}
          <input name="rs_q" type="search" value={q} maxLength={200} onChange={(e) => setQ(e.target.value)} disabled={!writeKey || unread} />
        </label>
        <button type="submit" className="btn-quiet" disabled={!writeKey || unread || !q.trim()}>{t("rs_search")}</button>
      </form>
      {hits && limited && <p className="notice" data-role="rs-targets-limited">{t("rs_targets_limited", { n: String(hits.length) })}</p>}
      {hits && (hits.length === 0 ? (!limited && <p className="muted">{t("rs_targets_none")}</p>) : (
        <ul className="plain-list rs-targets" data-role="rs-targets" aria-label={t("rs_target_search")}>
          {hits.map((h) => {
            // a pending draft holds only a schedule that provisions: a draft-only one never takes it live
            const why = h.draft_pending && fields.provision ? t("rs_target_draft") : h.scheduled ? t("rs_target_scheduled") : null;
            return (
              <li key={h.href}>
                <label className="check">
                  <input type="radio" name="rs_target" disabled={why !== null} checked={target?.href === h.href}
                         onChange={() => setTarget(h)} />
                  <span>{targetName(h)}</span>
                  <Tag tone={h.enabled ? "ok" : "muted"}>{h.enabled ? t("rs_live_enabled") : t("rs_live_disabled")}</Tag>
                </label>
                <div className="hint">{h.summary}</div>
                {why && <div className="hint" data-role="rs-target-why">{why}</div>}
              </li>
            );
          })}
        </ul>
      ))}
      {target && (
        <>
          <PlanFields fields={fields} set={set} zone={zone} built={built} />
          <div className="actions">
            <button type="button" className="btn-primary" disabled={!valid || !writeKey || held || unread}
                    aria-busy={busy || undefined} onClick={() => void create()}>
              {t("rs_create")}
            </button>
          </div>
        </>
      )}
      {error && <p className="form-error" data-role="rs-error" role="alert">{t(error.message_key, error.params)}</p>}
    </div>
  );
}

// ── an existing schedule ─────────────────────────────────────────────

/** 5.x edited a schedule in place: the new plan's note is written to the PCE first (as a new schedule's is). The plan
 * stays in the schedule's own zone. latest: the schedule as last read ("gone": no longer listed); when somebody else
 * saved it meanwhile, both versions are shown and the editor picks. */
function EditSchedule({ schedule, latest, draft, writeKey, onDone, onRefresh }: {
  schedule: ScheduleView; latest: ScheduleView | "gone" | null; draft: Fields | null; writeKey: boolean;
  onDone: () => void; onRefresh: () => void;
}) {
  const [base, setBase] = useState(schedule);
  const zone = base.plan.timezone;
  const [fields, set, reset, now] = useFields(draft ?? fieldsOf(schedule.plan, schedule.provision));
  const [error, setError] = useState<ApiError | null>(null);
  const [keptAfterSave, setKeptAfterSave] = useState(Boolean(draft));
  const [busy, act] = useAct();
  // versions this editor has itself moved past (its own saves): a list read before one is not someone else's change
  const passed = useRef(new Set<string>());
  const dirty = keyOf(fields) !== keyOf(fieldsOf(base.plan, base.provision));
  useUnsavedChanges(dirty);
  const built = build(fields, zone, base.plan);

  const theirs = latest && latest !== "gone" && latest.revision !== base.revision && !passed.current.has(latest.revision)
    ? latest : null;
  // nothing typed: their version is simply the one shown
  useEffect(() => {
    if (theirs && !dirty && !busy) {
      setBase(theirs);
      reset(fieldsOf(theirs.plan, theirs.provision));
      announce(t("rs_edit_updated", { name: targetName(theirs) }));
    }
  }, [theirs, dirty, busy, reset]);
  const conflict = theirs && dirty ? theirs : null;

  const takeTheirs = (v: ScheduleView) => {
    setBase(v);
    reset(fieldsOf(v.plan, v.provision));
    setError(null);
    focusSoon("[data-role=rs-edit] h2");
  };
  const keepMine = (v: ScheduleView) => {
    passed.current.add(base.revision);
    setBase(v);  // to be saved over theirs: the save now names their version
    setError(null);
    focusSoon("[data-role=rs-edit-save]");
  };

  const save = () => act(async () => {
    if (!built.plan) return;
    const sent = keyOf(fields);
    setError(null);
    const env = await call("rule_schedules.update", { plan: built.plan, provision: fields.provision, revision: base.revision,
      expire_local: built.expireLocal }, { schedule_id: String(base.id) });
    if (env.ok && env.data) {
      passed.current.add(base.revision);
      setBase(env.data);
      announce(t("rs_edit_saved", { name: targetName(env.data) }));
      if (keyOf(now.current) === sent) onDone();
      else setKeptAfterSave(true);  // typed during the save: kept on the page, and still not saved
    } else {
      setError(env.error);
      if (env.error) announce(t(env.error.message_key, env.error.params));
      if (env.error?.code === "changed") onRefresh();
    }
  });

  const cancel = () => {
    if (dirty && !confirmLeave()) return;
    onDone();
  };

  return (
    <div className="stack" data-role="rs-edit">
      <h2 tabIndex={-1}>{t("rs_edit_title")}</h2>
      <p>{targetName(base)}</p>
      <p className="hint">{base.summary}</p>
      {keptAfterSave && dirty && <p className="notice" role="status" data-role="rs-kept">{t("rs_edit_kept")}</p>}
      {latest === "gone" && <p className="form-error" role="alert" data-role="rs-gone">{t("rs_edit_gone")}</p>}
      {conflict && (
        <div className="notice rs-conflict" role="alert" data-role="rs-conflict">
          <p>{t("rs_conflict_intro")}</p>
          <dl className="rs-conflict-list">
            <dt>{t("rs_conflict_theirs")}</dt>
            <dd data-role="rs-conflict-theirs">{planText(conflict.plan)} · {modeText(conflict.provision)}</dd>
            <dt>{t("rs_conflict_mine")}</dt>
            <dd data-role="rs-conflict-mine">{built.plan ? planText(built.plan) : "—"} · {modeText(fields.provision)}</dd>
          </dl>
          <div className="actions">
            <button type="button" className="btn-quiet" data-role="rs-take-theirs" onClick={() => takeTheirs(conflict)}>{t("rs_conflict_take_theirs")}</button>
            <button type="button" className="btn-quiet" data-role="rs-keep-mine" onClick={() => keepMine(conflict)}>{t("rs_conflict_keep_mine")}</button>
          </div>
        </div>
      )}
      <PlanFields fields={fields} set={set} zone={zone} built={built} />
      <div className="actions">
        <button type="button" className="btn-primary" data-role="rs-edit-save" aria-busy={busy || undefined}
                disabled={!built.plan || !writeKey || conflict !== null || latest === "gone"} onClick={() => void save()}>
          {t("rs_edit_save")}
        </button>
        <button type="button" className="btn-quiet" data-role="rs-edit-cancel" onClick={cancel}>{t("btn_cancel")}</button>
      </div>
      {error && <p className="form-error" data-role="rs-error" role="alert">{t(error.message_key, error.params)}</p>}
    </div>
  );
}

// ── the page ─────────────────────────────────────────────────────────

/** What the PCE is asked to do when a schedule goes: said before it goes. */
function deleteText(s: ScheduleView, writeKey: boolean): string {
  const name = targetName(s);
  if (!writeKey) return t("rs_delete_ask_no_key", { name });
  return t(s.provision ? "rs_delete_ask_provision" : "rs_delete_ask_draft", { name });
}

function deletedText(name: string, d: DeleteResult): string {
  if (!d.note_cleared) return t("rs_deleted_note_kept", { name, detail: d.detail ? runDetail(d.detail) : "—" });
  if (d.provisioned) return t("rs_deleted_ok", { name });
  return t(d.detail === "draft_only" ? "rs_deleted_note_draft_only" : "rs_deleted_note_draft", { name });
}

function Retry({ children, onRetry, role }: { children: ReactNode; onRetry: () => void; role: string }) {
  return (
    <p className="form-error" role="alert" data-role={role}>
      {children} <button type="button" className="btn-quiet" onClick={onRetry}>{t("btn_try_again")}</button>
    </p>
  );
}

export function RuleSchedules() {
  const lang = useLang();
  const [view, setView] = useState<RuleSchedulesView | null>(null);
  const [loadError, setLoadError] = useState<ApiError | null>(null);
  const [runs, setRuns] = useState<RunView[] | null>(null);
  const [runsError, setRunsError] = useState<ApiError | null>(null);
  // an action's own failure: a list read afterwards does not take it away
  const [opError, setOpError] = useState<{ name: string; error: ApiError } | null>(null);
  const [result, setResult] = useState<{ role: string; text: string } | null>(null);
  // the schedule asked about, as it was when asked: a re-read under the open question does not change what is deleted
  const [deleting, setDeleting] = useState<{ id: number; revision: string } | null>(null);
  const [editing, setEditing] = useState<{ item: ScheduleView; draft: Fields | null; n: number } | null>(null);
  const [newKey, setNewKey] = useState(0);
  const [checking, setChecking] = useState<number | null>(null);
  const [acting, act] = useAct();
  const latestList = useLatest();
  const latestRuns = useLatest();

  const load = useCallback(async () => {
    const list = latestList();
    const history = latestRuns();
    const [env, r] = await Promise.all([call("rule_schedules.list"), call("rule_schedules.runs")]);
    if (list()) {
      if (env.ok && env.data) {
        setView(env.data);
        setLoadError(null);
      } else setLoadError(env.error);
    }
    if (history()) {
      if (r.ok && r.data) {
        setRuns(r.data.items);
        setRunsError(null);
      } else {
        setRuns(null);  // an older history under newer states would read as this one
        setRunsError(r.error);
      }
    }
  }, [latestList, latestRuns]);
  useEffect(() => {
    void load();
    // the engine switches every five minutes: what the page shows is read again (an editor open is not touched)
    const timer = window.setInterval(() => { if (!document.hidden) void load(); }, REFRESH_MS);
    const back = () => void load();  // the connection is back: read again, rather than stay on the error
    window.addEventListener("online", back);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("online", back);
    };
  }, [load]);

  const writeKey = view?.overview.write_key ?? false;

  const begin = () => {
    setOpError(null);
    setResult(null);
  };
  const failed = (s: ScheduleView, error: ApiError | null) => {
    if (!error) return;
    setOpError({ name: targetName(s), error });
    announce(`${targetName(s)}：${t(error.message_key, error.params)}`);
  };

  const pause = (s: ScheduleView) => act(async () => {
    begin();
    const id = { schedule_id: String(s.id) };
    const env = s.paused ? await call("rule_schedules.resume", {}, id) : await call("rule_schedules.pause", {}, id);
    if (env.ok && env.data) announce(t(env.data.paused ? "rs_paused_said" : "rs_resumed_said", { name: targetName(s) }));
    else failed(s, env.error);
    await load();
  });

  const checkNow = (s: ScheduleView) => act(async () => {
    begin();
    setChecking(s.id);
    const env = await call("rule_schedules.check", {}, { schedule_id: String(s.id) });
    setChecking(null);
    if (env.ok && env.data) {
      // the mode the check ran in: somebody may have switched it since this page read it (A15)
      const draft = !env.data.provision;
      const text = t(draft && env.data.outcome === "switched" ? "rs_check_draft_changed"
        : OUTCOME_KEYS[env.data.outcome] ?? "rs_check_none", { name: targetName(env.data.item ?? s) });
      setResult({ role: "rs-checked", text });
      announce(text);
    } else failed(s, env.error);
    await load();
  });

  const remove = (s: ScheduleView) => act(async () => {
    begin();
    const env = await call("rule_schedules.delete", undefined, { schedule_id: String(s.id) },
      { revision: deleting?.id === s.id ? deleting.revision : s.revision });
    setDeleting(null);
    let next: string;
    if (env.ok && env.data) {
      const text = deletedText(targetName(s), env.data);
      setResult({ role: "rs-deleted", text });
      announce(text);
      next = "[data-role=rs-deleted]";
    } else {
      failed(s, env.error?.code === "changed" ? { ...env.error, message_key: "rs_err_changed_delete" } : env.error);
      next = `[data-role=rs-delete][data-id="${s.id}"]`;
    }
    await load();
    focusSoon(next);  // once the list is drawn again: the row asked about is gone, or still there
  });

  const openEdit = (s: ScheduleView) => {
    if (editing?.item.id === s.id) {
      focusSoon("[data-role=rs-edit] h2");
      return;
    }
    if (!confirmLeave()) return;  // the editor open now (or the new schedule) has changes
    setEditing((was) => ({ item: s, draft: null, n: (was?.n ?? 0) + 1 }));
    focusSoon("[data-role=rs-edit] h2");
  };
  const shownEditor = useRef(editing);
  shownEditor.current = editing;
  const closeEdit = (id: number, n: number) => {
    if (shownEditor.current?.n !== n) return;  // a late answer: another editor is open now, and stays
    setEditing(null);
    void load();
    focusSoon(() => document.querySelector<HTMLElement>(`[data-role=rs-edit-open][data-id="${id}"]`)
      ?? document.querySelector<HTMLElement>("[data-role=rs-new] h2"));
  };
  const created = (item: ScheduleView, draft: Fields | null) => {
    void load();
    if (shownEditor.current !== null) return;  // an editor was opened meanwhile: the answer does not replace it
    if (draft) {
      setEditing((was) => ({ item, draft, n: (was?.n ?? 0) + 1 }));
      focusSoon("[data-role=rs-edit] h2");
    } else {
      setNewKey((k) => k + 1);  // a fresh form: Draft only again, office hours again
      focusSoon("[data-role=rs-new] h2");
    }
  };

  const o = view?.overview;
  const unread = loadError ? null : undefined;  // KpiItem: null is said with its reason, undefined is "Loading…"
  const latestEdited = editing && view ? view.items.find((i) => i.id === editing.item.id) ?? "gone" : null;
  return (
    <section className="page" data-role="rule-schedules">
      <PageHead title={t("nav_rule_schedules")} purpose={t("purpose_rule_schedules")}>
        <Link to="/rule-schedules/rulesets" data-role="rs-browse-rulesets">{t("rs_browse_rulesets")}</Link>
      </PageHead>
      {loadError && (
        <Retry role="rs-load-error" onRetry={() => void load()}>
          {t(loadError.message_key, loadError.params)}{" "}
          {view ? t("rs_stale", { at: formatTimeSeconds(view.read_at) }) : t("rs_unread")}
        </Retry>
      )}
      {opError && (
        <p className="form-error" role="alert" data-role="rs-op-error">
          {opError.name}：{t(opError.error.message_key, opError.error.params)}
        </p>
      )}
      {o && !o.write_key && <p className="notice" data-role="rs-no-write-key">{t("rs_no_write_key")}</p>}
      {/* not read: "being read", or "cannot be read" — never "none" (slip 3: a customer with schedules would add them again) */}
      <KpiStrip items={[
        { key: "count", label: t("rs_kpi_schedules"), value: o ? o.schedules : unread, reason: t("rs_unread_short") },
        { key: "switched", label: t("rs_kpi_switched"), value: o ? o.switched_24h : unread, reason: t("rs_unread_short"), tone: "ok" },
        { key: "failed", label: t("rs_kpi_failed"), value: o ? o.failed_24h : unread, reason: t("rs_unread_short"),
          tone: o && o.failed_24h ? "crit" : "muted" },
        { key: "skipped", label: t("rs_kpi_skipped"), value: o ? o.skipped_now : unread, reason: t("rs_unread_short"),
          tone: o && o.skipped_now ? "high" : "muted" },
        { key: "next", label: t("rs_kpi_next"), value: o ? (o.next_change ? shortTime(o.next_change) : null) : unread,
          reason: o ? t("rs_kpi_next_none") : t("rs_unread_short") },
      ]} />
      {view && <p className="hint" data-role="rs-read-at">{t("rs_read_at", { at: formatTimeSeconds(view.read_at) })}</p>}
      {result && <p className="notice" role="status" tabIndex={-1} data-role={result.role}>{result.text}</p>}
      <div className="split">
        <div className="stack">
          <Panel title={t("rs_week_title")} role="rs-week-panel">
            {view ? <Week items={view.items} week={view.week} zone={view.week_zone} />
              : <p className="muted">{loadError ? t("rs_unread") : t("loading")}</p>}
          </Panel>
          <div data-role="rs-list">
            {view ? (
              <DataTable<ScheduleView>
                rows={view.items}
                rowKey={(s) => String(s.id)}
                empty={t("rs_none")}
                caption={t("nav_rule_schedules")}
                columns={[
                  { key: "target", label: t("rs_col_target"), render: (s) => (
                    <div><div>{targetName(s)}</div>
                      <div className="hint">{s.summary}</div>{s.draft_changed && <Tag tone="high">{t("rs_draft_changed")}</Tag>}</div>) },
                  { key: "mode", label: t("rs_col_mode"), render: (s) => <Tag tone={s.provision ? "ok" : "muted"}>{modeText(s.provision)}</Tag> },
                  { key: "type", label: t("rs_col_type"), render: (s) => <span className="nowrap">{weeklyOf(s) ? t("rs_type_weekly") : t("rs_type_expiry")}</span> },
                  { key: "time", label: t("rs_col_time"), render: (s) => (
                    <div><div data-role="rs-plan">{planText(s.plan)}</div>
                      <div className="hint">{previewText(s.preview_key, s.preview_params, s.provision)}</div></div>) },
                  { key: "now", label: t("rs_col_now"), render: (s) => (
                    <span>
                      {s.paused ? <Tag tone="muted">{t("rs_paused")}</Tag> : <Tag tone={s.live === "enabled" ? "ok" : "muted"}>{word(LIVE_KEYS, s.live)}</Tag>}
                      {s.pce_status === "deleted" && <Tag tone="crit">{t("rs_target_deleted")}</Tag>}
                    </span>) },
                  { key: "last", label: t("rs_col_last"), render: (s) => (s.last_run ? (
                    <div data-role="rs-last">
                      <Tag tone={s.last_run.result === "failed" ? "crit" : s.last_run.result === "skipped" ? "high" : "ok"}>
                        {word(ACTION_KEYS, s.last_run.action)}
                      </Tag> <span className="num hint">{shortTime(s.last_run.at)}</span>
                      {s.last_run.status !== null && <div className="hint">HTTP {s.last_run.status} {s.last_run.detail ? runDetail(s.last_run.detail) : ""}</div>}
                    </div>) : <span className="hint">{t("rs_never_checked")}</span>) },
                  { key: "act", label: "", render: (s) => {
                    const name = targetName(s);
                    return (
                      <div className="row nowrap rs-actions">
                        <button type="button" className="btn-quiet" data-role="rs-check" data-id={s.id} disabled={s.paused}
                                aria-label={t("rs_check_now_named", { name })} aria-busy={checking === s.id || undefined}
                                title={s.paused ? t("rs_check_paused") : undefined} onClick={() => void checkNow(s)}>
                          {checking === s.id ? t("rs_checking") : t("rs_check_now")}
                        </button>
                        <button type="button" className="btn-quiet" data-role="rs-edit-open" data-id={s.id}
                                aria-label={t("rs_edit_named", { name })} onClick={() => openEdit(s)}>{t("rs_edit")}</button>
                        <button type="button" className="btn-quiet" data-role="rs-pause" data-id={s.id} aria-busy={acting || undefined}
                                aria-label={t(s.paused ? "rs_resume_named" : "rs_pause_named", { name })}
                                onClick={() => void pause(s)}>{s.paused ? t("rs_resume") : t("rs_pause")}</button>
                        {deleting?.id === s.id
                          ? <Confirm role="rs-delete-confirm" text={deleteText(s, writeKey)} action={t("rs_delete_yes")} busy={acting}
                                     onConfirm={() => void remove(s)} onCancel={() => setDeleting(null)} />
                          : <button type="button" className="btn-danger" data-role="rs-delete" data-id={s.id}
                                    aria-label={t("rs_delete_named", { name })} onClick={() => setDeleting({ id: s.id, revision: s.revision })}>{t("rs_delete")}</button>}
                      </div>
                    );
                  } },
                ]}
              />
            ) : !loadError && <p className="muted">{t("loading")}</p>}
          </div>
          <Panel title={t("rs_runs_title")} role="rs-runs">
            {runsError ? (
              <Retry role="rs-runs-error" onRetry={() => void load()}>
                {t("rs_runs_unread", { error: t(runsError.message_key, runsError.params) })}
              </Retry>
            ) : runs === null ? <p className="muted">{t("loading")}</p> : (
              <DataTable<RunView>
                rows={runs.slice(0, 50)}
                rowKey={(r) => `${r.at}-${r.name}-${r.action}`}
                empty={t("rs_runs_none")}
                columns={[
                  { key: "at", label: t("rs_col_at"), kind: "time", render: (r) => formatTime(r.at, lang) },
                  { key: "name", label: t("rs_col_target"), render: (r) => r.name },
                  { key: "action", label: t("rs_col_action"), render: (r) => word(ACTION_KEYS, r.action) },
                  { key: "result", label: t("rs_col_result"), render: (r) => (
                    <span>{word(RESULT_KEYS, r.result)}{r.status !== null ? ` · HTTP ${r.status}` : ""}{r.detail ? ` · ${runDetail(r.detail)}` : ""}</span>) },
                ]}
              />
            )}
          </Panel>
        </div>
        <DetailPane label={editing ? t("rs_edit_title") : t("rs_new_title")}>
          {editing
            ? <EditSchedule key={editing.n} schedule={editing.item} draft={editing.draft} latest={latestEdited} writeKey={writeKey}
                            onRefresh={() => void load()} onDone={() => closeEdit(editing.item.id, editing.n)} />
            : <NewSchedule key={newKey} writeKey={writeKey} unread={view === null} onCreated={created} />}
        </DetailPane>
      </div>
    </section>
  );
}

registerNav({ section: "automate", path: "/rule-schedules", labelKey: "nav_rule_schedules", order: 10, component: RuleSchedules });
