import { type MouseEvent, useEffect } from "react";

import { t } from "../i18n";

const dirtyForms = new Set<symbol>();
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

export function useUnsavedChanges(dirty: boolean): void {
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
