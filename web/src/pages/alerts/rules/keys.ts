import type { KeyboardEvent } from "react";

/** For a radio button whose choice is saved at once: the arrow keys only move the focus to the next choice (a
 * browser would choose it, and so save it, on the way), Space and Enter choose the one with the focus. */
export function choiceKeys(event: KeyboardEvent<HTMLInputElement>, choose: () => void): void {
  const step = ({ ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1 } as Record<string, number>)[event.key];
  if (step) {
    event.preventDefault();
    const group = Array.from(event.currentTarget.closest("[role=radiogroup]")?.querySelectorAll<HTMLInputElement>("input[type=radio]") ?? []);
    const at = group.indexOf(event.currentTarget);
    group[(at + step + group.length) % group.length]?.focus();
  } else if (event.key === "Enter") {
    event.preventDefault();
    choose();
  }
}
