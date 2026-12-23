// The home page: alerts first (UI redesign spec §4.1, sample 01) — the period's counts, the list filtered by kind,
// and the selected alert beside it with its timeline, what the vendor's tools cannot show, and what to do next.
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, Navigate, useLocation } from "react-router-dom";

import { type ApiError, call } from "../../api/client";
import type { AlertDetail, AlertHostList, AlertHostRow, AlertItem, AlertList as AlertListData, AttentionCounts } from "../../api/generated";
import { formatTime } from "../../components/ProbeResults";
import { DataTable, DetailPane, KpiStrip, PageHead, Segmented, SeverityTag, Tag, shortTime, type Tone } from "../../components/ui";
import { t, useLang } from "../../i18n";
import { useSearchParamsHere } from "../../shell/here";
import { registerNav } from "../../shell/nav";
import { notifyShellStatus, useBasicMode, useShellStatus } from "../../shell/status";
import { AlertBody, AlertHosts, categoryWord } from "./AlertBody";
import { CHANNEL_KEYS, deliveryText, word } from "./common";

const NO_HOST = "none";  // the server's word for "about no host"
const PERIODS = ["1", "7", "30"];
type Category = "" | "lateral" | "anomaly" | "traffic" | "event" | "system";
// Basic mode collects no traffic: lateral, anomaly and traffic alerts cannot happen there (spec §4.6).
const BASIC_CATEGORIES: Category[] = ["", "event", "system"];
const ALL_CATEGORIES: Category[] = ["", "lateral", "anomaly", "traffic", "event", "system"];
const DELIVERY_TONE: Record<string, Tone> = {
  sent: "ok", failed: "crit", pending: "accum", not_notified: "muted", grouped: "muted", no_channel: "high",
};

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
  const sent = item.deliveries.filter((d) => d.status === "sent").length;
  const failed = item.deliveries.filter((d) => d.status === "failed");
  if (failed.length > 0) {
    return <span data-delivery="failed"><Tag tone="crit">{t("alerts_delivery_failed", { n: String(failed.length) })}</Tag></span>;
  }
  if (sent > 0) return <span data-delivery="sent"><Tag tone="ok">{t("alerts_delivery_sent", { n: String(sent) })}</Tag></span>;
  const [first] = item.deliveries;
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

