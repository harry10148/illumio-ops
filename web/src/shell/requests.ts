import { useCallback, useRef, useState } from "react";

/** For answers that can come back in another order than they were asked for. Each begin() makes the ones before it stale;
 * what it returns says whether its own is still the latest: `const latest = begin(); … if (!latest()) return;` */
export function useLatest(): () => () => boolean {
  const asked = useRef(0);
  return useCallback(() => {
    const mine = ++asked.current;
    return () => asked.current === mine;
  }, []);
}

/** One action at a time: a second press while it runs does nothing (a button drawn disabled a moment later takes two
 * quick presses). [running, run] */
export function useAct(): [boolean, (action: () => Promise<void>) => Promise<void>] {
  const [running, setRunning] = useState(false);
  const busy = useRef(false);
  const run = useCallback(async (action: () => Promise<void>) => {
    if (busy.current) return;
    busy.current = true;
    setRunning(true);
    try {
      await action();
    } finally {
      busy.current = false;
      setRunning(false);
    }
  }, []);
  return [running, run];
}
