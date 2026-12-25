/** After an action took away what had the focus (a row deleted, a form closed): the next place to go on from. Without it
 * the browser starts again at the top of the page. A place that is no control (a heading) can hold the focus, but stays
 * out of the Tab order. */
export function focusSoon(find: string | (() => HTMLElement | null | undefined)): void {
  window.requestAnimationFrame(() => {
    const to = typeof find === "string" ? document.querySelector<HTMLElement>(find) : find();
    if (!to) return;
    if (to.tabIndex < 0 && !to.hasAttribute("tabindex")) to.setAttribute("tabindex", "-1");
    to.focus({ preventScroll: false });
  });
}
