import { useEffect, useId, useRef } from "react";

import { t } from "../i18n";

/** Asked in the place of the button that deletes, resets or sends something: `text` names the thing and what goes with
 * it. The focus goes to the way back (Enter pressed once too often deletes nothing), a screen reader reads the
 * question with it, Escape takes it, and the focus then returns to what asked. */
export function Confirm({ text, action, onConfirm, onCancel, busy, role }: {
  text: string; action: string; onConfirm: () => void; onCancel: () => void; busy?: boolean; role?: string;
}) {
  const id = useId();
  const back = useRef<HTMLButtonElement>(null);
  const asked = useRef<HTMLElement | null>(null);
  useEffect(() => {
    asked.current ??= document.activeElement instanceof HTMLElement ? document.activeElement : null;
    back.current?.focus();
  }, []);
  const cancel = () => {
    onCancel();
    window.requestAnimationFrame(() => { if (asked.current?.isConnected) asked.current.focus(); });
  };
  return (
    <span className="confirm-row" role="alertdialog" aria-labelledby={id} data-role={role}
          onKeyDown={(e) => { if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); cancel(); } }}>
      <span id={id}>{text}</span>
      <button type="button" className="btn-danger" disabled={busy} aria-busy={busy || undefined} data-role="confirm-yes" onClick={onConfirm}>{action}</button>
      <button type="button" className="btn-quiet" ref={back} disabled={busy} data-role="confirm-no" onClick={cancel}>{t("btn_cancel")}</button>
    </span>
  );
}
