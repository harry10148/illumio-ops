// A settings form over the value the server holds, and the three ways the two can part while somebody is typing.
//
// - The save takes a while: what is typed meanwhile stays, and is still unsaved.
// - Somebody else saved first (stale_revision). What they changed and this form did not is taken over and the save goes
//   on; the settings file has one revision, so a rule switched in another tab used to refuse this page until everything
//   typed on it was typed again. Only a value both changed is asked about, and nothing typed is lost before it is.
// - The session ends: App keeps the page with unsaved changes behind the sign-in.
import { type ReactNode, type RefObject, useCallback, useEffect, useRef, useState } from "react";

import type { ApiError, Envelope } from "../api/client";
import { t } from "../i18n";
import { focusSoon } from "./focus";
import { useUnsavedChanges } from "./unsaved";

const same = (a: unknown, b: unknown) => a === b || JSON.stringify(a) === JSON.stringify(b);
const keysOf = <F extends object>(...forms: F[]) => [...new Set(forms.flatMap((f) => Object.keys(f)))] as (keyof F & string)[];
const sameForm = <F extends object>(a: F, b: F) => keysOf(a, b).every((key) => same(a[key], b[key]));

/** Theirs without what I took out, and with what I added. */
function mergeList(mine: unknown[], before: unknown[], theirs: unknown[]): unknown[] {
  return [...theirs.filter((x) => mine.includes(x) || !before.includes(x)),
          ...mine.filter((x) => !before.includes(x) && !theirs.includes(x))];
}

/** `mine` over `before`, where they changed something else since; keys: what both changed, differently (kept as mine). A
 * part one of them took out counts as changed. lists: parts that are lists of names: what either added or took out
 * holds, and nothing is asked. */
export function mergeChanges<F extends object>(mine: F, before: F, theirs: F, lists: readonly string[] = []):
  { merged: F; keys: (keyof F & string)[] } {
  const merged = { ...mine }, keys: (keyof F & string)[] = [];
  for (const key of keysOf(before, theirs)) {
    if (same(theirs[key], before[key]) || same(theirs[key], mine[key])) continue;
    if (lists.includes(key)) {
      merged[key] = mergeList(mine[key] as unknown[], before[key] as unknown[], theirs[key] as unknown[]) as F[typeof key];
    } else if (!same(mine[key], before[key])) keys.push(key);
    else if (key in theirs) merged[key] = theirs[key];
    else delete merged[key];
  }
  return { merged, keys };
}

/** While it stands, the form holds this page's values for `keys` and theirs for everything else: whatever is typed until
 * it is answered is the form's like anything else, and either answer keeps it. */
export interface Conflict<F> {
  keys: (keyof F & string)[];  // what both changed, differently
  theirs: F;                   // as they saved it
}

export interface SavedForm<V, F> {
  view: V | null;     // as last read or saved
  form: F | null;     // as it is on the page
  set: (change: Partial<F> | ((form: F) => F)) => void;
  dirty: boolean;
  busy: boolean;      // a save under way
  saved: boolean;     // said until something is changed again
  error: ApiError | null;
  setError: (error: ApiError | null) => void;
  conflict: Conflict<F> | null;
  /** extra goes to `write` (an answer to a question the server asked). Answers what was saved, or null. */
  submit: (extra?: unknown) => Promise<V | null>;
  /** The form as somebody else's save left it, or as it was read: what was typed is dropped. */
  reload: () => Promise<void>;
  /** A save by another part of the page (a rename that saves the settings too): the new revision, nothing typed lost. */
  refresh: () => Promise<void>;
  /** Needs `ref` on the form: it submits it. */
  keepMine: () => void;
  takeTheirs: () => void;
  ref: RefObject<HTMLFormElement | null>;
}

