import { useEffect, useId, useRef, useState } from "react";

import { t } from "../i18n";
import { focusSoon } from "../shell/focus";

/** What a button is called: how it is known again when it is drawn anew. */
const called = (e: Element | null) => e?.getAttribute("aria-label") ?? e?.textContent ?? "";

/** Asked in the place of the button that deletes, resets or sends something: `text` names the thing and what goes with
 * it. The focus goes to the way back (Enter pressed once too often deletes nothing), a screen reader reads the
 * question with it, Escape takes it, and the focus then returns to what asked, also when the question stood in its place
 * and it is another button now. */
export function Confirm({ text, action, onConfirm, onCancel, busy, role }: {
  text: string; action: string; onConfirm: () => void; onCancel: () => void; busy?: boolean; role?: string;
}) {
  const id = useId();
  const back = useRef<HTMLButtonElement>(null);
  // read before this is drawn: the button it is drawn in the place of is gone right after
  const [asked] = useState(() => document.activeElement instanceof HTMLButtonElement ? document.activeElement : null);
  const row = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    back.current?.focus();
  }, []);
  const cancel = () => {
    const place = row.current?.parentElement;
    onCancel();
    if (!asked) return;
    focusSoon(() => asked.isConnected ? asked
      : [...place?.querySelectorAll("button") ?? []].find((b) => called(b) === called(asked)));
  };
  return (
    <span className="confirm-row" ref={row} role="alertdialog" aria-labelledby={id} data-role={role}
          onKeyDown={(e) => { if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); cancel(); } }}>
      <span id={id}>{text}</span>
      <button type="button" className="btn-danger" disabled={busy} aria-busy={busy || undefined} data-role="confirm-yes" onClick={onConfirm}>{action}</button>
      <button type="button" className="btn-quiet" ref={back} disabled={busy} data-role="confirm-no" onClick={cancel}>{t("btn_cancel")}</button>
    </span>
  );
}
