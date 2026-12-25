import type { Caller } from "../api/generated";
import { t } from "../i18n";

/** Where the request behind a PCE event came from, and what it was made with: a refused one names nobody. */
export function EventCaller({ caller }: { caller: Caller | null | undefined }) {
  const about = caller ? [caller.account && t("alert_caller_accounts", { names: caller.account }),
    caller.api_key && t("alert_caller_keys", { names: caller.api_key }), caller.call].filter(Boolean) : [];
  if (!caller || (!caller.address && about.length === 0)) return <>—</>;
  return (
    <span data-role="event-caller">
      {caller.address && <span className="mono">{caller.address}</span>}
      {about.length > 0 && <span className="hint wrap-any"> {about.join(t("list_separator"))}</span>}
    </span>
  );
}
