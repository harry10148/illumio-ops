// The home page: alerts first (UI redesign spec §4.1, sample 01) — the period's counts, the list filtered by kind,
// and the selected alert beside it with its timeline, what the vendor's tools cannot show, and what to do next.
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, Navigate, useLocation, useNavigate } from "react-router-dom";

import { type ApiError, call } from "../../api/client";
import type { AlertDetail, AlertHostList, AlertHostRow, AlertItem, AlertList as AlertListData, AttentionCounts } from "../../api/generated";
import { formatTime } from "../../components/ProbeResults";
import { DataTable, DetailPane, KpiStrip, PageHead, Segmented, SeverityTag, Tag, shortTime, type Tone } from "../../components/ui";
import { t, useLang } from "../../i18n";
import { announce } from "../../shell/announce";
import { focusSoon } from "../../shell/focus";
import { useBackForward, useSearchParamsHere } from "../../shell/here";
import { registerNav } from "../../shell/nav";
import { notifyShellStatus, useBasicMode, useShellStatus } from "../../shell/status";
import { AlertBody, AlertHosts, categoryWord } from "./AlertBody";
import { CHANNEL_KEYS, deliveryText, word } from "./common";
import "./alerts.css";

const LEVEL_KEYS = ["critical", "high", "medium", "low"];
// A phone: the list fills the screen, and an alert opens as its own page (under the list it was out of sight).
const PHONE = "(max-width: 860px)";

/** What this visit of the list keeps while one of its alerts is open on its own page: the time "new" is measured
 * from (opening the list again would move it, and empty "only new"), and where the list was scrolled to. */
let visit: { seenBefore: string | null; scroll: number; returning: boolean } | null = null;

function content(): HTMLElement | null {
  return document.querySelector<HTMLElement>("main.content");
}

const NO_HOST = "none";  // the server's word for "about no host"
const PERIODS = ["1", "7", "30"];
type Category = "" | "lateral" | "anomaly" | "traffic" | "event" | "system";
// Basic mode collects no traffic: lateral, anomaly and traffic alerts cannot happen there (spec §4.6).
const BASIC_CATEGORIES: Category[] = ["", "event", "system"];
const ALL_CATEGORIES: Category[] = ["", "lateral", "anomaly", "traffic", "event", "system"];
const DELIVERY_TONE: Record<string, Tone> = {
  sent: "ok", failed: "crit", pending: "accum", not_notified: "muted", grouped: "muted", no_channel: "high",
  paused: "muted", below_severity: "muted",
};

// why no channel had it, short: the alert's page says it for each channel
const KEPT_KEYS: Record<string, string> = { paused: "alerts_delivery_paused", below_severity: "alerts_delivery_below" };

/** What the period's alerts come to, from the counts the list came with: only the levels that have any. */
function conclusion(data: Pick<AlertListData, "counts" | "new">, days: string): string {
  const c = data.counts;
  const levels = ([["severity_critical", c.critical], ["severity_high", c.high], ["severity_medium", c.medium],
                   ["severity_low", c.low]] as [string, number][]).filter(([, n]) => n > 0);
  const total = levels.reduce((sum, [, n]) => sum + n, 0);
  if (total === 0) return t("alerts_conclusion_none", { days });
  const said = t("alerts_conclusion", { days, n: String(total), levels: levels
    .map(([key, n]) => t("alerts_level_count", { level: t(key), n: String(n) })).join(t("list_separator")) });
  return data.new > 0 ? `${said} ${t("alerts_conclusion_new", { k: String(data.new) })}` : said;
}

/** Nothing is collected until the PCE connection is set: what to set, in order, instead of a page that reads as
 * "no alerts". */
function Setup({ channelsOn }: { channelsOn: boolean }) {
  const steps: [string, string, string][] = [
    ["/system/pce", "setup_pce_link", "setup_pce_why"],
    ["/system/collection", "setup_mode_link", "setup_mode_why"],
    ...(channelsOn ? [] : [["/alert-rules?tab=channels", "setup_channels_link", "setup_channels_why"] as [string, string, string]]),
  ];
  return (
    <div className="card stack" data-role="setup">
      <h2>{t("setup_title")}</h2>
      <p>{t("setup_banner")}</p>
      <ol className="stack">
        {steps.map(([to, link, why]) => <li key={to}><Link to={to}>{t(link)}</Link> <span className="hint">{t(why)}</span></li>)}
      </ol>
      <p className="hint" data-role="setup-language">{t("setup_language")} <Link to="/system/display">{t("setup_language_link")}</Link></p>
    </div>
  );
}

