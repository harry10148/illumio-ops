// Maintenance windows, at the top of the notification channels: while one runs, alerts are recorded and not sent. What
// runs now is said first, with the way to end it; a window always has an end.
import { type FormEvent, useCallback, useEffect, useState } from "react";

import { type ApiError, call } from "../../api/client";
import type { PauseView, PausesView } from "../../api/generated";
import { Confirm } from "../../components/Confirm";
import { FieldError, fieldError } from "../../components/FieldError";
import { Disclosure, Panel, Segmented } from "../../components/ui";
import { t } from "../../i18n";
import { announce } from "../../shell/announce";
import { focusSoon } from "../../shell/focus";
import { useAct } from "../../shell/requests";
import { notifyShellStatus, useShellStatus } from "../../shell/status";
import { useUnsavedChanges } from "../../shell/unsaved";
import { formatTime, fromLocalInput, shortTime, toLocalInput, zoneName } from "../../time";

const HOUR = 3_600_000;
const LENGTHS = ["1", "2", "4", "8"] as const;
type Length = (typeof LENGTHS)[number] | "set";  // so many hours, or up to a time typed

interface Draft {
  of: PauseView | null;  // the window being changed; null: a new one
  begins: "now" | "later" | "running";
  startsAt: string;      // as the box shows it, in the display zone
  length: Length;
  endsAt: string;
  note: string;
  keepCritical: boolean;
}

const local = (ms: number) => toLocalInput(new Date(ms).toISOString());

/** after: the window that runs now; a new one can only come after it. */
function draftOf(p: PauseView | null, after: PauseView | null = null): Draft {
  if (!p) {
    const next = after ? Math.ceil(Date.parse(after.ends_at) / 60_000) * 60_000 : Math.ceil(Date.now() / HOUR) * HOUR;
    return { of: null, begins: after ? "later" : "now", startsAt: local(next), length: "2", endsAt: local(next + 2 * HOUR), note: "", keepCritical: true };
  }
  const running = Date.parse(p.starts_at) <= Date.now();
  return { of: p, begins: running ? "running" : "later", startsAt: toLocalInput(p.starts_at), length: "set",
    endsAt: toLocalInput(p.ends_at), note: p.note, keepCritical: p.keep_critical };
}

/** What a box says, as an instant; a time nobody changed is the one it was, to the second (a box shows none, and an hour
 * the clocks have twice only once). */
function instant(typed: string, was: string | undefined): string | null {
  return was !== undefined && typed === toLocalInput(was) ? was : fromLocalInput(typed);
}

/** When the draft's window begins and ends (ISO); null where what was typed is no time. */
function timesOf(d: Draft, now: number): { starts: string | null; ends: string | null } {
  const starts = d.begins === "now" ? new Date(now).toISOString() : d.begins === "running" ? d.of?.starts_at ?? null : instant(d.startsAt, d.of?.starts_at);
  const ends = d.length === "set" ? instant(d.endsAt, d.of?.ends_at) : starts && new Date(Date.parse(starts) + Number(d.length) * HOUR).toISOString();
  return { starts, ends };
}

/** The window as somebody else left it, with what was changed here put over it. */
function carried(d: Draft, fresh: PauseView): Draft {
  if (!d.of) return d;
  const was = draftOf(d.of), now = draftOf(fresh);
  return { ...now, ...(d.startsAt !== was.startsAt ? { startsAt: d.startsAt } : {}), ...(d.endsAt !== was.endsAt ? { endsAt: d.endsAt } : {}),
    ...(d.note !== was.note ? { note: d.note } : {}), ...(d.keepCritical !== was.keepCritical ? { keepCritical: d.keepCritical } : {}) };
}

const wrongTime = (field: string): ApiError => ({ code: "invalid_input", message_key: "pause_err_time", params: {}, field });

