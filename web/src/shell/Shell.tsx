import { useEffect, useState } from "react";
import { Link, NavLink, Navigate, Route, Routes, matchPath, useLocation } from "react-router-dom";

import { type ApiError, call, setCsrfToken } from "../api/client";
import type { Me, ShellView as ShellStatus } from "../api/generated";
import type { Tone } from "../components/ui";
import { t } from "../i18n";
import { NAV_GROUPS, allNavItems, navItems, type NavItem } from "./nav";
import { shortTime } from "../time";
import { Announcer } from "./announce";
import { ShellStatusContext, StatusUnreadContext, notifyShellStatus, useShellStatusPoll } from "./status";
import { ConfirmPassword } from "./ConfirmPassword";
import { usePlaceKept } from "./place";
import { PageError } from "./PageError";
import { UnsavedBar } from "./UnsavedBar";
import { confirmLeave, guardLinks, useShownPlace } from "./unsaved";

/** Pages fire this after changing something /api/auth/me reports (password, language). */
export const ME_CHANGED_EVENT = "illumio-ops:me-changed";

export function notifyMeChanged(): void {
  window.dispatchEvent(new Event(ME_CHANGED_EVENT));
}

/** The browser tab and the screen reader name the page (WCAG 2.4.2): its heading, then the product. Pages draw their
 * h1 when their data arrives, and some change it (an alert, a host), so the title follows the h1 rather than the route. */
function usePageTitle(): void {
  useEffect(() => {
    const main = document.getElementById("main-content");
    if (!main) return undefined;
    const product = "illumio-ops";
    const follow = () => {
      const heading = main.querySelector("h1")?.textContent?.replace(/\s+/g, " ").trim();
      const title = heading ? `${heading} · ${product}` : product;
      if (document.title !== title) document.title = title;
    };
    follow();
    const watch = new MutationObserver(follow);
    watch.observe(main, { subtree: true, childList: true, characterData: true });
    return () => { watch.disconnect(); document.title = product; };
  }, []);
}

interface Props {
  me: Me;
  onSignedOut: () => void;
}

const COLLECTION_KEYS: Record<ShellStatus["collection"], string> = {
  ok: "shell_collection_ok", degraded: "shell_collection_degraded", failing: "shell_collection_failing",
  not_started: "shell_collection_not_started", no_pce: "shell_collection_no_pce", off: "shell_collection_off",
};
const COLLECTION_TONES: Record<ShellStatus["collection"], Tone> = {
  ok: "ok", degraded: "high", failing: "crit", not_started: "muted", no_pce: "muted", off: "muted",
};

function StatusLine({ status, unread }: { status: ShellStatus | null; unread: string | null }) {
  // What is on the page is then as old as that: a green "collecting" beside a server that is down said all was well.
  if (unread) return <div className="nav-status" data-role="shell-status"><span data-tone="crit" className="nav-status-collection" role="status">{t("shell_unread", { at: shortTime(unread) })}</span></div>;
  if (!status) return <div className="nav-status muted">…</div>;
  const mode = status.collection_mode === "lightweight" ? `● ${t("mode_basic")}`
    : `◆ ${t(status.collection_mode === "full" ? "mode_name_full" : "mode_name_alert")}`;
  return (
    <div className="nav-status" data-role="shell-status">
      <span data-tone={status.mode === "basic" ? "ok" : "adv"} className="nav-status-mode">{mode}</span>
      <span>・</span>
      <span data-tone={COLLECTION_TONES[status.collection]} className="nav-status-collection">
        {t(COLLECTION_KEYS[status.collection])}
      </span>
      {status.paused_until && <Link className="nav-status-paused" data-role="shell-paused" to="/alert-rules?tab=channels">{t(status.pause_keeps_critical ? "shell_paused_keep" : "shell_paused", { end: shortTime(status.paused_until) })}</Link>}
    </div>
  );
}

function confirmNavigation(event: React.MouseEvent<HTMLAnchorElement>): void {
  const target = new URL(event.currentTarget.href, window.location.href);
  if (target.pathname === window.location.pathname && target.search === window.location.search &&
      target.hash === window.location.hash) return;
  if (!confirmLeave()) event.preventDefault();
}