function Deliveries({ item }: { item: AlertItem }) {
  const own = item.deliveries.filter((d) => d.about === "alert");  // not the word that it is over
  const sent = own.filter((d) => d.status === "sent").length;
  const failed = own.filter((d) => d.status === "failed");
  if (failed.length > 0) {
    return <span data-delivery="failed"><Tag tone="crit">{t("alerts_delivery_failed", { n: String(failed.length) })}</Tag></span>;
  }
  if (sent > 0) return <span data-delivery="sent"><Tag tone="ok">{t("alerts_delivery_sent", { n: String(sent) })}</Tag></span>;
  // on several channels: what is still to come before what was held, and that before what the channel does not take
  const first = own.find((d) => d.status === "pending") ?? own.find((d) => d.status === "paused") ?? own[0];
  const short = first && KEPT_KEYS[first.status];
  if (first && short) return <span data-delivery={first.status}><Tag tone="muted">{t(short)}</Tag></span>;
  // recorded only is a setting, not an outcome: said in words, not as a tag
  // (a line above the list says what an empty cell means)
  if (first?.status === "not_notified") return <span className="sr-only" data-delivery="not_notified">{deliveryText(first)}</span>;
  return first
    ? <span data-delivery={first.status}><Tag tone={DELIVERY_TONE[first.status] ?? "muted"}>{deliveryText(first)}</Tag></span>
    : <span className="hint">—</span>;
}

/** The standing risks the detection page lists raise no alert: "critical 0" here read as "nothing is critical". */
function Attention() {
  const [counts, setCounts] = useState<AttentionCounts | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let live = true;
    void call("home.attention").then((env) => {
      if (!live) return;
      if (env.ok && env.data) setCounts(env.data);
      else setFailed(true);
    });
    return () => { live = false; };
  }, []);
  const link = <Link to="/detect#attention">{t("alerts_attention_link")}</Link>;
  if (failed) return <p className="hint" data-role="attention-counts">{t("alerts_attention_failed")} {link}</p>;
  if (!counts || counts.critical + counts.high === 0) return null;
  const levels = ([["severity_critical", counts.critical], ["severity_high", counts.high]] as [string, number][])
    .filter(([, n]) => n > 0).map(([key, n]) => t("alerts_level_count", { level: t(key), n: String(n) })).join(t("list_separator"));
  return (
    <p className="notice" data-role="attention-counts">
      {t("alerts_attention", { levels })} {counts.stale && t("alerts_attention_stale")} {link}
    </p>
  );
}

const LEVELS = [["critical", "severity_critical"], ["high", "severity_high"], ["medium", "severity_medium"], ["low", "severity_low"]] as const;

/** The same alerts, one row per host: a host that fired twenty times is one row, and the most severe come first. */
function ByHost({ data, onPick, empty }: { data: AlertHostList; onPick: (key: string) => void; empty: string }) {
  const lang = useLang();
  return (
    <div data-role="alert-host-list">
      <DataTable<AlertHostRow>
        rows={data.items} rowKey={(h) => h.key ?? NO_HOST} onRowClick={(h) => onPick(h.key ?? NO_HOST)} empty={empty}
        columns={[
          { key: "host", label: t("alerts_col_host"), render: (h) => (
            <span className="wrap-any">
              {h.new > 0 && <span className="new-dot" role="img" aria-label={t("alerts_new_mark")} />}
              {h.key === null ? t("alerts_host_none") : h.name}
            </span>) },
          { key: "sev", label: t("alerts_col_severity_max"), render: (h) => <SeverityTag severity={h.severity} /> },
          { key: "count", label: t("alerts_col_count"), render: (h) => (
            // of one severity only, the column before says which
            <>{h.total}{Object.keys(h.levels).length > 1 && <span className="hint"> {LEVELS.filter(([k]) => (h.levels[k] ?? 0) > 0)
              .map(([k, key]) => t("alerts_level_count", { level: t(key), n: String(h.levels[k]) })).join(t("list_separator"))}</span>}</>) },
          { key: "rules", label: t("alerts_col_rules"), render: (h) => (
            <>{h.rules.map((x) => t("alerts_rule_count", { name: x.name, n: String(x.count) })).join(t("list_separator"))}
              {h.rules_more > 0 && <span className="hint"> {t("alerts_rules_more", { n: String(h.rules_more) })}</span>}</>) },
          { key: "last", label: t("alerts_col_last"), kind: "time", render: (h) => <span title={formatTime(h.last_at, lang)}>{shortTime(h.last_at)}</span> },
        ]} />
    </div>
  );
}

