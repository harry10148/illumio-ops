// What happened, said to somebody who does not see it: a list that was searched, a rule that was saved, a row that is
// gone. One polite live region for the whole console, so that no page has to remember one that is there beforehand (a
// region that appears together with its words is not read out).
import { useEffect, useState } from "react";

const SAID = "illumio-ops:said";

export function announce(text: string): void {
  window.dispatchEvent(new CustomEvent(SAID, { detail: text }));
}

export function Announcer() {
  const [said, setSaid] = useState({ text: "", n: 0 });
  useEffect(() => {
    const hear = (e: Event) => setSaid((was) => ({ text: (e as CustomEvent<string>).detail, n: was.n + 1 }));
    window.addEventListener(SAID, hear);
    return () => window.removeEventListener(SAID, hear);
  }, []);
  // the same words twice are no change, and would not be read a second time
  return <div className="sr-only" role="status" aria-live="polite" data-role="announcer">{said.text}{said.n % 2 ? "\u00a0" : ""}</div>;
}
