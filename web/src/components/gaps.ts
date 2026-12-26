/** The parts of a period a result has no data for.
 *
 * The minutes since the last collection are not one of them. Every result that reaches to now ends with them, so each
 * page said "1 part was not collected", every time it was opened, and the sentence stopped meaning anything. When they
 * grow past half an hour the collection is late, and that is a gap again. */
const FRESH_MS = 30 * 60 * 1000;

export type Gap = [from: string, to: string, why: string];

export function missing(gaps: readonly unknown[][]): Gap[] {
  const now = Date.now();
  return (gaps as unknown as Gap[]).filter(([from, to, why]) => why !== "not_yet_collected"
    || Date.parse(to) - Date.parse(from) > FRESH_MS || now - Date.parse(to) > FRESH_MS);
}
