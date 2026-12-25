let configuredZone: string | null = null;

/** Set by the authenticated server settings; null uses the browser's configured zone. */
export function setDisplayZone(zone: string | null): void {
  configuredZone = zone;
}

type Parts = { year: number; month: number; day: number; hour: number; minute: number; second: number };

function parts(date: Date, zone: string): Parts {
  const fixed = /^([+-])(\d{2}):(\d{2})$/.exec(zone);
  if (fixed) {
    const minutes = (Number(fixed[2]) * 60 + Number(fixed[3])) * (fixed[1] === "+" ? 1 : -1);
    const shifted = new Date(date.getTime() + minutes * 60_000);
    return { year: shifted.getUTCFullYear(), month: shifted.getUTCMonth() + 1, day: shifted.getUTCDate(),
      hour: shifted.getUTCHours(), minute: shifted.getUTCMinutes(), second: shifted.getUTCSeconds() };
  }
  const options: Intl.DateTimeFormatOptions = {
    year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit",
    hourCycle: "h23",
  };
  if (zone !== "browser") options.timeZone = zone;
  const fields = Object.fromEntries(new Intl.DateTimeFormat("en-CA", options).formatToParts(date)
    .filter((p) => p.type !== "literal").map((p) => [p.type, Number(p.value)]));
  return { year: Number(fields.year), month: Number(fields.month), day: Number(fields.day), hour: Number(fields.hour),
    minute: Number(fields.minute), second: Number(fields.second) };
}

function zone(): string {
  return configuredZone ?? "browser";
}

const pad = (n: number) => String(n).padStart(2, "0");
const datePart = (p: Parts) => `${p.year}-${pad(p.month)}-${pad(p.day)}`;
const timePart = (p: Parts, seconds = false) => `${pad(p.hour)}:${pad(p.minute)}${seconds ? `:${pad(p.second)}` : ""}`;

export function formatTime(iso: string, _lang?: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const p = parts(date, zone());
  return `${datePart(p)} ${timePart(p)}`;
}

export function formatTimeSeconds(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const p = parts(date, zone());
  return `${datePart(p)} ${timePart(p, true)}`;
}

/** The calendar date of a time in the display zone ("YYYY-MM-DD"); anything unparsable is returned as given. */
export function formatDate(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return datePart(parts(date, zone()));
}

export function today(): string {
  return datePart(parts(new Date(), zone()));
}

export function shortTime(iso: string, now: Date = new Date()): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const p = parts(date, zone());
  const n = parts(now, zone());
  if (p.year === n.year && p.month === n.month && p.day === n.day) return timePart(p);
  if (p.year === n.year) return `${pad(p.month)}-${pad(p.day)} ${timePart(p)}`;
  return datePart(p);
}

// ── what a person types ──────────────────────────────────────────────
// A date and a time typed on a page are of the zone the page shows every other time in, not of the browser's: somebody
// abroad, or on a server's own desktop, would else set a schedule hours away from what they read.

/** The zone the console's times are in, to name beside a box one is typed into. */
export function zoneName(): string {
  const z = zone();
  return z === "browser" ? Intl.DateTimeFormat().resolvedOptions().timeZone : /^[+-]/.test(z) ? `UTC${z}` : z;
}

/** A time as a datetime-local box takes it, in the display zone. */
export function toLocalInput(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const p = parts(date, zone());
  return `${datePart(p)}T${timePart(p)}`;
}

const DAY = 86_400_000;

/** The instant (UTC, ISO) a datetime-local box says in the display zone; null when it says none: empty, or an hour the
 * zone skips when its clocks go forward. One it has twice is the first of the two. */
export function fromLocalInput(local: string): string | null {
  const wanted = Date.parse(`${local}Z`);
  if (Number.isNaN(wanted)) return null;
  // the zone's distance from UTC on either side of a change of its clocks: a zone is never more than 14 hours away
  for (const guess of [wanted - offset(wanted - DAY), wanted - offset(wanted + DAY)].sort((a, b) => a - b)) {
    if (toLocalInput(new Date(guess).toISOString()) === local.slice(0, 16)) return new Date(guess).toISOString();
  }
  return null;
}

/** The display zone's distance from UTC at an instant, in milliseconds. */
function offset(at: number): number {
  const p = parts(new Date(at), zone());
  return Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second) - Math.floor(at / 1000) * 1000;
}
