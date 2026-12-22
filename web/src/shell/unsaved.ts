import { type MouseEvent, type RefObject, useEffect, useSyncExternalStore } from "react";

import { t } from "../i18n";

const dirtyForms = new Set<symbol>();
// Of those, the settings forms: a long page's Save button is out of sight while its first field is being changed.
let settingsForms: readonly RefObject<HTMLFormElement | null>[] = [];
const watchers = new Set<() => void>();

function setSettingsForms(next: readonly RefObject<HTMLFormElement | null>[]): void {
  settingsForms = next;
  watchers.forEach((tell) => tell());
}

function watch(tell: () => void): () => void {
  watchers.add(tell);
  return () => { watchers.delete(tell); };
}

/** The settings forms with changes not saved yet. */
export function useChangedForms(): readonly RefObject<HTMLFormElement | null>[] {
  return useSyncExternalStore(watch, () => settingsForms);
}
let unloadBound = false;

function onBeforeUnload(event: BeforeUnloadEvent): void {
  if (dirtyForms.size === 0) return;
  event.preventDefault();
  event.returnValue = "";
}

export function hasUnsavedChanges(): boolean {
  return dirtyForms.size > 0;
}

/** Asked before anything takes a changed form off the page: true to go on. */
export function confirmLeave(): boolean {
  return !hasUnsavedChanges() || window.confirm(t("unsaved_leave_confirm"));
}

/** For a container's onClickCapture: a click on a link in it that would open another page or view here asks first.
 * One place for every link the pages draw, so none of them has to remember. */
export function guardLinks(event: MouseEvent<HTMLElement>): void {
  if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  const link = (event.target as Element).closest<HTMLAnchorElement>("a[href]");
  if (!link || (link.target && link.target !== "_self") || link.hasAttribute("download")) return;
  const to = new URL(link.href, window.location.href);
  if (to.origin !== window.location.origin) return;
  if (to.pathname === window.location.pathname && to.search === window.location.search) return;  // a place on this page
  if (confirmLeave()) return;
  event.preventDefault();
  event.stopPropagation();
}

// The page drawn now, as the browser's history has it: where Back or Forward is undone to.
let shown: { place: string; index: number | null } | null = null;

function place(): string {
  return window.location.pathname + window.location.search;
}

/** The router's number for this entry of the history. */
function historyIndex(): number | null {
  const index: unknown = (window.history.state as { idx?: unknown } | null)?.idx;
  return typeof index === "number" ? index : null;
}

/** Back and Forward have moved the address before anyone can object, so a "no" moves it back. The router must not
 * hear of the move until then: it would draw the other page, and the form would be gone. */
function onPopState(event: PopStateEvent): void {
  if (!shown) return;
  if (place() === shown.place) {  // also the move back itself: the page drawn is already this one
    // A jump to a place on the page makes an entry the router did not number. It is numbered here, so a later step
    // over it can still be told Back from Forward.
    if (historyIndex() === null && shown.index !== null) {
      window.history.replaceState({ ...window.history.state as object | null, idx: shown.index + 1 }, "");
    }
    shown.index = historyIndex();
    return;
  }
  if (confirmLeave()) return;
  event.stopImmediatePropagation();
  const to = historyIndex();
  window.history.go(shown.index === null || to === null ? 1 : shown.index - to);
}
// Bound as the module loads, before the router binds its own.
window.addEventListener("popstate", onPopState, { capture: true });

/** For the shell: notes the page each time another one is drawn. */
export function useShownPlace(location: { pathname: string; search: string; key: string }): void {
  useEffect(() => { shown = { place: place(), index: historyIndex() }; }, [location.pathname, location.search, location.key]);
}

/** form: a settings form, which the bar at the foot of the page then offers to save. */
export function useUnsavedChanges(dirty: boolean, form?: RefObject<HTMLFormElement | null>): void {
  useEffect(() => {
    if (!dirty || !form) return;
    setSettingsForms([...settingsForms, form]);
    return () => setSettingsForms(settingsForms.filter((f) => f !== form));
  }, [dirty, form]);
  useEffect(() => {
    const id = Symbol("dirty-form");
    if (dirty) dirtyForms.add(id);
    if (dirtyForms.size > 0 && !unloadBound) {
      window.addEventListener("beforeunload", onBeforeUnload);
      unloadBound = true;
    }
    return () => {
      dirtyForms.delete(id);
      if (dirtyForms.size === 0 && unloadBound) {
        window.removeEventListener("beforeunload", onBeforeUnload);
        unloadBound = false;
      }
    };
  }, [dirty]);
}