function Side({ id, focusOnLoad }: { id: number; focusOnLoad: boolean }) {
  const [d, setD] = useState<AlertDetail | null>(null);
  const [error, setError] = useState<ApiError | null>(null);

  useEffect(() => {
    let live = true;  // an answer for an alert no longer selected must not replace this one (nor its quarantine target)
    setD(null);
    void call("alerts.get", undefined, { alert_id: String(id) }).then((env) => {
      if (!live) return;
      if (env.ok && env.data) {
        setD(env.data);
        setError(null);
        // opened from the keyboard: the reader goes on at what it says, not some 90 stops further down
        if (focusOnLoad) focusSoon("[data-role=alert-detail-pane] [data-role=alert-summary]");
      } else setError(env.error);
    });
    return () => { live = false; };
  }, [id]);  // eslint-disable-line react-hooks/exhaustive-deps

  if (error) return <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>;
  if (!d) return <p className="muted">{t("loading")}</p>;
  return <div className="alert-side" data-role="alert-side" data-alert-id={id}><AlertBody d={d} full={false} /></div>;
}

export function AlertsHome() {
  const lang = useLang();
  const basic = useBasicMode();
  // ?device=<key>: only the alerts about one host (the host page's "and N more" leads here)
  const [params, setParams] = useSearchParamsHere();  // its answers come back after the user may have left
  const device = params.get("device");
  const days = PERIODS.includes(params.get("days") ?? "7") ? params.get("days") ?? "7" : "7";
  const cat = (params.get("category") ?? "") as Category;
  const onlyNew = params.get("only_new") === "true";
  // one level or several ("critical,high"); a word that is no level (an address typed by hand) is left out
  const levels = (params.get("severity") ?? "").split(",").filter((level) => LEVEL_KEYS.includes(level));
  const severity = LEVEL_KEYS.filter((level) => levels.includes(level)).join(",");
  const withdrawn = params.get("withdrawn") === "true";
  const text = params.get("text") ?? "";
  const [typed, setTyped] = useState(text);
  useEffect(() => setTyped(text), [text]);  // back and forward: the box says what the list was searched for
  useBackForward((p) => setTyped(p.get("text") ?? ""));
  const mainHost = params.get("host");         // only the alerts filed under one host: picked from the by-host view
  const byHost = params.get("view") === "host" && !mainHost && !device;
  const page = Math.max(1, Number(params.get("page") ?? 1) || 1);
  const selectedId = params.get("alert");
  const scrollDetailOnSelection = useRef(false);
  const updateView = (changes: Record<string, string | null>, replace = false) => {
    // From the address as it is now, not as this draw of the page had it: the first alert is selected when the list
    // arrives, and a click made at that moment (another view, a filter) was written over.
    setParams(() => {
      const next = new URLSearchParams(window.location.search);
      for (const [key, value] of Object.entries(changes)) {
        if (value === null || value === "") next.delete(key);
        else next.set(key, value);
      }
      return next;
    }, { replace });
  };
  const scrollDetailIntoView = useCallback(() => {
    const pane = document.querySelector<HTMLElement>("[data-role=alert-detail-pane]");
    const content = pane?.closest<HTMLElement>("main.content");
    if (!pane || !content) return;
    if (pane.getBoundingClientRect().top > content.getBoundingClientRect().bottom) {
      pane.scrollIntoView({ block: "nearest", behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
    }
  }, []);
  const navigate = useNavigate();
  const location = useLocation();
  const focusSide = useRef(false);
  const selectAlert = (id: string, byKey = false) => {
    if (window.matchMedia(PHONE).matches) {
      // on a phone the alert is a page of its own; "back" returns here, to the same list, scrolled where it was
      const list = new URLSearchParams(window.location.search);
      list.set("alert", id);
      keepVisit();
      void navigate(`/alerts/${id}`, { state: { from: `${location.pathname}?${list.toString()}` } });
      return;
    }
    focusSide.current = byKey;
    if (selectedId === id) {
      scrollDetailIntoView();
      if (byKey) focusSoon("[data-role=alert-detail-pane] [data-role=alert-summary]");
    }
    else scrollDetailOnSelection.current = true;
    updateView({ alert: id }, true);  // the alert beside the list is no step of its own for Back
  };
  useEffect(() => {
    if (!scrollDetailOnSelection.current) return;
    scrollDetailOnSelection.current = false;
    scrollDetailIntoView();
  }, [selectedId, scrollDetailIntoView]);
  // "New" is measured against when this page was opened BEFORE this visit. Opening it marks everything seen for the
  // next visit and answers that earlier time, which is kept for as long as the page stays open: changing the page,
  // the period or the filter must not age the alerts being looked at.
  // Back from an alert opened from here is the same visit: its time is kept (A46).
  const [seenBefore, setSeenBefore] = useState<string | null>(() => visit?.returning ? visit.seenBefore : null);
  // the time could not be read: nothing is called new, and "only new" says it cannot tell (not an empty list)
  const [seenUnread, setSeenUnread] = useState(false);
  const status = useShellStatus();
  const statusAtSeen = useRef<unknown>(undefined);  // the frame's figures from before this page marked them seen
  const statusNow = useRef(status);
  statusNow.current = status;
  const markSeen = useCallback((keep: boolean) => {
    setSeenUnread(false);
    void call("alerts.mark_seen").then((env) => {
      statusAtSeen.current = statusNow.current;
      if (env.ok && env.data) { if (!keep) setSeenBefore(env.data.previous); }
      else if (!keep) setSeenUnread(true);
      notifyShellStatus();
    });
  }, []);
  const asked = useRef(false);
  useEffect(() => {
    if (asked.current) return;
    asked.current = true;
    const returning = Boolean(visit?.returning && visit.seenBefore);
    markSeen(returning);
  }, [markSeen]);
  function keepVisit() {
    visit = { seenBefore, scroll: content()?.scrollTop ?? 0, returning: true };
  }
  const restoring = useRef(visit?.returning ? visit.scroll : null);
  useEffect(() => () => {
    // left for anything but one of its alerts: the next opening is a new visit
    if (!window.location.pathname.startsWith("/alerts/")) visit = null;
  }, []);
  const [reload, setReload] = useState(0);
  const paged = useRef(false);
  const loadNew = () => { markSeen(true); setReload((n) => n + 1); };
  // What an answer was asked for stays with it: a list shown, or its first alert selected, after another host was
  // picked would put one host's alert under another's name.
  const scope = byHost ? "hosts" : `${mainHost ?? ""}|${device ?? ""}`;
  const asking = [scope, days, cat, onlyNew, severity, withdrawn, text, page].join("|");
  const [answer, setAnswer] = useState<{ list: AlertListData | null; hosts: AlertHostList | null; scope: string; asked: string; days: string; at: string } | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  // the period's counts, in either; only those of the period on the page (another's would be said as this one's)
  const head = answer && answer.days === days ? answer.list ?? answer.hosts ?? null : null;
  const ready = answer?.scope === scope && (!error || answer.asked === asking);
  const [expanded, setExpanded] = useState<Set<number>>(() => new Set());

  useEffect(() => {
    if (seenBefore === null && (!seenUnread || onlyNew)) return;  // "only new" without the time: nothing to ask
    const query: Record<string, string> = { days, page: String(page) };
    if (seenBefore !== null) query.new_after = seenBefore;
    if (cat) query.category = cat;
    if (onlyNew) query.only_new = "true";
    if (severity) query.severity = severity;
    if (withdrawn) query.withdrawn = "true";
    if (text) query.text = text;
    if (device) query.device = device;
    else query.group = "true";
    if (mainHost) query.main_host = mainHost;
    let live = true;
    const got = (list: AlertListData | null, hosts: AlertHostList | null, failed: ApiError | null) => {
      if (!live) return;
      if (list || hosts) setAnswer({ list, hosts, scope, asked: asking, days, at: new Date().toISOString() });
      setError(list || hosts ? null : failed);
    };
    if (byHost) void call("alerts.by_host", undefined, undefined, query).then((env) => got(null, env.ok ? env.data : null, env.error));
    else void call("alerts.list", undefined, undefined, query).then((env) => got(env.ok ? env.data : null, null, env.error));
    return () => { live = false; };
  }, [days, cat, onlyNew, severity, withdrawn, text, page, seenBefore, seenUnread, device, mainHost, byHost, reload]);  // eslint-disable-line react-hooks/exhaustive-deps

  // What a search, a filter or another page found, said (the list changes where a screen reader is not); a page that
  // is no longer there (the list got shorter) is the last one, in the address too.
  const said = useRef<string | null>(null);
  useEffect(() => {
    if (!answer || answer.asked !== asking) return;
    const got = answer.list ?? answer.hosts;
    if (got && got.page !== page) { updateView({ page: String(got.page) }, true); return; }
    const key = `${asking}|${reload}`;
    if (said.current !== null && said.current !== key) {
      announce(answer.hosts ? t("alerts_total_hosts", { hosts: String(answer.hosts.total), n: String(answer.hosts.alerts_total) })
        : t("alerts_total", { n: String(answer.list?.alerts_total ?? 0) }));
    }
    said.current = key;
    if (paged.current) {  // another page: from its first row, not where the last one ended
      paged.current = false;
      document.querySelector<HTMLElement>("[data-role=alert-filters]")?.scrollIntoView({ block: "start" });
    }
    if (restoring.current !== null) {  // back from one of its alerts: where the list was, and that alert's row
      const top = restoring.current;
      restoring.current = null;
      window.requestAnimationFrame(() => { const main = content(); if (main) main.scrollTop = top; });
      if (selectedId) focusSoon(`[data-role=alert-list] tr[data-row="${selectedId}"]`);
    }
  }, [answer, asking]);  // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!answer?.list || answer.asked !== asking) return;
    const data = answer.list;
    const chosen = selectedId === null ? null : Number(selectedId);
    if (chosen !== null && data.items.some((item) => item.group_ids.includes(chosen))) return;
    const first = data.items[0]?.id;
    if (String(first ?? "") !== selectedId) updateView({ alert: first === undefined ? null : String(first) }, true);
  }, [answer, selectedId, asking]);

  const data = answer?.list ?? null;
  const hosts = answer?.hosts ?? null;
  const c = head?.counts;
  const period = (
    <label className="inline-label">
      {t("alerts_period")}
      <select name="days" value={days} onChange={(e) => updateView({ days: e.target.value, page: "1" })}>
        {PERIODS.map((d) => <option key={d} value={d}>{t("alerts_period_days", { n: d })}</option>)}
      </select>
    </label>
  );
  // counts are the period's before the filters: alerts that are there (illumio-ops's own) are never hidden by a filter
  // that matches none, and the period can still be widened from here
  if (status && !status.pce_configured && c && Object.values(c).every((n) => n === 0)) {
    return (
      <section className="page" data-role="alerts-home">
        <PageHead title={t("nav_alerts")} purpose={t("purpose_alerts")}>{period}</PageHead>
        <Setup channelsOn={status.channels_on} />
      </section>
    );
  }
  const pages = head ? Math.max(1, Math.ceil(head.total / head.page_size)) : 1;
  // the alerts fired since this page marked them seen, as the frame reads them each minute (shell.status): offered,
  // never put in place of the list being read
  const fresh = status && status !== statusAtSeen.current && statusAtSeen.current !== undefined ? status.new_alerts : 0;
  const empty = text ? t("alerts_none_text", { text }) : withdrawn ? t("alerts_none_withdrawn") : onlyNew ? t("alerts_none_new") : t("alerts_none");
  const unsaid = data?.items.some((a) => a.deliveries[0]?.status === "not_notified");
  const categories = basic ? BASIC_CATEGORIES : ALL_CATEGORIES;
  return (
    <section className="page" data-role="alerts-home">
      <PageHead title={t("nav_alerts")} purpose={t("purpose_alerts")}>
        {status?.channels_on && !status.paused_until && <Link to="/alert-rules?tab=channels" data-role="pause-link">{t("pause_add")}</Link>}
        {period}
      </PageHead>
      {head && !error && <p className="page-conclusion" data-role="page-conclusion">{conclusion(head, days)}</p>}
      {fresh > 0 && <p className="notice alerts-new-banner" data-role="alerts-new" role="status">
        <span>{t("alerts_new_since_open", { n: String(fresh), time: answer ? shortTime(answer.at) : "" })}</span>
        <button type="button" className="btn-quiet" data-role="alerts-load-new" onClick={loadNew}>{t("alerts_load_new")}</button>
      </p>}
      {seenUnread && <p className="notice" data-role="seen-unread">{t("alerts_seen_unread")}{" "}
        <button type="button" className="btn-text" onClick={() => markSeen(false)}>{t("btn_try_again")}</button></p>}
      <Attention />
      {status && status.pce_configured && !status.channels_on && (
        <p className="notice" data-role="no-channel">{t("alerts_no_channel")} <Link to="/alert-rules?tab=channels">{t("alerts_no_channel_link")}</Link></p>
      )}
      {status?.paused_until && (
        <p className="notice" data-role="alerts-paused">{t(status.pause_keeps_critical ? "alerts_paused_keep" : "alerts_paused", { end: shortTime(status.paused_until) })}{" "}
          <Link to="/alert-rules?tab=channels">{t("alerts_paused_link")}</Link></p>
      )}
      {status && (["failing", "partial"] as const).map((how) => {
        const channels = how === "failing" ? status.channels_failing : status.channels_partial;
        return channels.length > 0 && (
          <p key={how} className="notice" data-role={`channels-${how}`}>
            {t(how === "failing" ? "alerts_channels_failing" : "alerts_channels_partial", { channels: channels.map((c) => word(CHANNEL_KEYS, c)).join(t("list_separator")) })}
            {" "}<Link to="/alert-rules?tab=channels">{t("alerts_channels_link")}</Link>
          </p>);
      })}
      {basic && (
        <div className="needs-advanced" data-role="basic-mode-box">
          <p><Tag tone="muted">● {t("mode_basic")}</Tag> {t("home_basic_now")}</p>
          <p><Tag tone="adv">◆ {t("mode_advanced")}</Tag> {t("home_basic_advanced_adds")}</p>
          <p className="hint">{t("home_basic_investigate")}</p>
          <Link to="/system/collection">{t("needs_advanced_link")}</Link>
        </div>
      )}
      <KpiStrip items={[
        { key: "critical", label: t("severity_critical"), value: c ? c.critical : error ? null : undefined, tone: "crit" },
        { key: "high", label: t("severity_high"), value: c ? c.high : error ? null : undefined, tone: "high" },
        { key: "medium", label: t("severity_medium"), value: c ? c.medium : error ? null : undefined, tone: "med" },
        { key: "low", label: t("severity_low"), value: c ? c.low : error ? null : undefined },
        { key: "grouped", label: t("alerts_kpi_grouped"), value: c ? c.grouped : error ? null : undefined },
      ]} selectedKeys={levels} selectableKeys={LEVEL_KEYS} groupLabel={t("alerts_col_severity")}
        // each level is a toggle: critical and high together, or one alone
        onSelect={(key) => updateView({ severity: LEVEL_KEYS.filter((level) => level === key ? !levels.includes(key) : levels.includes(level)).join(",") || null, page: "1" })} />
      {device && (
        <p className="row" data-role="alert-device-filter">
          <span>{t("alerts_device_filter", { name: data?.device_name ?? device.replace(/^ip:/, "") })}</span>
          <button type="button" className="btn-text" onClick={() => updateView({ device: null, page: "1" })}>{t("alerts_device_clear")}</button>
        </p>
      )}
      {mainHost && (
        <p className="row" data-role="alert-host-filter">
          <span>{mainHost === NO_HOST ? t("alerts_host_none") : t("alerts_device_filter", { name: data?.device_name ?? mainHost.replace(/^ip:/, "") })}</span>
          <button type="button" className="btn-text" onClick={() => updateView({ host: null, view: "host", alert: null, page: params.get("host_page"), host_page: null })}>{t("alerts_host_back")}</button>
          <button type="button" className="btn-text" onClick={() => updateView({ host: null, view: null, alert: null, page: "1", host_page: null })}>{t("alerts_device_clear")}</button>
        </p>
      )}
      <div className="filter-bar" data-role="alert-filters">
        <div className="chips-row" role="group" aria-label={t("alerts_type")}>
          {categories.map((k) => (
            <button key={k || "all"} type="button" className="chip-btn" aria-pressed={cat === k}
                    data-category={k || "all"} onClick={() => updateView({ category: k || null, page: "1" })}>
              {k ? categoryWord(k) : t("alerts_all")}
            </button>
          ))}
        </div>
        {!device && !mainHost && <Segmented label={t("alerts_view")} role="alert-view" value={byHost ? "host" : "time"}
                   options={[{ value: "time", label: t("alerts_view_time") }, { value: "host", label: t("alerts_view_host") }]}
                   onChange={(v) => updateView({ view: v === "host" ? "host" : null, alert: null, page: "1" })} />}
        <Segmented label={t("alerts_seen_filter")} role="alert-seen" value={onlyNew ? "new" : "all"}
                   options={[{ value: "all", label: t("alerts_all") },
                             { value: "new", label: t("alerts_only_new"), count: head?.new_matching || undefined }]}
                   onChange={(v) => updateView({ only_new: v === "new" ? "true" : null, page: "1" })} />
        <form className="row" role="search" onSubmit={(e) => { e.preventDefault(); updateView({ text: typed.trim() || null, alert: null, page: "1" }); }}>
          <input name="text" type="search" maxLength={200} aria-label={t("alerts_search")} placeholder={t("alerts_search")}
                 value={typed} onChange={(e) => { setTyped(e.target.value); if (e.target.value === "" && text) updateView({ text: null, page: "1" }); }} />
          <button type="submit" className="btn-quiet">{t("btn_search")}</button>
        </form>
      </div>
      {error && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
      {!(head && ready) && !error && !(seenUnread && onlyNew) && <p className="muted" data-role="alerts-loading">{t("loading")}</p>}
      {seenUnread && onlyNew && <p className="muted" data-role="only-new-unknown">{t("alerts_only_new_unknown")}</p>}
      {head && ready && !(seenUnread && onlyNew) && (
        <div className={byHost ? undefined : "split"}
             // Escape in the alert beside the list: back to its row
             onKeyDown={(e) => {
               if (e.key !== "Escape" || !(e.target as Element).closest("[data-role=alert-detail-pane]") || !selectedId) return;
               const row = data?.items.find((a) => a.group_ids.includes(Number(selectedId)))?.id;
               if (row !== undefined) { e.preventDefault(); focusSoon(`[data-role=alert-list] tr[data-row="${row}"]`); }
             }}
             // the alert opened on its own page: this list, as it is now, is where "back" returns
             onClickCapture={(e) => { if ((e.target as Element).closest("a[href^='/alerts/']")) keepVisit(); }}>
          <div className="stack">
            {withdrawn && <p className="notice" data-role="withdrawn-note">{t("alerts_withdrawn_showing")}</p>}
            <div className="row list-notes">
            <p className="hint" data-role="alert-total">
              {hosts ? t("alerts_total_hosts", { hosts: String(hosts.total), n: String(hosts.alerts_total) }) : t("alerts_total", { n: String(head.alerts_total) })}
              {withdrawn
                ? <> · <button type="button" className="btn-text" data-role="withdrawn-back"
                    onClick={() => updateView({ withdrawn: null, page: "1" })}>{t("alerts_withdrawn_back")}</button></>
                : head.counts.withdrawn > 0 && <> · <button type="button" className="btn-text" data-role="withdrawn-show"
                    onClick={() => updateView({ withdrawn: "true", severity: null, only_new: null, category: null, page: "1" })}>
                    {t("alerts_withdrawn_more", { n: String(head.counts.withdrawn) })}</button></>}
            </p>
            {unsaid && <p className="hint" data-role="blank-delivery">{t("alerts_blank_delivery")}</p>}
            {answer && <p className="hint" data-role="alerts-read-at">{t("alerts_read_at", { time: formatTime(answer.at, lang) })}</p>}
            </div>
            {head.hosts_recorded_since && (byHost || mainHost) && (
              <p className="hint" data-role="alerts-since">{t("host_alerts_since", { date: formatTime(head.hosts_recorded_since, lang) })}</p>
            )}
            {hosts && <ByHost data={hosts} empty={empty} onPick={(key) => updateView({ host: key, alert: null, page: "1", host_page: String(page) })} />}
            {data && <div data-role="alert-list">
              <DataTable<AlertItem>
                rows={data.items}
                rowKey={(a) => String(a.id)}
                selected={data.items.find((a) => a.group_ids.includes(Number(selectedId)))?.id.toString() ?? null}
                onRowClick={(a, byKey) => selectAlert(String(a.id), byKey)}
                empty={empty}
                columns={[
                  { key: "time", label: t("alerts_col_time"), kind: "time", render: (a) => (
                    <span title={formatTime(a.fired_at, lang)} data-new={a.is_new || undefined}>
                      {a.is_new && <span className="new-dot" role="img" aria-label={t("alerts_new_mark")} />}
                      {shortTime(a.fired_at)}
                    </span>) },
                  { key: "sev", label: t("alerts_col_severity"), render: (a) => <SeverityTag severity={a.severity} /> },
                  { key: "title", label: t("alerts_col_alert"), render: (a) => (
                    <div data-alert-id={a.id}>
                      <div>{a.summary}{a.group_size > 1 && <> <button type="button" className="btn-text alert-group-toggle"
                        aria-expanded={expanded.has(a.id)}
                        aria-label={t(expanded.has(a.id) ? "alerts_group_collapse" : "alerts_group_expand", { n: String(a.group_size) })}
                        onClick={(e) => { e.stopPropagation(); setExpanded((old) => {
                          const next = new Set(old);
                          if (next.has(a.id)) next.delete(a.id); else next.add(a.id);
                          return next;
                        }); }}>×{a.group_size}</button></>}</div>
                      <div className="hint">{categoryWord(a.category)} · {a.rule_name}
                        {(a.devices.length > 0 || a.src || a.dst || a.rule_type === "system") && <> · <AlertHosts a={a} /></>}
                        {a.recovered_at && <span data-role="recovered-at"> · {t("alert_recovered_short", { at: shortTime(a.recovered_at) })}</span>}</div>
                      {expanded.has(a.id) && a.group_size > 1 && <div className="alert-group-members" data-role="alert-group-members">
                        {a.group_ids_truncated && <p className="hint">{t("alerts_group_limit", { n: String(a.group_size) })}</p>}
                        {a.group_members.map((member) => <button key={member.id} type="button" className="btn-text"
                          data-member-id={member.id}
                          aria-current={selectedId === String(member.id) ? "true" : undefined}
                          onClick={(e) => { e.stopPropagation(); selectAlert(String(member.id)); }}>
                          <time dateTime={member.fired_at} title={formatTime(member.fired_at, lang)}>{shortTime(member.fired_at)}</time>
                          {" · "}{member.summary}
                        </button>)}
                      </div>}
                    </div>
                  ) },
                  { key: "delivery", label: t("alerts_col_delivery"), nowrap: true, render: (a) => <Deliveries item={a} /> },
                ]}
              />
            </div>}
            {(pages > 1 || page > 1) && (
              <div className="row">
                <button type="button" className="btn-quiet" disabled={page <= 1} onClick={() => { paged.current = true; updateView({ page: String(page - 1) }); }}>{t("page_prev")}</button>
                <span className="hint">{t("page_of", { page: String(page), pages: String(pages) })}</span>
                <button type="button" className="btn-quiet" disabled={page >= pages} onClick={() => { paged.current = true; updateView({ page: String(page + 1) }); }}>{t("page_next")}</button>
              </div>
            )}
          </div>
          {!byHost && selectedId !== null && Number.isInteger(Number(selectedId)) && (
              <DetailPane label={t("alert_detail_title")} dataRole="alert-detail-pane">
              <Side key={Number(selectedId)} id={Number(selectedId)} focusOnLoad={focusSide.current} />
            </DetailPane>
          )}
        </div>
      )}
    </section>
  );
}

/** Bookmarks of the old list page land on the home page with their filters. */
function AlertsRedirect() {
  const { search } = useLocation();
  return <Navigate to={`/${search}`} replace />;
}

registerNav({ section: "watch", path: "/", labelKey: "nav_alerts", order: 10, component: AlertsHome, badge: "new" });
registerNav({ section: "watch", path: "/alerts", labelKey: "nav_alerts", order: 10, component: AlertsRedirect, hidden: true });