/** The listed page a page reached from another belongs to: an alert's is the alerts page. */
function placeOf(pathname: string): string | undefined {
  return allNavItems().find((i) => i.under && matchPath(i.path, pathname))?.under;
}

function Item({ item, status, onPick }: { item: NavItem; status: ShellStatus | null; onPick: (event: React.MouseEvent<HTMLAnchorElement>) => void }) {
  const dimmed = item.needs === "advanced" && status?.mode === "basic";
  const within = placeOf(useLocation().pathname) === item.path;
  const count = item.badge === "new" ? status?.new_alerts ?? 0 : 0;
  return (
    <NavLink to={item.to ?? item.path} end={item.path === "/"} className="nav-item" onClick={onPick}
             {...(within ? { "aria-current": "page" as const } : {})} data-dimmed={dimmed || undefined} data-nav={item.path}>
      <span>{t(item.labelKey)}{dimmed && <span className="nav-mark" title={t("needs_advanced_title")}> ◆</span>}</span>
      {count > 0 && (
        <span className="nav-badge num" data-role="nav-new" aria-label={t("nav_alerts_new_label", { n: String(count) })}>
          {t("nav_alerts_new", { n: String(count) })}
        </span>
      )}
    </NavLink>
  );
}

// A sign-in about to end is said while there is time to do something about it.
const IDLE_WARN_S = 150, LIFETIME_WARN_S = 600;

function SessionBanner({ status }: { status: ShellStatus }) {
  const idle = status.signs_out_for === "idle";
  const shown = status.signs_out_in_seconds <= (idle ? IDLE_WARN_S : LIFETIME_WARN_S);
  useEffect(() => {
    if (!shown || !idle) return undefined;
    const stay = () => notifyShellStatus();  // the answer takes the banner away
    window.addEventListener("pointermove", stay, { once: true });
    window.addEventListener("keydown", stay, { once: true });
    return () => { window.removeEventListener("pointermove", stay); window.removeEventListener("keydown", stay); };
  }, [shown, idle, status]);
  if (!shown) return null;
  return (
    <p className="shell-banner banner" data-tone="high" role="alert" data-role="session-banner">
      {idle ? t("session_idle_soon")
        : t("session_lifetime_soon", { n: String(Math.max(1, Math.ceil(status.signs_out_in_seconds / 60))) })}
    </p>
  );
}

/** The page was opened before the server was upgraded: it still runs the old version's program, which asks for things
 * the new server may answer differently. */
function NewVersion({ status }: { status: ShellStatus }) {
  if (status.version === __APP_VERSION__) return null;
  return (
    <p className="shell-banner banner" data-tone="high" role="status" data-role="new-version">
      {t("shell_new_version", { version: status.version })}{" "}
      <button type="button" className="btn-text" onClick={() => { if (confirmLeave()) window.location.reload(); }}>{t("btn_reload_page")}</button>
    </p>
  );
}

/** An address nothing answers to is said: moving to the alerts page without a word read as "this is what you asked for". */
function NotFound() {
  const { pathname } = useLocation();
  return (
    <section className="page" data-role="not-found">
      <h1>{t("notfound_title")}</h1>
      <p>{t("notfound_text", { path: pathname })} <Link to="/">{t("nav_alerts")}</Link></p>
    </section>
  );
}

/** The System page's own list: what is set, and apart from it what only shows how things are going. */
function SystemNav() {
  const pages = navItems("system");
  return (
    <nav className="subnav" aria-label={t("nav_system")}>
      <span className="subnav-title" aria-hidden="true">{t("nav_system")}</span>
      {([["nav_system_settings", pages.filter((p) => !p.state)], ["nav_system_state", pages.filter((p) => p.state)]] as const).map(([key, own]) => (
        <div key={key} className="subnav-group" role="group" aria-label={t(key)}>
          <span className="subnav-label" aria-hidden="true">{t(key)}</span>
          {own.map((item) => <NavLink key={item.path} to={item.path} className="subnav-item">{t(item.labelKey)}</NavLink>)}
        </div>
      ))}
    </nav>
  );
}

