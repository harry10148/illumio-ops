// What a person types or pastes into a box, as the values it says.

/** The number a text says: " 10 " and "１０" are 10. null: none, or not one ("", "1.", "abc"). */
export function parseNumber(text: string): number | null {
  const plain = text.normalize("NFKC").trim();
  return /^[+-]?(\d+(\.\d+)?|\.\d+)$/.test(plain) ? Number(plain) : null;
}

/** A list pasted from a mail, a sheet or a config file: separated by commas, semicolons, spaces or lines, also the
 * full-width ones a Chinese keyboard writes. Nothing twice, in the order it was written. */
export function splitList(text: string): string[] {
  return [...new Set(text.split(/[\s,;，；、]+/).filter(Boolean))];
}

/** As splitList, for entries that may hold spaces (a program's path): lines, commas and semicolons separate them. */
export function splitLines(text: string): string[] {
  return [...new Set(text.split(/[\r\n,;，；]+/).map((s) => s.trim()).filter(Boolean))];
}
