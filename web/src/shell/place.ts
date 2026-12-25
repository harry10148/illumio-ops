// Where the reader is, over a change of page. The content scrolls in <main>, which the browser does not look after: Back
// from a host opened deep in a list landed at the top of the list again, and the focus stayed on a link that was gone.
import { useEffect, useLayoutEffect, useRef } from "react";
import { type Location, useNavigationType } from "react-router-dom";

const kept = new Map<string, number>();  // an entry of the browser's history → how far down its page was
const GROWS_MS = 5000;                   // a page grows as its answers arrive: this long it is waited for

const main = () => document.getElementById("main-content");

export function usePlaceKept(location: Location): void {
  const how = useNavigationType();
  const before = useRef(location.pathname);
  useEffect(() => {
    const at = main();
    if (!at) return undefined;
    const note = () => { kept.set(location.key, at.scrollTop); };
    at.addEventListener("scroll", note, { passive: true });
    return () => at.removeEventListener("scroll", note);
  }, [location.key]);
  useLayoutEffect(() => {
    if (before.current === location.pathname) return undefined;
    before.current = location.pathname;
    const at = main();
    if (!at) return undefined;
    const back = how === "POP" ? kept.get(location.key) ?? 0 : 0;
    // a page asked for by a place on it (/hosts/…#connections) goes there itself, unless it was left somewhere else
    const undo = back > 0 ? goBackTo(at, back) : location.hash ? undefined : void at.scrollTo(0, 0);
    const leave = focusHeading(at);
    return () => { undo?.(); leave(); };
  }, [location, how]);
}

/** Down to where the page was left, once it is long enough again; not over the head of somebody who scrolls. */
function goBackTo(at: HTMLElement, top: number): () => void {
  const until = Date.now() + GROWS_MS;
  let timer = 0;
  const stop = () => {
    window.clearTimeout(timer);
    for (const e of ["wheel", "touchstart", "pointerdown", "keydown"]) at.removeEventListener(e, stop);
  };
  for (const e of ["wheel", "touchstart", "pointerdown", "keydown"]) at.addEventListener(e, stop, { passive: true });
  const go = () => {
    at.scrollTo(0, top);
    if (at.scrollTop < top - 1 && Date.now() < until) timer = window.setTimeout(go, 60);
    else stop();
  };
  go();
  return stop;
}

/** A screen reader hears that there is another page by the focus going to its heading; the Tab order goes on from there.
 * Left alone when the page has put the focus somewhere itself, or its reader has. */
function focusHeading(at: HTMLElement): () => void {
  const from = document.activeElement;
  const until = Date.now() + GROWS_MS;
  let timer = 0;
  const go = () => {
    const now = document.activeElement;
    if (now !== from && now !== document.body && now !== null) return;
    const heading = at.querySelector<HTMLElement>("h1");
    if (heading) {
      if (!heading.hasAttribute("tabindex")) heading.setAttribute("tabindex", "-1");
      heading.focus({ preventScroll: true });
    } else if (Date.now() < until) timer = window.setTimeout(go, 60);
  };
  timer = window.setTimeout(go, 0);  // after the page's own effects
  return () => window.clearTimeout(timer);
}
