const FRAMES = 60;  // about a second

/** After an action took away what had the focus (a row deleted, a form closed): the next place to go on from. Without it
 * the browser starts again at the top of the page. A place that is no control (a heading) can hold the focus, but stays
 * out of the Tab order. The place may not be drawn yet, or be a button still disabled: it is waited for, on a slow
 * machine for more than the next frame, and given up when somebody has put the focus elsewhere meanwhile. */
export function focusSoon(find: string | (() => HTMLElement | null | undefined)): void {
  const from = document.activeElement;
  let left = FRAMES;
  const go = () => {
    const now = document.activeElement;
    if (now !== from && now !== null && now !== document.body && left < FRAMES) return;
    const to = typeof find === "string" ? document.querySelector<HTMLElement>(find) : find();
    if (!to || (to as HTMLButtonElement).disabled) {
      if (--left > 0) window.requestAnimationFrame(go);
      return;
    }
    if (to.tabIndex < 0 && !to.hasAttribute("tabindex")) to.setAttribute("tabindex", "-1");
    to.focus({ preventScroll: false });
  };
  window.requestAnimationFrame(go);
}
