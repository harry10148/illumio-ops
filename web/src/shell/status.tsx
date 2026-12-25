// The frame's live facts (GET /api/shell/status): pages read the mode from here to explain what basic mode leaves
// out instead of drawing an empty table.
import { createContext, useContext, useEffect, useState } from "react";

import { call } from "../api/client";
import type { ShellView as ShellStatus } from "../api/generated";

const REFRESH_MS = 60_000;
const CHANGED = "shell-status-changed";

/** Something the frame shows has just changed (the alerts page was opened): read the status again now. */
export function notifyShellStatus(): void {
  window.dispatchEvent(new Event(CHANGED));
}

export const ShellStatusContext = createContext<ShellStatus | null>(null);
/** Since when the status could not be read (ISO); null while it can: what the frame shows is then as old as that. */
export const StatusUnreadContext = createContext<string | null>(null);

export function useShellStatus(): ShellStatus | null {
  return useContext(ShellStatusContext);
}

/** True only when the status says basic mode; unknown (not loaded yet) is not basic. */
export function useBasicMode(): boolean {
  return useShellStatus()?.mode === "basic";
}

export function useStatusUnread(): string | null {
  return useContext(StatusUnreadContext);
}

export function useShellStatusPoll(): [ShellStatus | null, string | null] {
  const [status, setStatus] = useState<ShellStatus | null>(null);
  const [unread, setUnread] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    const load = () => {
      void call("shell.status").then((env) => {
        if (!live) return;
        if (env.ok && env.data) {
          setStatus(env.data);
          setUnread(null);
        } else setUnread((since) => since ?? new Date().toISOString());
      });
    };
    load();
    const timer = window.setInterval(load, REFRESH_MS);
    window.addEventListener(CHANGED, load);
    window.addEventListener("online", load);
    return () => {
      live = false;
      window.clearInterval(timer);
      window.removeEventListener(CHANGED, load);
      window.removeEventListener("online", load);
    };
  }, []);
  return [status, unread];
}
