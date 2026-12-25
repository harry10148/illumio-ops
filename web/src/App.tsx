import { useCallback, useEffect, useState } from "react";
import { BrowserRouter } from "react-router-dom";

import { AUTH_REQUIRED_EVENT, call } from "./api/client";
import type { LoginResult, Me } from "./api/generated";
import { LangContext, type Lang, fetchDictionary, initialLang, rememberLang, t, applyDictionary } from "./i18n";
import { Login } from "./pages/Login";
import { PasswordChange } from "./pages/PasswordChange";
import { ME_CHANGED_EVENT, Shell } from "./shell/Shell";
import { hasUnsavedChanges } from "./shell/unsaved";
import { setDisplayZone } from "./time";

const DICTIONARY_TRIES = 4;

// ended: the session is over, and the page stays behind the sign-in because something on it is not saved yet
type Auth = { state: "checking" } | { state: "signed-out"; why?: string } | { state: "signed-in"; me: Me; ended?: { why?: string } };

export function App() {
  const [lang, setLang] = useState<Lang>(initialLang);
  const [dictVersion, setDictVersion] = useState(0);
  const [loadedLang, setLoadedLang] = useState<Lang | null>(null);
  const [auth, setAuth] = useState<Auth>({ state: "checking" });

  const refreshMe = useCallback(async () => {
    const env = await call("auth.me");
    if (env.ok && env.data) {
      setDisplayZone(env.data.display_zone);
      setAuth({ state: "signed-in", me: env.data });
      setLang(env.data.language); // the server-side display setting wins once signed in
    } else {
      const { code, message_key: why } = env.error ?? {};
      // Not an answer about the session (the network, a server restarting): a page that is open stays as it is.
      setAuth((was) => was.state === "signed-out" || (was.state === "signed-in" && code !== "auth_required") ? was
        : { state: "signed-out", why });
    }
  }, []);

  useEffect(() => {
    let live = true;  // an answer for a language no longer wanted (one asked before sign-in) is dropped
    void (async () => {
      // A failed answer is asked again (.135 acceptance: one failure left every label as its key); after the last
      // try the page draws with what it has, so it never waits forever.
      let dict = null;
      for (let attempt = 0; attempt < DICTIONARY_TRIES && !dict; attempt++) {
        if (attempt > 0) await new Promise((r) => window.setTimeout(r, 500 * attempt));
        if (!live) return;
        dict = await fetchDictionary(lang);
      }
      if (!live) return;
      applyDictionary(lang, dict);
      rememberLang(lang);
      setLoadedLang(lang);
      setDictVersion((v) => v + 1);
    })();
    return () => { live = false; };
  }, [lang]);

  useEffect(() => {
    void refreshMe();
    // the first answer says why the session is gone; requests that were on the way with it do not take it back
    const onAuthRequired = (e: Event) => setAuth((was) => {
      if (was.state === "signed-out" || (was.state === "signed-in" && was.ended)) return was;
      if (was.state === "checking") return { state: "signed-out" };
      const why = (e as CustomEvent<string | undefined>).detail;
      return hasUnsavedChanges() ? { ...was, ended: { why } } : { state: "signed-out", why };
    });
    const onMeChanged = () => void refreshMe();
    window.addEventListener(AUTH_REQUIRED_EVENT, onAuthRequired);
    window.addEventListener(ME_CHANGED_EVENT, onMeChanged);
    return () => {
      window.removeEventListener(AUTH_REQUIRED_EVENT, onAuthRequired);
      window.removeEventListener(ME_CHANGED_EVENT, onMeChanged);
    };
  }, [refreshMe]);

  // Signed in, the page waits for the display language's words: drawn in the browser's language first, the shell
  // was mounted again when they arrived, and what a page had started on the first mount was lost (P6c lab).
  const waiting = auth.state === "signed-in" && loadedLang !== lang;
  if (dictVersion === 0 || auth.state === "checking" || waiting) {
    return <div className="center-page muted">{dictVersion ? t("loading") : "…"}</div>;
  }

  const signedIn = (result: LoginResult) => { setDisplayZone(result.display_zone); void refreshMe(); };
  let body;
  if (auth.state === "signed-out") {
    body = <Login why={auth.why} onSignedIn={signedIn} />;
  } else if (auth.me.must_change_password) {
    body = (
      <div className="center-page">
        <PasswordChange requireOld={false} onChanged={() => void refreshMe()} />
      </div>
    );
  } else {
    body = (
      <>
        <div className="app-page" hidden={auth.ended !== undefined}>
          <BrowserRouter>
            {/* re-mounted on a language change so every label re-renders */}
            <Shell key={dictVersion} me={auth.me} onSignedOut={() => setAuth({ state: "signed-out" })} />
          </BrowserRouter>
        </div>
        {auth.ended && <Login why={auth.ended.why} kept onSignedIn={signedIn} />}
      </>
    );
  }
  return <LangContext.Provider value={lang}>{body}</LangContext.Provider>;
}
