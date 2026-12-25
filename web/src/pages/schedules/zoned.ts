// A rule schedule's times are of its own zone (an IANA name, "UTC", or a fixed offset written UTC+05:30, as the server
// keeps it: domain/rule_schedule.zone). A new schedule takes the display zone; one made elsewhere keeps the zone it was
// made in, so opening it to edit never moves it. time.ts reads and writes the display zone only, hence these.

const DAY = 86_400_000;
type Parts = { year: number; month: number; day: number; hour: number; minute: number };

const formatters = new Map<string, Intl.DateTimeFormat>();

function formatter(zone: string): Intl.DateTimeFormat {
  let f = formatters.get(zone);
  if (!f) {
    f = new Intl.DateTimeFormat("en-CA", {
      timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
      hourCycle: "h23",
    });
    formatters.set(zone, f);
  }
  return f;
}

function parts(ms: number, zone: string): Parts {
  const fixed = /^UTC([+-])(\d{2}):(\d{2})$/.exec(zone);
  if (fixed) {
    const minutes = (Number(fixed[2]) * 60 + Number(fixed[3])) * (fixed[1] === "+" ? 1 : -1);
    const d = new Date(ms + minutes * 60_000);
    return { year: d.getUTCFullYear(), month: d.getUTCMonth() + 1, day: d.getUTCDate(), hour: d.getUTCHours(),
      minute: d.getUTCMinutes() };
  }
  const f = Object.fromEntries(formatter(zone).formatToParts(new Date(ms)).filter((p) => p.type !== "literal")
    .map((p) => [p.type, Number(p.value)]));
  return { year: Number(f.year), month: Number(f.month), day: Number(f.day), hour: Number(f.hour), minute: Number(f.minute) };
}

const pad = (n: number) => String(n).padStart(2, "0");

function localText(ms: number, zone: string): string {
  const p = parts(ms, zone);
  return `${p.year}-${pad(p.month)}-${pad(p.day)}T${pad(p.hour)}:${pad(p.minute)}`;
}

/** The zone's distance from UTC at an instant, in milliseconds (to the minute). */
function offset(ms: number, zone: string): number {
  const p = parts(ms, zone);
  return Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute) - Math.floor(ms / 60_000) * 60_000;
}

/** Whether two zones show the same time through the coming year: Asia/Taipei and UTC+08:00 do, Europe/London and UTC do
 * in winter only. A schedule whose clock is the display's own needs no word about its zone. */
export function sameClock(a: string, b: string, from: Date = new Date()): boolean {
  if (a === b) return true;
  return Array.from({ length: 13 }, (_, i) => from.getTime() + i * 30 * DAY).every((ms) => offset(ms, a) === offset(ms, b));
}

/** An instant as a datetime-local box shows it in the zone ("YYYY-MM-DDTHH:MM"); "" when unreadable. */
export function toLocalIn(iso: string, zone: string): string {
  const ms = new Date(iso).getTime();
  return Number.isNaN(ms) ? "" : localText(ms, zone);
}

/** The instant (UTC, ISO) a wall-clock time is in the zone; null when there is none: empty, unreadable, or a time the
 * zone skips when its clocks go forward. A time it has twice is the first of the two (the server reads it so too:
 * domain/rule_schedule.local_instant). */
export function fromLocalIn(local: string, zone: string): string | null {
  const text = local.slice(0, 16);
  const wanted = Date.parse(`${text}:00Z`);
  if (Number.isNaN(wanted)) return null;
  // the zone's distance from UTC on either side of a change of its clocks: a zone is never more than 14 hours away
  const guesses = [wanted - offset(wanted - DAY, zone), wanted - offset(wanted + DAY, zone)].sort((a, b) => a - b);
  for (const guess of guesses) {
    if (localText(guess, zone) === text) return new Date(guess).toISOString();
  }
  return null;
}

const WEEKDAY = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"];

/** The days a weekly window's end falls on: the next ones when it runs past midnight. */
export function endDays(days: readonly string[], start: string, end: string): string[] {
  return start > end ? days.map((d) => WEEKDAY[(WEEKDAY.indexOf(d) + 1) % 7] ?? d) : [...days];
}

/** The first date in the coming year when a weekly time does not exist in the zone (its clocks jump over it) on one
 * of the days listed; null when it always does. */
export function skippedDate(days: readonly string[], hhmm: string, zone: string, from: Date = new Date()): string | null {
  if (!/^\d{2}:\d{2}$/.test(hhmm) || days.length === 0) return null;
  const start = Date.UTC(from.getUTCFullYear(), from.getUTCMonth(), from.getUTCDate());
  for (let i = 0; i < 370; i++) {
    const d = new Date(start + i * DAY);
    if (!days.includes(WEEKDAY[d.getUTCDay()] ?? "")) continue;
    const date = `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}`;
    if (fromLocalIn(`${date}T${hhmm}`, zone) === null) return date;
  }
  return null;
}