export function Shell({ me, onSignedOut }: Props) {
  const [status, unread] = useShellStatusPoll();
  usePageTitle();
  const [menuOpen, setMenuOpen] = useState(false);
  const [signOutError, setSignOutError] = useState<ApiError | null>(null);
  const location = useLocation();
  useShownPlace(location);
  usePlaceKept(location);
  const systemFirst = navItems("system")[0]?.path;
  const inSystem = location.pathname.startsWith("/system");

  async function signOut() {
    if (!confirmLeave()) return;
    const env = await call("auth.logout");
    if (!env.ok && env.error?.code !== "auth_required") {  // the sign-in page would say it had worked
      setSignOutError(env.error);
      return;
    }
    setCsrfToken(null);
    onSignedOut();
  }

  const close = (event: React.MouseEvent<HTMLAnchorElement>) => {
    confirmNavigation(event);
    if (!event.defaultPrevented) setMenuOpen(false);
  };
  return (
    <ShellStatusContext.Provider value={status}>
    <StatusUnreadContext.Provider value={unread}>
      <div className="shell">
        <a className="skip-link" href="#main-content">{t("skip_to_main")}</a>
        <nav className="sidenav" aria-label={t("nav_main")} data-open={menuOpen || undefined}
             onKeyDown={(e) => { if (e.key === "Escape" && menuOpen) { setMenuOpen(false); e.currentTarget.querySelector<HTMLElement>(".nav-toggle")?.focus(); } }}>
          <div className="nav-brand">
            <span className="brand">{t("app_name")}</span>
            <button type="button" className="btn-quiet nav-toggle" aria-expanded={menuOpen}
                    onClick={() => setMenuOpen((o) => !o)}>{t("nav_menu")}</button>
          </div>
          <StatusLine status={status} unread={unread} />
          <div className="nav-items">
            {NAV_GROUPS.map(({ section, titleKey }) => {
              const own = navItems(section);
              const system = section === "settings" && systemFirst;
              if (own.length === 0 && !system) return null;
              return (
                <div key={section} className="nav-group" data-nav-group={section}>
                  <div className="nav-section">{t(titleKey)}</div>
                  {own.map((item) => <Item key={item.path} item={item} status={status} onPick={close} />)}
                  {system && (
                    <Link to={system} className="nav-item" aria-current={inSystem ? "page" : undefined}
                          onClick={(event) => { confirmNavigation(event); if (!event.defaultPrevented) setMenuOpen(false); }}
                          data-nav="/system">
                      <span>{t("nav_system")}</span>
                    </Link>
                  )}
                </div>
              );
            })}
            <div className="nav-spacer" />
            <div className="nav-user">
              <span>{me.username}</span>
              <button type="button" className="btn-text" onClick={() => void signOut()}>{t("user_menu_logout")}</button>
            </div>
            {signOutError && <p className="form-error" role="alert" data-role="sign-out-error">{t("logout_failed")} {t(signOutError.message_key, signOutError.params)}</p>}
            {status && (
              <div className="nav-version num" data-role="product-version">{t("shell_version", { version: status.version })}</div>
            )}
          </div>
        </nav>
        <main className="content" id="main-content" tabIndex={-1} onClickCapture={guardLinks}>
          {status && <SessionBanner status={status} />}
          {status && <NewVersion status={status} />}
          {me.default_password_in_use && (
            <p className="shell-banner banner" data-tone="high" role="status">
              {t("banner_default_password")} <Link to="/system/security">{t("banner_default_password_link")}</Link>
            </p>
          )}
          {status && !status.pce_configured && !inSystem && location.pathname !== "/" && (
            <p className="shell-banner banner" data-tone="high" role="status" data-role="setup-banner">
              {t("setup_banner")} <Link to="/system/pce">{t("setup_pce_link")}</Link>
            </p>
          )}
          {inSystem && <SystemNav />}
          <PageError place={location.pathname}>
          <Routes>
            {allNavItems().map(({ path, component: Page }) => (
              <Route key={path} path={path} element={<Page />} />
            ))}
            {systemFirst && <Route path="/system" element={<Navigate to={systemFirst} replace />} />}
            <Route path="/login" element={<Navigate to="/" replace />} />
            <Route path="*" element={<NotFound />} />
          </Routes>
          </PageError>
          <UnsavedBar />
        </main>
        <ConfirmPassword username={me.username} />
        <Announcer />
      </div>
    </StatusUnreadContext.Provider>
    </ShellStatusContext.Provider>
  );
}
