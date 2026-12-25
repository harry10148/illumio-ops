// The console's building blocks (UI redesign spec §7, samples 01–11). Pages compose these; colours come only from
// tokens.css through data-tone.
import { type KeyboardEvent, type ReactNode, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { t } from "../i18n";

export { shortTime } from "../time";

/** A dialog set into the page, not over it: focus moves to its heading when it opens and back to what opened it
 * when it closes; Escape and the close button close it. */
export function InlineDialog({ role, headingId, title, onClose, children }: {
  role: string; headingId: string; title: string; onClose: () => void; children: ReactNode;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const opener = useRef<HTMLElement | null>(null);
  useEffect(() => {
    opener.current ??= document.activeElement instanceof HTMLElement ? document.activeElement : null;
    heading.current?.focus();
    return () => { if (opener.current?.isConnected) opener.current.focus(); };
  }, []);
  return (
    <div className="card stack" data-role={role} role="dialog" aria-labelledby={headingId}
         onKeyDown={(event) => { if (event.key === "Escape") { event.preventDefault(); onClose(); } }}>
      <div className="row">
        <h2 id={headingId} ref={heading} tabIndex={-1}>{title}</h2>
        <button type="button" className="btn-quiet" onClick={onClose}>{t("q_close")}</button>
      </div>
      {children}
    </div>
  );
}

/** Why an action will not do what its name says (or cannot be taken), on its own line under the action. */
export function ActionNote({ children }: { children: ReactNode }) {
  return <p className="action-note" data-role="action-note">{children}</p>;
}

/** For what takes effect the moment it is pressed. onChange keeps the change and answers whether it was kept: the
 * switch shows the new state at once, marks it saved, or goes back and marks it failed (the caller shows the error). */
export function Switch({ checked, onChange, label, name, disabled }: {
  checked: boolean; onChange: (next: boolean) => Promise<boolean>; label: string; name?: string; disabled?: boolean;
}) {
  const [shown, setShown] = useState(checked);
  const [busy, setBusy] = useState(false);
  const [state, setState] = useState<"saved" | "failed" | undefined>();
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => { if (!busy) setShown(checked); }, [checked, busy]);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  async function press() {
    const next = !shown;
    setShown(next);
    setBusy(true);
    setState(undefined);
    let kept = false;
    try { kept = await onChange(next); } catch { kept = false; }
    setBusy(false);
    if (!kept) setShown(!next);
    setState(kept ? "saved" : "failed");
    window.clearTimeout(timer.current);
    if (kept) timer.current = window.setTimeout(() => setState(undefined), 1500);
  }
  return (
    <button type="button" role="switch" className="switch" name={name} aria-checked={shown} aria-label={label}
            data-state={state} disabled={disabled} aria-busy={busy || undefined}
            onClick={() => { if (!busy) void press(); }} />
  );
}

export interface Segment<T extends string> { value: T; label: string; count?: number; attrs?: Record<string, string> }

/** One choice among a few that exclude each other. */
export function Segmented<T extends string>({ value, options, onChange, label, role }: {
  value: T; options: Segment<T>[]; onChange: (v: T) => void; label: string; role?: string;
}) {
  return (
    <div className="seg" role="group" aria-label={label} data-seg data-role={role}>
      {options.map((o) => (
        <button key={o.value} type="button" aria-pressed={o.value === value} data-value={o.value} {...o.attrs}
                onClick={() => onChange(o.value)}>
          {o.label}{o.count !== undefined && <span className="seg-count">{o.count}</span>}
        </button>
      ))}
    </div>
  );
}

export interface TabItem<T extends string> { value: T; label: string; attrs?: Record<string, string> }

/** Views of one page that replace each other below the row (WAI-ARIA tabs): one tab in the Tab order, the arrow keys,
 * Home and End move between them and show the one they land on. Pair it with a TabPanel of the same id. */
export function Tabs<T extends string>({ id, value, items, onChange, label, className }: {
  id: string; value: T; items: TabItem<T>[]; onChange: (v: T) => void; label: string; className?: string;
}) {
  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const at = items.findIndex((item) => item.value === value);
    const to = { ArrowRight: at + 1, ArrowLeft: at - 1, Home: 0, End: items.length - 1 }[event.key];
    if (to === undefined) return;
    event.preventDefault();
    const next = items[(to + items.length) % items.length];
    if (!next) return;
    onChange(next.value);
    event.currentTarget.querySelector<HTMLButtonElement>(`#${CSS.escape(`${id}-tab-${next.value}`)}`)?.focus();
  }
  return (
    <div className={className ? `chips-row tabs ${className}` : "chips-row tabs"} role="tablist" aria-label={label} onKeyDown={onKeyDown}>
      {items.map((item) => (
        <button key={item.value} type="button" role="tab" id={`${id}-tab-${item.value}`} className="chip-btn"
                aria-selected={item.value === value} aria-controls={`${id}-panel`} tabIndex={item.value === value ? 0 : -1}
                onClick={() => onChange(item.value)} {...item.attrs}>{item.label}</button>
      ))}
    </div>
  );
}

