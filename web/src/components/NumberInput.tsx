import { useEffect, useRef, useState } from "react";

import { t } from "../i18n";
import { parseNumber } from "../typed";

/** A number as it is typed: the box keeps what was typed ("0." on the way to 0.5, a cleared box), the form gets the
 * number, or null while there is none. What cannot be saved is said by the browser at the box when the form is sent, as
 * for any other required field, and not turned into 0 or NaN. */
export function NumberInput({ name, value, onChange, min, max, whole = true, optional, id, describedBy, invalid, disabled, label }: {
  name: string; value: number | null; onChange: (value: number | null) => void; min?: number; max?: number;
  /** false: fractions are taken. */ whole?: boolean; /** Empty is an answer (null). */ optional?: boolean;
  id?: string; describedBy?: string; invalid?: boolean; disabled?: boolean; /** when no <label> is around it */ label?: string;
}) {
  const [text, setText] = useState(value === null ? "" : String(value));
  const box = useRef<HTMLInputElement>(null);
  useEffect(() => {  // set from outside (loaded, reset, another host's): but "1.50" typed is not rewritten to 1.5
    if (parseNumber(text) !== value) setText(value === null ? "" : String(value));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);
  const number = parseNumber(text);
  const empty = text.trim() === "";
  const wrong = empty ? !optional
    : number === null || (whole && !Number.isInteger(number)) || (min !== undefined && number < min) || (max !== undefined && number > max);
  const range = min !== undefined && max !== undefined ? t(whole ? "number_whole_between" : "number_between", { min: String(min), max: String(max) })
    : min !== undefined ? t(whole ? "number_whole_from" : "number_from", { min: String(min) }) : t(whole ? "number_whole" : "number_any");
  useEffect(() => { box.current?.setCustomValidity(wrong ? range : ""); }, [wrong, range]);
  return (
    <input ref={box} id={id} name={name} type="text" inputMode={whole ? "numeric" : "decimal"} autoComplete="off" value={text}
           aria-label={label} aria-describedby={describedBy} disabled={disabled}
           aria-invalid={invalid || (wrong && !empty) || undefined}
           onChange={(e) => { setText(e.target.value); onChange(parseNumber(e.target.value)); }} />
  );
}
