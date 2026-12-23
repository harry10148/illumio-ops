// Is somebody at this page? Requests the page makes by itself (its status, every minute) say when nobody is, so that
// the server can end a sign-in nobody uses.

// Longer than the frame's one-minute status: what was done just after one request is told by the next.
const RECENT_MS = 75_000;

let last = Date.now(); // opening the page is use
let pointer = "";

function used(): void {
  last = Date.now();
}

window.addEventListener("keydown", used, { capture: true, passive: true });
window.addEventListener("wheel", used, { capture: true, passive: true });
window.addEventListener("pointerdown", used, { capture: true, passive: true });
window.addEventListener("touchmove", used, { capture: true, passive: true });
// A browser may report a move when the page changes under a pointer that stands still.
window.addEventListener("pointermove", (e) => {
  const at = `${e.screenX},${e.screenY}`;
  if (at !== pointer) used();
  pointer = at;
}, { capture: true, passive: true });

export function recentlyUsed(): boolean {
  return Date.now() - last < RECENT_MS;
}