/** What the selected tab of Tabs with the same id shows. */
export function TabPanel({ id, value, children, className }: { id: string; value: string; children: ReactNode; className?: string }) {
  return <div role="tabpanel" id={`${id}-panel`} aria-labelledby={`${id}-tab-${value}`} className={className}>{children}</div>;
}

const ADDRESS = /^(ip:)?(\d{1,3}(\.\d{1,3}){3}|[0-9a-f:]*:[0-9a-f:]+)(\/\d+)?$/i;

/** A host by name in the reading face; an address in monospace (a value to copy). */
export function HostName({ name }: { name: string }) {
  if (ADDRESS.test(name.trim())) return <span className="mono" data-role="address">{name}</span>;
  return <>{name.split(/([.-])/).map((part, index) => (
    <span key={index}>{part}{(part === "." || part === "-") && <wbr />}</span>
  ))}</>;
}

export type Tone = "crit" | "high" | "med" | "low" | "ok" | "warn" | "info" | "neutral" | "accum" | "adv" | "muted";

const SEVERITY_TONE: Record<string, Tone> = { critical: "crit", high: "high", medium: "med", low: "low", info: "low" };
const SEVERITY_WORD: Record<string, string> = {
  critical: "severity_critical", high: "severity_high", medium: "severity_medium", low: "severity_low",
};

export function severityTone(severity: string): Tone {
  return SEVERITY_TONE[severity] ?? "muted";
}

export function Tag({ tone, children, title }: { tone: Tone; children: ReactNode; title?: string }) {
  return <span className="tag" data-tone={tone} title={title}>{children}</span>;
}

export function SeverityTag({ severity }: { severity: string }) {
  const key = SEVERITY_WORD[severity];
  return <Tag tone={severityTone(severity)}>{key ? t(key) : severity}</Tag>;
}

/** What lightweight mode leaves out, said where the missing thing would be — never an empty panel. */
export function NeedsAdvanced({ what }: { what: string }) {
  return (
    <div className="needs-advanced" data-role="needs-advanced">
      <p><Tag tone="adv">◆ {t("mode_advanced")}</Tag> {what}</p>
      <Link to="/system/collection">{t("needs_advanced_link")}</Link>
    </div>
  );
}

/** Why a number is not shown (accumulating, coverage, gap, basic mode); used instead of a 0. */
export function Reason({ text }: { text: string }) {
  return <span className="reason" data-reason="true">{text}</span>;
}

export interface KpiItem {
  key: string;
  label: string;
  /** null: there is none, for `reason`; undefined: still being read. */
  value: string | number | null | undefined;
  reason?: string;
  tone?: Tone;
  delta?: string;
}

export function KpiStrip({ items, selectedKeys, onSelect, selectableKeys, groupLabel }: {
  items: KpiItem[]; selectedKeys?: readonly string[]; onSelect?: (key: string) => void; selectableKeys?: string[];
  groupLabel?: string;  // with onSelect: the strip is one control, a group of toggles, named by this
}) {
  return (
    <div className="kpi-strip" data-role="kpi-strip" {...(onSelect ? { role: "group", "aria-label": groupLabel, "data-seg": "" } : {})}>
      {items.map((k) => {
        const contents = <>
          <div className="kpi-label">{k.label}</div>
          {k.value === undefined ? <div className="kpi-reason muted">{t("loading")}</div>
            : k.value === null ? <div className="kpi-reason"><Reason text={k.reason ?? t("value_not_computed")} /></div>
            : <div className="kpi-value">{k.value}</div>}
          {k.delta && <div className="kpi-delta">{k.delta}</div>}
        </>;
        const selectable = onSelect && (!selectableKeys || selectableKeys.includes(k.key));
        return selectable
          ? <button key={k.key} type="button" className="kpi kpi-button" data-tone={k.tone ?? "muted"}
                    data-kpi={k.key} aria-pressed={selectedKeys?.includes(k.key) ?? false} onClick={() => onSelect?.(k.key)}>{contents}</button>
          : <div key={k.key} className="kpi" data-tone={k.tone ?? "muted"} data-kpi={k.key}>{contents}</div>;
      })}
    </div>
  );
}

export interface Column<R> {
  key: string;
  label: string;
  /** num: right-aligned figures; time: one line, digits of one width; mono: a value to copy (address, port, href). */
  kind?: "text" | "num" | "time" | "mono";
  /** A short state or word that must not break across lines. */
  nowrap?: boolean;
  render: (row: R) => ReactNode;
}