export function useSavedForm<V extends { revision: number }, F extends object>({ read, write, toForm, lists }: {
  read: () => Promise<Envelope<V>>;
  write: (revision: number, form: F, extra?: unknown) => Promise<Envelope<V>>;
  toForm: (view: V) => F;
  /** Parts that are lists of names two people may both add to (mergeChanges). */
  lists?: readonly (keyof F & string)[];
}): SavedForm<V, F> {
  const [view, setView] = useState<V | null>(null);
  const [form, setForm] = useState<F | null>(null);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const [conflict, setConflict] = useState<Conflict<F> | null>(null);
  const ref = useRef<HTMLFormElement>(null);
  const working = useRef(false);
  const io = useRef({ read, write, toForm, lists });
  io.current = { read, write, toForm, lists };
  const now = useRef({ view, form, conflict });
  now.current = { view, form, conflict };
  const ask = (c: Conflict<F> | null) => { now.current.conflict = c; setConflict(c); };

  const base = view === null ? null : toForm(view);
  const dirty = form !== null && base !== null && !sameForm(form, base);
  useUnsavedChanges(dirty, ref);

  const show = useCallback((v: V) => {
    setView(v);
    setForm(io.current.toForm(v));
    setConflict(null);
    setError(null);
  }, []);

  const reload = useCallback(async () => {
    const env = await io.current.read();
    if (env.ok && env.data) show(env.data);
    else setError(env.error);
  }, [show]);
  useEffect(() => { void reload(); }, [reload]);

  const refresh = useCallback(async () => {
    const env = await io.current.read();
    const { view: old, form: mine } = now.current;
    if (!env.ok || !env.data || !old || !mine) return;
    const theirs = io.current.toForm(env.data);
    const { merged, keys } = mergeChanges(mine, io.current.toForm(old), theirs, io.current.lists);
    setView(env.data);
    setForm(merged);
    if (keys.length > 0) ask({ keys, theirs });  // or the next save would put this page's values over theirs unasked
  }, []);

  /** The form after what was sent became `after`: what was typed since it was sent stays. */
  const settle = (sent: F, after: F) =>
    setForm((typed) => typed === null ? after : mergeChanges(typed, sent, after, io.current.lists).merged);

  async function send(revision: number, sent: F, extra: unknown): Promise<V | null> {
    let env = await io.current.write(revision, sent, extra);
    if (!env.ok && env.error?.code === "stale_revision" && now.current.view) {
      const latest = await io.current.read();
      if (latest.ok && latest.data) {
        const theirs = io.current.toForm(latest.data);
        const { merged, keys } = mergeChanges(sent, io.current.toForm(now.current.view), theirs, io.current.lists);
        if (keys.length > 0) {
          setView(latest.data);
          settle(sent, merged);
          ask({ keys, theirs });
          setError(null);
          setSaved(false);
          return null;
        }
        env = await io.current.write(latest.data.revision, merged, extra);
      }
    }
    if (!env.ok || !env.data) {
      setError(env.error);
      setSaved(false);
      return null;
    }
    setView(env.data);
    ask(null);
    setError(null);
    settle(sent, io.current.toForm(env.data));
    setSaved(true);
    return env.data;
  }

  async function run(revision: number | undefined, sent: F | null, extra?: unknown): Promise<V | null> {
    if (working.current || revision === undefined || sent === null) return null;
    working.current = true;
    setBusy(true);
    try {
      return await send(revision, sent, extra);
    } finally {
      working.current = false;
      setBusy(false);
    }
  }

  return {
    view, form, dirty, busy, saved: saved && !dirty, error, setError, conflict, reload, refresh, ref,
    set: (change) => {
      setForm((f) => f === null ? f : typeof change === "function" ? change(f) : { ...f, ...change });
      setSaved(false);
    },
    submit: (extra) => {
      if (!now.current.conflict) return run(view?.revision, form, extra);
      focusSoon("[data-role=conflict] button");  // asked first: saving again is no answer to it
      return Promise.resolve(null);
    },
    keepMine: () => {
      ask(null);  // answered: what the server asks next (which data to keep, "save anyway") is a question of its own
      ref.current?.requestSubmit();  // the page's own save, with all that follows one
    },
    takeTheirs: () => {
      if (!conflict) return;
      setForm((f) => {
        if (f === null) return f;
        const next = { ...f };
        for (const key of conflict.keys) {
          if (key in conflict.theirs) next[key] = conflict.theirs[key];
          else delete next[key];
        }
        return next;
      });
      ask(null);
    },
  };
}

/** What both changed, with the two ways on. labels: what each part of the form is called on the page; value: how the
 * other's value reads, where it can be shown (never a secret). */
export function ConflictNote<V, F extends object>({ at, labels, value }: {
  at: SavedForm<V, F>; labels: Partial<Record<keyof F & string, string>>; value?: (key: keyof F & string, theirs: F) => ReactNode;
}) {
  if (!at.conflict) return null;
  const { keys, theirs } = at.conflict;
  return (
    <div className="form-error stack" role="alert" data-role="conflict">
      <p>{t("conflict_said")}</p>
      <ul className="plain-list">
        {keys.map((key) => {
          if (!(key in theirs)) return <li key={key}><strong>{labels[key] ?? key}</strong> {t("conflict_gone")}</li>;
          const shown = value?.(key, theirs);
          return <li key={key}><strong>{labels[key] ?? key}</strong>{shown !== undefined && shown !== null && <> {t("conflict_theirs")} {shown}</>}</li>;
        })}
      </ul>
      <div className="row">
        <button type="button" className="btn-quiet" disabled={at.busy} data-role="conflict-mine" onClick={at.keepMine}>{t("conflict_keep_mine")}</button>
        <button type="button" className="btn-quiet" disabled={at.busy} data-role="conflict-theirs" onClick={at.takeTheirs}>{t("conflict_take_theirs")}</button>
      </div>
    </div>
  );
}

/** Save, with what it came to: one row at the foot of every settings form. */
export function SaveRow({ at, children }: { at: { busy: boolean; saved: boolean; conflict?: unknown }; children?: ReactNode }) {
  return (
    <div className="actions span-all">
      {children}
      <button type="submit" className="btn-primary" disabled={at.busy || Boolean(at.conflict)} aria-busy={at.busy || undefined}>{t("btn_save")}</button>
      {at.saved && <span className="form-ok" role="status">{t("saved_ok")}</span>}
    </div>
  );
}
