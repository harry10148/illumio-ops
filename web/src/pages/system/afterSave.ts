// What a save on a settings page comes to, for somebody who does not see it: said, and the focus where they go on.
// The save button is disabled while it runs, which drops the focus to the page (keys B1, B3); a refusal sends it to
// the field the server named, which says why (fieldError), or to the question about what somebody else changed too.
import { t } from "../../i18n";
import { announce } from "../../shell/announce";
import { focusSoon } from "../../shell/focus";

export function afterSave(form: HTMLFormElement | null, ok: boolean, said?: string): void {
  if (ok) announce(said ?? t("saved_ok"));
  if (!form) return;
  const now = document.activeElement;
  if (now && now !== document.body && !form.contains(now)) return;  // the person went on elsewhere meanwhile
  // the button is drawn enabled again a moment after the answer: until then it cannot take the focus
  let tries = 20;
  const go = () => {
    const to = (ok ? null : form.querySelector<HTMLElement>("[data-role=conflict] button, [aria-invalid=true]")) ?? form.querySelector<HTMLButtonElement>("button[type=submit]");
    if (to instanceof HTMLButtonElement && to.disabled && --tries > 0) { window.setTimeout(go, 25); return; }
    focusSoon(() => to);
  };
  go();
}
