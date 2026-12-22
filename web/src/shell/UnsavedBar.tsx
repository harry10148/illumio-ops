// "There are unsaved changes", at the foot of the window for as long as a settings form has any.
import { useEffect, useState } from "react";

import { t } from "../i18n";
import { useChangedForms } from "./unsaved";

export function UnsavedBar() {
  const forms = useChangedForms();
  const only = forms.length === 1 ? forms[0] : undefined;  // with two changed forms, which one to save is not guessed
  const [away, setAway] = useState(false);  // the form's own button is out of sight: only then is a second one drawn
  useEffect(() => {
    const own = only?.current?.querySelector("button[type=submit]");
    if (!own) { setAway(false); return; }
    const seen = new IntersectionObserver(([entry]) => setAway(!entry?.isIntersecting),
      { rootMargin: "0px 0px -60px 0px" });  // under this bar is out of sight too
    seen.observe(own);
    return () => seen.disconnect();
  }, [only]);
  if (forms.length === 0) return null;

  function save() {
    const own = only?.current?.querySelector<HTMLButtonElement>("button[type=submit]");
    if (!own) return;
    const right = own.form?.checkValidity();
    own.click();  // its own button, so what turns that off (a save or a test under way) holds here too
    // The page's answer ("Saved", or what is wrong) is beside that button. A field the browser refuses is brought into
    // view by the browser instead, with its words.
    if (right) own.scrollIntoView({ block: "center" });
  }

  return (
    <div className="unsaved-bar" data-role="unsaved-bar">
      <span role="status">{t(forms.length > 1 ? "unsaved_bar_many" : "unsaved_bar", { n: String(forms.length) })}</span>
      {only && away && <button type="button" className="btn-primary" onClick={save}>{t("unsaved_bar_save")}</button>}
    </div>
  );
}
