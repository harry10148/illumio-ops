import type { ApiError } from "../api/client";
import { t } from "../i18n";

const idOf = (name: string) => `field-error-${name.replace(/[^\w-]/g, "-")}`;

/** Whether an error of the server's is about this field: it names it as the settings do ("display.timezone"). */
const about = (name: string, error: ApiError | null) => error?.field === name || Boolean(error?.field?.endsWith(`.${name}`));

/** For the control: marks it wrong and ties it to what is said about it, which a screen reader then reads with it. */
export function fieldError(name: string, error: ApiError | null): { "aria-invalid"?: true; "aria-describedby"?: string } {
  return about(name, error) ? { "aria-invalid": true, "aria-describedby": idOf(name) } : {};
}

/** What is wrong with a field, under it. */
export function FieldError({ name, error }: { name: string; error: ApiError | null }) {
  return about(name, error) && error ? <span id={idOf(name)} className="field-error" role="alert">{t(error.message_key, error.params)}</span> : null;
}