function Side({ id }: { id: number }) {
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
      } else setError(env.error);
    });
    return () => { live = false; };
  }, [id]);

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
  const severity = params.get("severity") ?? "";
  const withdrawn = params.get("withdrawn") === "true";
  const text = params.get("text") ?? "";
  const [typed, setTyped] = useState(text);
  useEffect(() => setTyped(text), [text]);  // back and forward: the box says what the list was searched for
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
  const selectAlert = (id: string) => {
    if (selectedId === id) scrollDetailIntoView();
    else scrollDetailOnSelection.current = true;
    updateView({ alert: id });
  };
  useEffect(() => {
    if (!scrollDetailOnSelection.current) return;
    scrollDetailOnSelection.current = false;
    scrollDetailIntoView();
  }, [selectedId, scrollDetailIntoView]);
  // "New" is measured against when this page was opened BEFORE this visit. Opening it marks everything seen for the
  // next visit and answers that earlier time, which is kept for as long as the page stays open: changing the page,
  // the period or the filter must not age the alerts being looked at.
  const [seenBefore, setSeenBefore] = useState<string | null>(null);
  const asked = useRef(false);
  useEffect(() => {
    if (asked.current) return;
    asked.current = true;
    void call("alerts.mark_seen").then((env) => {
      setSeenBefore(env.ok && env.data ? env.data.previous : new Date().toISOString());  // unknown: nothing is called new
      notifyShellStatus();
    });
  }, []);
  // What an answer was asked for stays with it: a list shown, or its first alert selected, after another host was
  // picked would put one host's alert under another's name.
  const scope = byHost ? "hosts" : `${mainHost ?? ""}|${device ?? ""}`;
  const asking = [scope, days, cat, onlyNew, severity, withdrawn, text, page].join("|");
  const [answer, setAnswer] = useState<{ list: AlertListData | null; hosts: AlertHostList | null; scope: string; asked: string } | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const head = answer?.list ?? answer?.hosts ?? null;  // the period's counts, in either
  const ready = answer?.scope === scope && (!error || answer.asked === asking);
  const [expanded, setExpanded] = useState<Set<number>>(() => new Set());

  useEffect(() => {
    if (seenBefore === null) return;
    const query: Record<string, string> = { days, page: String(page), new_after: seenBefore };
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
      if (list || hosts) setAnswer({ list, hosts, scope, asked: asking });
      setError(list || hosts ? null : failed);
    };
    if (byHost) void call("alerts.by_host", undefined, undefined, query).then((env) => got(null, env.ok ? env.data : null, env.error));
    else void call("alerts.list", undefined, undefined, query).then((env) => got(env.ok ? env.data : null, null, env.error));
    return () => { live = false; };
  }, [days, cat, onlyNew, severity, withdrawn, text, page, seenBefore, device, mainHost, byHost]);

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
  const status = useShellStatus();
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
  const empty = text ? t("alerts_none_text", { text }) : withdrawn ? t("alerts_none_withdrawn") : onlyNew ? t("alerts_none_new") : t("alerts_none");
  const unsaid = data?.items.some((a) => a.deliveries[0]?.status === "not_notified");
  const categories = basic ? BASIC_CATEGORIES : ALL_CATEGORIES;
  return (
    <section className="page" data-role="alerts-home">
      <PageHead title={t("nav_alerts")} purpose={t("purpose_alerts")}>
        {period}
      </PageHead>
      {head && <p className="page-conclusion" data-role="page-conclusion">{conclusion(head, days)}</p>}
      <Attention />
      {status && status.pce_configured && !status.channels_on && (
        <p className="notice" data-role="no-channel">{t("alerts_no_channel")} <Link to="/alert-rules?tab=channels">{t("alerts_no_channel_link")}</Link></p>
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
        { key: "critical", label: t("severity_critical"), value: c ? c.critical : null, tone: "crit" },
        { key: "high", label: t("severity_high"), value: c ? c.high : null, tone: "high" },
        { key: "medium", label: t("severity_medium"), value: c ? c.medium : null, tone: "med" },
        { key: "low", label: t("severity_low"), value: c ? c.low : null },
        { key: "grouped", label: t("alerts_kpi_grouped"), value: c ? c.grouped : null },
      ]} selectedKey={severity || null} selectableKeys={["critical", "high", "medium", "low"]} groupLabel={t("alerts_col_severity")}
        onSelect={(key) => updateView({ severity: severity === key ? null : key, page: "1" })} />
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
      {head && !ready && !error && <p className="muted">{t("loading")}</p>}
      {head && ready && (
        <div className={byHost ? undefined : "split"}>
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
                onRowClick={(a) => selectAlert(String(a.id))}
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
                        {(a.devices.length > 0 || a.src || a.dst || a.rule_type === "system") && <> · <AlertHosts a={a} /></>}</div>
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
            {pages > 1 && (
              <div className="row">
                <button type="button" className="btn-quiet" disabled={page <= 1} onClick={() => updateView({ page: String(page - 1) })}>{t("page_prev")}</button>
                <span className="hint">{t("page_of", { page: String(page), pages: String(pages) })}</span>
                <button type="button" className="btn-quiet" disabled={page >= pages} onClick={() => updateView({ page: String(page + 1) })}>{t("page_next")}</button>
              </div>
            )}
          </div>
          {!byHost && selectedId !== null && Number.isInteger(Number(selectedId)) && (
              <DetailPane label={t("alert_detail_title")} dataRole="alert-detail-pane">
              <Side key={Number(selectedId)} id={Number(selectedId)} />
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