function PauseForm({ start, onSaved, onStale, onClose }: {
  start: Draft; onSaved: (view: PausesView) => void; onStale: () => Promise<PausesView | null>; onClose: () => void;
}) {
  const [draft, setDraft] = useState(start);
  const [error, setError] = useState<ApiError | null>(null);
  const [now, setNow] = useState(Date.now());
  const [busy, act] = useAct();
  useUnsavedChanges(JSON.stringify(draft) !== JSON.stringify(start));
  useEffect(() => {  // "2 hours from now" is another time a minute later
    const timer = window.setInterval(() => setNow(Date.now()), 15_000);
    return () => window.clearInterval(timer);
  }, []);
  const set = (change: Partial<Draft>) => { setDraft((d) => ({ ...d, ...change })); setError(null); };
  const until = timesOf(draft, now).ends;
  const zone = zoneName();

  const save = (e: FormEvent) => {
    e.preventDefault();
    void act(async () => {
      const { starts, ends } = timesOf(draft, Date.now());
      if (!starts) { setError(wrongTime("starts_at")); return; }
      if (!ends) { setError(wrongTime("ends_at")); return; }
      const body = { starts_at: draft.begins === "now" ? null : starts, ends_at: ends, note: draft.note, keep_critical: draft.keepCritical };
      const env = draft.of ? await call("alert_pauses.update", { ...body, version: draft.of.version }, { pause_id: String(draft.of.id) })
        : await call("alert_pauses.create", body);
      if (env.ok && env.data) {
        announce(t("pause_saved"));
        onSaved(env.data);
        return;
      }
      setError(env.error);
      if (env.error?.code !== "changed") return;
      // what is typed stays; it is saved over the window as it is now only when Save is pressed again
      const fresh = await onStale();
      const same = fresh && [fresh.running, ...fresh.upcoming].find((p) => p?.id === draft.of?.id);
      if (same) setDraft((d) => carried(d, same));
    });
  };

  return (
    <form className="stack pause-form" onSubmit={save} data-role="pause-form" noValidate>
      {draft.of && <h3>{t("pause_change_title")} <span className="hint">{t("pause_span", { start: formatTime(draft.of.starts_at), end: formatTime(draft.of.ends_at) })}</span></h3>}
      {!draft.of && (
        <div className="pause-line">
          <span>{t("pause_starts")}</span>
          <Segmented label={t("pause_starts")} role="pause-begins" value={draft.begins === "later" ? "later" : "now"}
                     options={[{ value: "now", label: t("pause_starts_now") }, { value: "later", label: t("pause_starts_later") }]}
                     onChange={(begins) => set({ begins })} />
        </div>
      )}
      {draft.begins === "later" && (
        <label>
          {t("pause_starts_at", { zone })}
          <input type="datetime-local" name="pause_starts_at" value={draft.startsAt} {...fieldError("starts_at", error)}
                 onChange={(e) => set({ startsAt: e.target.value })} />
          <FieldError name="starts_at" error={error} />
        </label>
      )}
      {!draft.of && (
        <div className="pause-line">
          <span>{t("pause_for")}</span>
          <Segmented<Length> label={t("pause_for")} role="pause-length" value={draft.length}
                     options={[...LENGTHS.map((n) => ({ value: n, label: t("pause_hours", { n }) })), { value: "set" as const, label: t("pause_custom") }]}
                     onChange={(length) => set({ length, ...(length === "set" && until ? { endsAt: toLocalInput(until) } : {}) })} />
          {draft.length !== "set" && until && <span className="hint" data-role="pause-until">{t("pause_until", { end: formatTime(until), zone })}</span>}
        </div>
      )}
      {draft.length !== "set" ? <FieldError name="ends_at" error={error} /> : (
        <label>
          {t("pause_ends_at", { zone })}
          <input type="datetime-local" name="pause_ends_at" value={draft.endsAt} {...fieldError("ends_at", error)}
                 onChange={(e) => set({ endsAt: e.target.value })} />
          <FieldError name="ends_at" error={error} />
        </label>
      )}
      <label>
        {t("pause_note")}
        <input name="pause_note" maxLength={200} autoComplete="off" value={draft.note} onChange={(e) => set({ note: e.target.value })} />
      </label>
      <label className="check">
        <input type="checkbox" name="pause_keep_critical" checked={draft.keepCritical} onChange={(e) => set({ keepCritical: e.target.checked })} />
        {t("pause_keep_critical")}
      </label>
      <p className="hint">{t("pause_rules")}</p>
      {error && !["starts_at", "ends_at"].includes(error.field ?? "") && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
      <div className="actions">
        <button type="submit" className="btn-primary" disabled={busy} aria-busy={busy || undefined}>
          {t(draft.of ? "btn_save" : draft.begins === "now" ? "pause_save" : "pause_save_later")}
        </button>
        <button type="button" className="btn-quiet" disabled={busy} onClick={onClose}>{t("btn_cancel")}</button>
      </div>
    </form>
  );
}

function facts(p: PauseView): string {
  return [p.note, t("pause_by", { who: p.created_by }), ...(p.keep_critical ? [t("pause_keeps")] : [])].filter(Boolean).join(" · ");
}

/** The buttons of a window that runs or is planned: change it, or end it (asked first). */
function Actions({ p, running, onChange, onEnded }: {
  p: PauseView; running: boolean; onChange: () => void; onEnded: (view: PausesView | null, error: ApiError | null) => void;
}) {
  const [asked, setAsked] = useState(false);
  const [busy, act] = useAct();
  const end = () => act(async () => {
    const env = await call("alert_pauses.end", {}, { pause_id: String(p.id) });
    setAsked(false);
    onEnded(env.ok ? env.data : null, env.error);
    if (env.ok) announce(t(running ? "pause_ended" : "pause_canceled"));
  });
  if (asked) {
    return <Confirm role="pause-end-confirm" busy={busy} onCancel={() => setAsked(false)} onConfirm={() => void end()}
                    action={t(running ? "pause_end_now" : "pause_cancel")}
                    text={running ? t("pause_end_confirm") : t("pause_cancel_confirm", { from: formatTime(p.starts_at) })} />;
  }
  const when = formatTime(p.starts_at);
  return (
    <span className="row">
      <button type="button" className="btn-quiet" data-role="pause-change" aria-label={t("named_action", { action: t("pause_change"), name: when })} onClick={onChange}>{t("pause_change")}</button>
      <button type="button" className="btn-quiet" data-role="pause-end" aria-label={t("named_action", { action: t(running ? "pause_end_now" : "pause_cancel"), name: when })}
              onClick={() => setAsked(true)}>{t(running ? "pause_end_now" : "pause_cancel")}</button>
    </span>
  );
}

export function Pauses() {
  const status = useShellStatus();
  const [view, setView] = useState<PausesView | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const load = useCallback(async () => {
    const env = await call("alert_pauses.list");
    if (env.ok && env.data) setView(env.data);
    setError(env.error);
    return env.ok ? env.data : null;
  }, []);
  // read again with the frame's status, each minute: the page may stay open while a window begins, holds more and ends
  useEffect(() => { void load(); }, [load, status]);

  const back = () => { setDraft(null); focusSoon("[data-role=pause-add], [data-role=pause-change]"); };
  const saved = (next: PausesView) => { setView(next); setError(null); back(); notifyShellStatus(); };
  const ended = (next: PausesView | null, failed: ApiError | null) => {
    setError(failed);
    if (next) setView(next);
    else void call("alert_pauses.list").then((env) => { if (env.ok && env.data) setView(env.data); });
    setDraft(null);
    notifyShellStatus();
    focusSoon("[data-role=pause-add], [data-role=pause-change]");
  };
  const change = (p: PauseView) => { setDraft(draftOf(p)); focusSoon("[data-role=pause-form] h3"); };
  const now = view?.running ?? null;
  const form = draft && (
    <PauseForm key={draft.of?.id ?? "new"} start={draft} onSaved={saved} onStale={load} onClose={back} />
  );
  return (
    <Panel title={t("pause_title")} role="pauses" meta={t("pause_meta")}>
      <div className="stack">
        {error && <p className="form-error" role="alert">{t(error.message_key, error.params)}{" "}
          {!view && <button type="button" className="btn-quiet inline-action" onClick={() => void load()}>{t("btn_try_again")}</button>}</p>}
        {!view && !error && <p className="muted">{t("loading")}</p>}
        {view && !now && <p data-role="pause-none">{t("pause_none")}</p>}
        {now && (
          <div className="notice stack" data-role="pause-running">
            <p>{t(now.keep_critical ? "pause_running_keep" : "pause_running", { end: shortTime(now.ends_at) })} {t("pause_held", { n: String(now.held) })}</p>
            <p className="hint">{[now.note, t("pause_by", { who: now.created_by })].filter(Boolean).join(" · ")}</p>
            {/* keyed: a question asked about one window is not answered about the next */}
            {draft?.of?.id !== now.id && <Actions key={now.id} p={now} running onChange={() => change(now)} onEnded={ended} />}
          </div>
        )}
        {/* in one place, whichever window it is about: one that begins meanwhile moves up the panel, and what is typed stays */}
        {view && form}
        {status && !status.channels_on && <p className="hint" data-role="pause-no-channel">{t("pause_no_channel")}</p>}
        {view && view.upcoming.length > 0 && (
          <div className="stack">
            <h3>{t("pause_upcoming")}</h3>
            <ul className="stack pause-list" data-role="pause-upcoming">
              {view.upcoming.map((p) => (
                <li key={p.id} data-pause={p.id}>
                  <p>{t("pause_span", { start: formatTime(p.starts_at), end: formatTime(p.ends_at) })}</p>
                  <p className="hint">{facts(p)}</p>
                  {draft?.of?.id !== p.id && <Actions p={p} running={false} onChange={() => change(p)} onEnded={ended} />}
                </li>
              ))}
            </ul>
          </div>
        )}
        {view && !(draft && !draft.of) && (
          <p><button type="button" className="btn-quiet" data-role="pause-add"
                     onClick={() => { setDraft(draftOf(null, now)); focusSoon("[data-role=pause-begins] button"); }}>{t("pause_add")}</button></p>
        )}
        {view && view.past.length > 0 && (
          <Disclosure role="pause-past" summary={t("pause_past")}>
            <ul className="stack pause-list">
              {view.past.map((p) => (
                <li key={p.id} data-pause={p.id}>
                  <p>{t("pause_span", { start: formatTime(p.starts_at), end: formatTime(p.ends_at) })} · {p.held > 0 ? t("pause_past_held", { n: String(p.held) }) : t("pause_past_none")}</p>
                  <p className="hint">{[facts(p), ...(p.ended_by ? [t("pause_ended_by", { who: p.ended_by })] : [])].join(" · ")}</p>
                </li>
              ))}
            </ul>
          </Disclosure>
        )}
      </div>
    </Panel>
  );
}