export function DataTable<R>({ columns, rows, rowKey, empty, onRowClick, selected, caption }: {
  columns: Column<R>[];
  rows: R[];
  rowKey: (row: R) => string;
  /** Why there is nothing: every empty table says it. */
  empty: string;
  /** byKey: pressed with Enter or Space, not the mouse: what opens then takes the focus (see openedBy). */
  onRowClick?: (row: R, byKey: boolean) => void;
  selected?: string | null;
  /** What the table lists, for a screen reader. */
  caption?: string;
}) {
  const [focusedKey, setFocusedKey] = useState<string | null>(null);
  const tabStopKey = focusedKey && rows.some((row) => rowKey(row) === focusedKey) ? focusedKey
    : selected && rows.some((row) => rowKey(row) === selected) ? selected : rows[0] ? rowKey(rows[0]) : null;
  return (
    <div className="table-wrap">
      <table className="table data-table" data-narrow="cards">
        {caption && <caption className="sr-only">{caption}</caption>}
        <thead>
          <tr>{columns.map((c) => <th key={c.key} data-kind={c.kind ?? "text"}>{c.label || <span className="sr-only">{t("table_actions")}</span>}</th>)}</tr>
        </thead>
        <tbody>
          {rows.length === 0 ? (
            <tr><td colSpan={columns.length} className="table-empty">{empty}</td></tr>
          ) : rows.map((r) => {
            const key = rowKey(r);
            return (
              <tr key={key} data-row={key} aria-selected={selected === key}
                  className={onRowClick ? "clickable" : undefined}
                  tabIndex={onRowClick ? (tabStopKey === key ? 0 : -1) : undefined}
                  onFocus={onRowClick ? () => setFocusedKey(key) : undefined}
                  onClick={onRowClick ? (event) => {
                    if (event.target instanceof Element && event.target.closest("a, button, input, select, textarea, [role='button']")) return;
                    onRowClick(r, false);
                  } : undefined}
                  onKeyDown={onRowClick ? (event) => {
                    if (event.target !== event.currentTarget) return;
                    const siblings = Array.from(event.currentTarget.parentElement?.querySelectorAll<HTMLTableRowElement>("tr[data-row]") ?? []);
                    const index = siblings.indexOf(event.currentTarget);
                    const to = { ArrowDown: index + 1, ArrowUp: index - 1, Home: 0, End: siblings.length - 1 }[event.key];
                    if (to !== undefined) {
                      event.preventDefault();
                      siblings[Math.max(0, Math.min(siblings.length - 1, to))]?.focus();
                    } else if (event.key === "Enter" || event.key === " ") {
                      event.preventDefault();
                      onRowClick(r, true);
                    }
                  } : undefined}>
                {columns.map((c) => <td key={c.key} data-kind={c.kind ?? "text"} data-nowrap={c.nowrap || undefined} data-label={c.label || undefined}>{c.render(r)}</td>)}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** The detail beside a list: on the right on a wide screen, under the list on a narrow one. */
export function DetailPane({ label, onClose, children, dataRole }: {
  label: string; onClose?: () => void; children: ReactNode; dataRole?: string;
}) {
  return (
    <aside className="detail-pane" aria-label={label} data-role={dataRole}>
      {onClose && (
        <button type="button" className="btn-quiet detail-close" onClick={onClose} aria-label={t("action_close")}>×</button>
      )}
      {children}
    </aside>
  );
}

/** What the page is for, in one sentence under its name (purpose-led UI spec §5.5). */
export function Purpose({ children }: { children: ReactNode }) {
  return <p className="page-sub" data-role="page-purpose">{children}</p>;
}

/** The head of every page: its name, the question it answers, and on the right the controls of the whole page. */
export function PageHead({ title, purpose, children }: { title: string; purpose: string; children?: ReactNode }) {
  return (
    <header className="page-head console-head">
      <div>
        <h1>{title}</h1>
        <Purpose>{purpose}</Purpose>
      </div>
      {children && <div className="page-actions">{children}</div>}
    </header>
  );
}

/** A long explanation starts closed; what changes how the numbers are read (a gap, a limit, a missing mode) is never
 * put in one. */
export function Disclosure({ summary, children, role, open, again }: {
  summary?: string; children: ReactNode; role?: string; /** Starts open: something inside needs the reader now. */ open?: boolean;
  /** What the reader is needed for: another one (a second refusal) opens it again. */ again?: unknown;
}) {
  // opened by the page when something inside needs the reader; closed only by the reader
  const [shown, setShown] = useState(Boolean(open));
  useEffect(() => { if (open) setShown(true); }, [open, again]);
  return (
    <details className="disclosure" data-role={role} open={shown}
             // a field the browser refuses cannot be shown to the reader while it is folded: the save did nothing at all
             onInvalidCapture={(e) => { e.currentTarget.open = true; }}
             onToggle={(e) => setShown((e.currentTarget as HTMLDetailsElement).open)}>
      <summary>{summary ?? t("ui_what_is_this")}</summary>
      <div className="disclosure-body">{children}</div>
    </details>
  );
}

/** Nothing to list: why, and where to go next. */
export function EmptyState({ text, children }: { text: string; children?: ReactNode }) {
  return <div className="empty-state" data-role="empty-state"><span>{text}</span>{children && <> {children}</>}</div>;
}

export function Panel({ title, meta, children, role }: { title: string; meta?: ReactNode; children: ReactNode; role?: string }) {
  return (
    <section className="panel" data-role={role}>
      <div className="panel-head"><h2>{title}</h2>{meta && <span className="panel-meta">{meta}</span>}</div>
      <div className="panel-body">{children}</div>
    </section>
  );
}
