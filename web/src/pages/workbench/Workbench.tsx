import { type FormEvent, type KeyboardEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { type ApiError, call } from "../../api/client";
import type {
  AggRow, DimensionTop, EventRow, FlowRow, PeerPrecedent, PullInfo, SegmentDimension, SegmentMetric, SegmentResult, WorkbenchMeta,
} from "../../api/generated";
import { formatTime } from "../../components/ProbeResults";
import { missing } from "../../components/gaps";
import { EventCaller } from "../../components/EventCaller";
import { HostLink } from "../../components/HostLink";
import { Disclosure, Purpose, Reason, TabPanel, Tabs } from "../../components/ui";
import { t, useLang } from "../../i18n";
import { decisionWord, portWord, serviceWord } from "../../terms";
import { announce } from "../../shell/announce";
import { useSearchParamsHere } from "../../shell/here";
import { useLatest } from "../../shell/requests";
import { zoneName } from "../../time";
import "./workbench.css";
import { registerNav } from "../../shell/nav";
import { QuarantineDialog, type QuarantineHost } from "../quarantine/QuarantineDialog";
import { Predicted } from "./Predicted";
import { SaveSection } from "./SaveSection";
import { type Dim, EVENT_DIMS, FLOW_DIMS, OPEN_BY_DEFAULT, type Req, addValue, chips, chosen, dimId } from "./conditions";

// Literal maps: i18n keys are never built from data.
const DIM_KEYS: Record<string, string> = {
  src_host: "wb_dim_src_host", dst_host: "wb_dim_dst_host", src_label: "wb_dim_src_label", dst_label: "wb_dim_dst_label",
  service: "wb_dim_service", initiator_process: "wb_dim_initiator_process", initiator_user: "wb_dim_initiator_user",
  service_process: "wb_dim_service_process", service_user: "wb_dim_service_user", decision: "wb_dim_decision",
  direction: "wb_dim_direction", event_type: "wb_dim_event_type", event_host: "wb_dim_event_host",
  event_severity: "wb_dim_event_severity", actor: "wb_dim_actor",
};
const METRIC_KEYS: Record<string, string> = {
  flows: "wb_metric_flows", connections: "wb_metric_connections", distinct_dst: "wb_metric_distinct_dst",
  distinct_src: "wb_metric_distinct_src", distinct_ports: "wb_metric_distinct_ports", bytes: "wb_metric_bytes",
  events: "wb_metric_events",
};
const HOST_DIMS = new Set<string>(["src_host", "dst_host", "event_host"]);
const HOST_KEY = /^(\/orgs\/\d+\/workloads\/|ip:)/;  // what the host profile takes (an event's VEN href is not)
const WORKLOAD = /^\/orgs\/\d+\/workloads\//;  // only a managed workload can be quarantined
function hostStateTag(key: string, managed: boolean | null | undefined) {
  if (key.startsWith("ip:")) return <span className="badge">{t("host_tag_address")}</span>;
  if (WORKLOAD.test(key) && managed === false) return <span className="badge">{t("host_tag_unmanaged")}</span>;
  return null;
}
const PERIODS: [string, number][] = [["wb_period_1h", 1], ["wb_period_1d", 24], ["wb_period_7d", 168], ["wb_period_30d", 720]];

function lastHours(hours: number): { start: string; end: string } {
  const end = new Date();
  return { start: new Date(end.getTime() - hours * 3600_000).toISOString(), end: end.toISOString() };
}

function emptyFlows(hours: number): Req {
  return { mode: "flows", view: "ranking", condition: {}, metric: "flows", group_by: [{ dimension: "src_host" }],
    limit: 200, ...lastHours(hours) };
}

function decode(q: string | null): Req | null {
  if (!q) return null;
  try {
    return JSON.parse(q) as Req;
  } catch {
    return null;
  }
}

function hostOf(row: FlowRow, side: "src" | "dst"): string {
  return (side === "src" ? row.src_hostname : row.dst_hostname) ?? (side === "src" ? row.src_ip : row.dst_ip);
}

function Coverage({ result, bytes }: { result: SegmentResult; bytes: boolean }) {
  const lang = useLang();
  const c = result.coverage;
  const fc = result.field_coverage;
  const gaps = missing(c.gaps);
  return (
    <div className="stack" data-role="coverage">
      {gaps.length > 0 && <div className="notice" data-role="wb-gaps">{t("wb_gaps", { n: String(gaps.length) })}
        <Disclosure summary={t("wb_gaps_list")}><ul className="plain-list">
          {gaps.map(([from, to]) => <li key={`${from}|${to}`} className="num">{formatTime(from, lang)} – {formatTime(to, lang)}</li>)}
        </ul></Disclosure></div>}
      {c.truncated && <p className="notice">{t("wb_truncated")}</p>}
      {c.source !== "store" && <p className="hint">{t("wb_from_pce")}</p>}
      {result.limit_hit && <p className="hint">{t("wb_limit_hit")}</p>}
      {fc && fc.total > 0 && (
        <p className="hint" data-role="field-coverage">{t("wb_field_coverage", {
          process: String(Math.round((fc.initiator_process / fc.total) * 100)),
          user: String(Math.round((fc.initiator_user / fc.total) * 100)) })}</p>
      )}
      {bytes && fc && fc.total > 0 && fc.bytes < fc.total && (
        <p className="hint">{t("wb_bytes_coverage", { pct: String(Math.round((fc.bytes / fc.total) * 100)) })}</p>
      )}
      {result.latency_seconds !== null && result.latency_seconds > 1800 && (
        <p className="hint">{t("wb_latency", { minutes: String(Math.round(result.latency_seconds / 60)) })}</p>
      )}
    </div>
  );
}

export function Pulled({ info }: { info: PullInfo }) {
  const lang = useLang();
  if (info.source === "archive") {
    // Read from the archive files, not the PCE: which days, and what the archive does not hold of the period.
    const missing = info.missing_days ?? [];
    const unreadable = info.unreadable ?? 0;
    return (
      <div className="stack" data-role="pulled" data-source="archive">
        <p className="hint">{t("wb_archived", { start: formatTime(info.start, lang), end: formatTime(info.end, lang),
          first: info.archive_first ?? "—", last: info.archive_last ?? "—", days: String(info.archive_days ?? 0),
          rows: info.rows.toLocaleString(), at: formatTime(info.read_at, lang) })}</p>
        {missing.length > 0 && <p className="notice" data-role="archive-missing">{t("wb_archived_missing",
          { n: String(missing.length), days: missing.join(", ") })}</p>}
        {unreadable > 0 && <p className="notice">{t("wb_archived_unreadable", { n: unreadable.toLocaleString() })}</p>}
        {info.capped && info.unread_from && <p className="notice">{t("wb_archived_capped", { from: formatTime(info.unread_from, lang) })}</p>}
      </div>
    );
  }
  return (
    <div className="stack" data-role="pulled" data-source="pce">
      <p className="hint">{t("wb_pulled", { start: formatTime(info.start, lang), end: formatTime(info.end, lang),
        rows: info.rows.toLocaleString(), at: formatTime(info.read_at, lang) })}</p>
      {info.capped && info.unread_from && <p className="notice">{t("wb_pulled_capped", { from: formatTime(info.unread_from, lang) })}</p>}
      {info.truncated_windows > 0 && <p className="notice">{t("wb_pulled_truncated", { n: String(info.truncated_windows) })}</p>}
    </div>
  );
}

function DimensionBox({ req, dim, open, onToggle, onPick, names, onQuarantine, mainError }: {
  /** the page's own read failed: the same reason in each of these boxes is not said again */ mainError: ApiError | null;
  req: Req; dim: Dim; open: boolean; onToggle: () => void; onPick: (d: Dim, row: AggRow) => void;
  names: Record<string, string>; onQuarantine: (h: QuarantineHost) => void;
}) {
  const [top, setTop] = useState<DimensionTop | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [tries, setTries] = useState(0);
  const body = useMemo(() => JSON.stringify(req), [req]);

  useEffect(() => {
    if (!open) return;
    let live = true;
    const left = new AbortController();
    setTop(null);
    setError(null);
    void call("workbench.dimension", { request: JSON.parse(body) as Req, dimension: dim.dimension,
      label_key: dim.labelKey ?? null }, undefined, undefined, left.signal).then((env) => {
      if (!live) return;
      if (env.ok && env.data) setTop(env.data);
      else setError(env.error);
    });
    return () => { live = false; left.abort(); };
  }, [open, body, dim.dimension, dim.labelKey, tries]);

  const name = t(DIM_KEYS[dim.dimension] ?? dim.dimension);
  const title = dim.labelKey ? `${name}：${dim.labelKey}` : name;
  return (
    <div className="wb-dim" data-dim={dimId(dim)}>
      <button type="button" className="wb-dim-head" aria-expanded={open} onClick={onToggle}>{title}</button>
      {open && (
        <div className="wb-dim-body">
          {error && (mainError && t(mainError.message_key, mainError.params) === t(error.message_key, error.params) ? <p className="muted" data-role="wb-dim-unread">{t("wb_dim_unread")}</p>
            : <p className="form-error" role="alert">{t(error.message_key, error.params)}{" "}
                <button type="button" className="btn-quiet" data-role="wb-dim-retry" onClick={() => setTries((n) => n + 1)}>{t("btn_try_again")}</button></p>)}
          {!top && !error && <p className="muted">{t("loading")}</p>}
          {top && top.rows.length === 0 && <p className="muted">{t("wb_dim_none")}</p>}
          {top && top.rows.map((row) => {
            const key = String(row.keys[0] ?? "");
            const label = dim.dimension === "service" ? serviceWord(key)
              : row.display[0] ?? names[key] ?? (key.startsWith("ip:") ? key.slice(3) : key || "—");
            const pickable = dim.dimension !== "direction" && key !== "";
            const on = pickable && chosen(req, dim, key);
            return (
              <div key={key} className="wb-dim-item">
                <button type="button" className="wb-dim-row" data-chosen={on} disabled={!pickable || on}
                  onClick={() => onPick(dim, row)} title={label}>
                  <span className="wb-dim-label"><span className="wb-dim-name" title={label}>{label}</span>{HOST_DIMS.has(dim.dimension) && hostStateTag(key, row.managed[0])}</span>
                  <span className="wb-dim-value">{row.value.toLocaleString()}</span>
                </button>
                {HOST_DIMS.has(dim.dimension) && HOST_KEY.test(key) && (
                  <Link className="wb-dim-host" to={`/hosts?${new URLSearchParams({ key }).toString()}`}
                    aria-label={t("inv_named", { action: t("hosts_title"), name: label })} title={t("inv_named", { action: t("hosts_title"), name: label })}>↗</Link>
                )}
                {HOST_DIMS.has(dim.dimension) && WORKLOAD.test(key) && row.managed[0] === true && (
                  <button type="button" className="wb-dim-host btn-quiet" data-role="wb-quarantine"
                    aria-label={t("inv_named", { action: t("q_title"), name: label })} title={t("inv_named", { action: t("q_title"), name: label })}
                    onClick={() => onQuarantine({ key, name: label })}>⊘</button>
                )}
              </div>
            );
          })}
          {top?.limit_hit && <p className="hint">{t("wb_dim_top", { n: String(top.rows.length) })}</p>}
        </div>
      )}
    </div>
  );
}

/** The program and account a flow names on one side, under that side's host. Most flows name none: as columns of their
 * own they were two rows of dashes that pushed the table past the page (1,440 px wide). */
function RanAs({ process, user }: { process: string | null; user: string | null }) {
  const said = [process && t("wb_process", { name: process }), user && t("wb_user", { name: user })].filter(Boolean);
  return said.length === 0 ? null : <div className="hint" data-role="ran-as">{said.join(" · ")}</div>;
}

function Detail({ result, mode }: { result: SegmentResult; mode: Req["mode"] }) {
  const lang = useLang();
  const rows = result.detail ?? [];
  if (rows.length === 0) return <p className="muted">{t("wb_empty")}</p>;
  if (mode === "events") {
    return (
      <div className="table-wrap">
        <table className="table" data-role="wb-detail">
          <thead><tr><th>{t("evidence_col_time")}</th><th>{t("evidence_col_event_type")}</th><th>{t("evidence_col_status")}</th>
            <th>{t("evidence_col_severity")}</th><th>{t("evidence_col_actor")}</th><th>{t("evidence_col_caller")}</th></tr></thead>
          <tbody>
            {(rows as EventRow[]).map((r) => (
              <tr key={r.href}><td className="nowrap">{formatTime(r.timestamp, lang)}</td><td>{r.event_type}</td>
                <td>{r.status ?? "—"}</td><td>{r.severity ?? "—"}</td><td>{r.created_by_name ?? r.created_by_kind ?? "—"}</td>
                <td><EventCaller caller={r.caller} /></td></tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }
  return (
    <div className="table-wrap">
      <table className="table" data-role="wb-detail">
        <thead><tr><th>{t("evidence_col_last")}</th><th>{t("evidence_col_src")}</th><th>{t("evidence_col_dst")}</th>
          <th>{t("evidence_col_port")}</th><th>{t("evidence_col_decision")}</th><th>{t("evidence_col_connections")}</th></tr></thead>
        <tbody>
          {(rows as FlowRow[]).map((r) => (
            <tr key={r.record_key}>
              <td className="nowrap">{formatTime(r.last_detected, lang)}</td>
              <td className="wrap-any">{hostOf(r, "src")} {hostStateTag(r.src_key, r.src_managed)}
                <RanAs process={r.initiator_process} user={r.initiator_user} /></td>
              <td className="wrap-any">{hostOf(r, "dst")} {hostStateTag(r.dst_key, r.dst_managed)}
                <RanAs process={r.service_process} user={r.service_user} /></td>
              <td className="nowrap">{portWord(r.port, r.proto)}</td><td>{decisionWord(r.policy_decision)}</td>
              <td>{r.num_connections.toLocaleString()}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const PEER_STATE_KEYS: Record<string, string> = {
  no_source_dimension: "wb_peer_no_source", needs_destination: "wb_peer_needs_destination",
  basic_mode: "wb_peer_basic_mode", accumulating: "wb_peer_accumulating",
};
const PEER_ROW_KEYS: Record<string, string> = { no_group: "wb_peer_no_group", group_too_small: "wb_peer_group_too_small" };

const RANKING_FIRST = 20;  // what is read first; the rest is one click away
// A count of different things cannot be added up over the rows (two sources reach the same destination): no share.
const ADDITIVE = new Set<string>(["flows", "connections", "bytes", "events"]);

/** What the rows are a share of: every matching connection, or the sum of the rows when none was left out. */
function rankingTotal(result: SegmentResult, metric: string): number | null {
  if (!ADDITIVE.has(metric)) return null;
  if (metric === "flows" && result.field_coverage) return result.field_coverage.total || null;
  return result.limit_hit ? null : (result.ranking ?? []).reduce((sum, r) => sum + r.value, 0) || null;
}

function percent(value: number, total: number): string {
  const p = (value / total) * 100;
  return p > 0 && p < 0.1 ? "<0.1%" : `${p.toFixed(1)}%`;
}

function Ranking({ result, heads, peer, dims, metric }: {
  result: SegmentResult; heads: string[]; peer: PeerPrecedent | null; /** each level's dimension: a host level links to its host */ dims: string[];
  metric: string;
}) {
  const [all, setAll] = useState(false);
  const question = `${dims.join("|")}|${metric}`;
  useEffect(() => setAll(false), [question]);  // another ranking is read from its top again
  const levels = heads.length - 1;
  const every = result.ranking ?? [];
  if (every.length === 0) return <p className="muted">{t("wb_empty")}</p>;
  const rows = all ? every : every.slice(0, RANKING_FIRST);
  const total = rankingTotal(result, metric);
  const most = Math.max(...every.map((r) => r.value), 1);
  const first20 = every.slice(0, RANKING_FIRST).reduce((sum, r) => sum + r.value, 0);
  const showPeer = peer?.state === "ok";
  const shownKey = (r: AggRow, i: number) => {
    const k = r.keys[i];
    if (dims[i] === "service") return serviceWord(String(k ?? ""));
    const s = r.display[i] ?? (typeof k === "string" && k.startsWith("ip:") ? k.slice(3) : k);
    return s === null || s === undefined || s === "" ? "—" : String(s);
  };
  const cell = (r: AggRow, i: number) => {
    const k = r.keys[i];
    return typeof k === "string" && HOST_DIMS.has(dims[i] ?? "") && HOST_KEY.test(k)
      ? <><HostLink hostKey={k} name={shownKey(r, i)} section="connections" /> {hostStateTag(k, r.managed[i])}</> : shownKey(r, i);
  };
  return (
    <div className="table-wrap">
      <table className="table" data-role="wb-ranking">
        <thead><tr>
          {heads.map((h, i) => <th key={i} className={i === heads.length - 1 ? "wb-num" : ""}>{h}</th>)}
          <th className="wb-share">{total === null ? <span className="sr-only">{t("wb_share_bar")}</span> : t("wb_share")}</th>
          {showPeer && (
            <th className="wb-num" data-role="peer-head" title={t("wb_peer_hint")}>
              {peer.ports.length ? t("wb_peer_head_ports", { ports: peer.ports.join(", ") }) : t("wb_peer_head_any")}
            </th>
          )}
        </tr></thead>
        <tbody>
          {rows.map((r, i) => {
            const prev = rows[i - 1];
            // the same host is told by its key: two hosts of one name are two groups
            const first = levels === 1 || !prev || String(prev.keys[0] ?? "") !== String(r.keys[0] ?? "");
            return (
              <tr key={i}>
                <td className={first ? "" : "muted"}>{first ? cell(r, 0) : ""}</td>
                {levels === 2 && <td>{cell(r, 1)}</td>}
                <td className="wb-num">{r.value.toLocaleString()}</td>
                <td className="wb-share" data-role="share"><span>
                  <span className="wb-bar" aria-hidden="true"><i style={{ width: `${(r.value / most) * 100}%` }} /></span>
                  {total !== null && <span className="wb-num">{percent(r.value, total)}</span>}
                </span></td>
                {showPeer && (
                  <td className="wb-num" data-role="peer-cell">
                    {peer.values[i] === null || peer.values[i] === undefined
                      ? <Reason text={t(PEER_ROW_KEYS[peer.reasons[i] ?? ""] ?? "value_not_computed")} />
                      : peer.values[i]}
                  </td>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
      {every.length > RANKING_FIRST && (
        <p className="row wb-more" data-role="ranking-more">
          <button type="button" className="btn-quiet" aria-expanded={all} onClick={() => setAll(!all)}>
            {all ? t("wb_ranking_first", { n: String(RANKING_FIRST) }) : t("wb_ranking_rest", { n: String(every.length - RANKING_FIRST) })}
          </button>
          {total !== null && <span className="hint">{t("wb_ranking_covers", { n: String(RANKING_FIRST), pct: percent(first20, total) })}</span>}
        </p>
      )}
      {peer && peer.state !== "ok" && (
        <p className="hint" data-role="peer-note">{t(PEER_STATE_KEYS[peer.state] ?? "value_not_computed")}</p>
      )}
    </div>
  );
}

/** What the page shows is the answer to the request that asked for it: the headings, the mode and the metric are that
 * request's, never the conditions changed since (a list of events drawn as flows broke the page). */
interface Shown { req: Req; result: SegmentResult; peer: PeerPrecedent | null; pulled: PullInfo | null }

/** Where the page started from, when that could not be read: said, never replaced by another query. */
interface StartFailure { error: ApiError | null; from: "alert" | "section"; id: string }

const PERIOD_KEYS = new Set(["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Home", "End", "PageUp", "PageDown"]);

export function Workbench() {
  const [params, setParams] = useSearchParamsHere();
  // react-router hands out a new setSearchParams whenever the address changes: kept in a ref so writing the
  // conditions to the address does not run the query a second time (lab acceptance 2026-10-30)
  const setParamsRef = useRef(setParams);
  setParamsRef.current = setParams;
  const [meta, setMeta] = useState<WorkbenchMeta | null>(null);
  const [req, setReq] = useState<Req | null>(null);
  const [alertId, setAlertId] = useState<string | null>(null);
  // the conditions the alert's evidence brought: taking the alert away takes them away too
  const alertBase = useRef<Req | null>(null);
  const [shown, setShown] = useState<Shown | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [startFailure, setStartFailure] = useState<StartFailure | null>(null);
  const [busy, setBusy] = useState(false);
  const [quarantine, setQuarantine] = useState<QuarantineHost | null>(null);
  const [open, setOpen] = useState<Set<string>>(new Set(OPEN_BY_DEFAULT));
  const [names, setNames] = useState<Record<string, string>>({});
  const [text, setText] = useState("");
  // the period named in the list ("" while the request's own start and end are not one of the list's), and the one a
  // keyboard has moved to but not yet chosen: an arrow key moves, Enter or leaving the list chooses
  const [period, setPeriod] = useState("");
  const [periodPick, setPeriodPick] = useState("");
  const periodByKey = useRef(false);
  const lang = useLang();

  useEffect(() => {
    void call("workbench.meta").then((env) => { if (env.ok && env.data) setMeta(env.data); });
    // the PCE objects a condition names (an alert's evidence can carry them) are shown by name
    void call("alert_rules.condition_choices").then((env) => {
      if (!env.ok || !env.data) return;
      const objects = [...env.data.ip_lists, ...env.data.label_groups, ...env.data.services];
      setNames((prev) => ({ ...Object.fromEntries(objects.map((o) => [o.href, o.name])), ...prev }));
    });
  }, []);

  // start: the URL's request, else an alert's evidence, else a saved section, else the last day. Again whenever the
  // address changes to one this page did not write (the menu's link, the browser's back and forward).
  const written = useRef<string | null>(null);
  const startLatest = useLatest();
  const begin = useCallback((p: URLSearchParams) => {
    const latest = startLatest();
    const fromUrl = decode(p.get("q"));
    const alert = p.get("alert");
    // a section saved in a custom report, reopened (5.x saved queries): its conditions on the default period
    const custom = p.get("custom");
    const section = p.get("section");
    setStartFailure(null);
    setError(null);
    if (fromUrl) {
      alertBase.current = null;
      setPeriod("");
      setPeriodPick("");
      setReq(fromUrl);
      setAlertId(alert);
    } else if (alert) {
      setReq(null);
      void call("workbench.from_alert", undefined, { alert_id: alert }).then((env) => {
        if (!latest()) return;
        if (env.ok && env.data) {
          alertBase.current = env.data.request;
          setPeriod("");
          setPeriodPick("");
          setReq({ ...env.data.request, view: "detail" });
          setAlertId(alert);
        } else setStartFailure({ error: env.error, from: "alert", id: alert });
      });
    } else if (custom !== null && section !== null) {
      setReq(null);
      void call("custom_reports.section_request", undefined, { report_id: custom, index: section }).then((env) => {
        if (!latest()) return;
        if (env.ok && env.data) {
          alertBase.current = null;
          setPeriod("");
          setPeriodPick("");
          setAlertId(null);
          setReq(env.data.request);
        } else setStartFailure({ error: env.error, from: "section", id: custom });
      });
    } else {
      alertBase.current = null;
      setPeriod("24");
      setPeriodPick("24");
      setAlertId(null);
      setReq(emptyFlows(24));
    }
  }, [startLatest]);
  const asked = params.toString();
  useEffect(() => {
    if (asked === written.current) return;
    begin(new URLSearchParams(asked));
  }, [asked, begin]);

  // only the latest query's answer is shown: a slower earlier one arriving last must not replace it
  const runSeq = useRef(0);
  const running = useRef<AbortController | null>(null);
  useEffect(() => () => running.current?.abort(), []);
  const run = useCallback(async (r: Req) => {
    const seq = ++runSeq.current;
    setBusy(true);
    running.current?.abort();
    running.current = new AbortController();
    const env = await call("workbench.run", { request: r }, undefined, undefined, running.current.signal);
    if (seq !== runSeq.current) return;
    setBusy(false);
    if (env.ok && env.data) {
      setShown({ req: r, result: env.data.result, peer: env.data.peer ?? null, pulled: env.data.pulled });
      // a host the address names by href (a reload, a shared link) is shown by name; a name picked here stays
      const named = env.data.names ?? {};
      if (Object.keys(named).length) setNames((prev) => ({ ...named, ...prev }));
      setError(null);
      announce(t("wb_done", { n: String((env.data.result.view === "ranking" ? env.data.result.ranking : env.data.result.detail)?.length ?? 0) }));
    } else {
      // an earlier answer kept under a failed one would read as this query's
      setShown(null);
      setError(env.error);
    }
  }, []);

  useEffect(() => {
    if (!req) return;
    const next = new URLSearchParams();
    next.set("q", JSON.stringify(req));
    if (alertId) next.set("alert", alertId);
    written.current = next.toString();
    setParamsRef.current(next, { replace: true });
    void run(req);
  }, [req, alertId, run]);

  if (!req) {
    return (
      <section className="page wb" data-role="workbench">
        <div className="page-head">
          <div className="page-title"><h1>{t("nav_workbench")}</h1><Purpose>{t("purpose_investigate")}</Purpose></div>
        </div>
        {startFailure ? (
          <div className="card stack" data-role="wb-start-failed">
            <p className="form-error" role="alert">
              {t(startFailure.from === "alert" ? "wb_start_alert_failed" : "wb_start_section_failed", { id: startFailure.id })}{" "}
              {startFailure.error && t(startFailure.error.message_key, startFailure.error.params)}
            </p>
            <div className="row">
              <button type="button" className="btn-quiet" data-role="wb-start-retry" onClick={() => begin(new URLSearchParams(asked))}>
                {t("btn_try_again")}
              </button>
              {startFailure.from === "alert" && <Link to={`/alerts/${startFailure.id}`}>{t("wb_back_to_alert", { id: startFailure.id })}</Link>}
              <Link to="/investigate" data-role="wb-start-fresh">{t("wb_start_fresh")}</Link>
            </div>
          </div>
        ) : <p className="muted">{t("loading")}</p>}
      </section>
    );
  }

  const update = (patch: Partial<Req>) => setReq({ ...req, ...patch } as Req);
  const pick = (d: Dim, row: AggRow) => {
    const next = addValue(req, d, row);
    const key = String(row.keys[0] ?? "");
    if (row.display[0]) setNames({ ...names, [key]: row.display[0] });
    if (next) setReq(next);
  };
  const dims: Dim[] = req.mode === "events" ? EVENT_DIMS.map((d) => ({ dimension: d }))
    : [...FLOW_DIMS.slice(0, 2).map((d) => ({ dimension: d })),
       ...(meta?.label_keys ?? []).flatMap((k) => [{ dimension: "src_label" as SegmentDimension, labelKey: k },
         { dimension: "dst_label" as SegmentDimension, labelKey: k }]),
       ...FLOW_DIMS.slice(2).map((d) => ({ dimension: d }))];
  const groupDims = req.mode === "events" ? EVENT_DIMS : FLOW_DIMS.filter((d) => d !== "direction");
  const metrics: SegmentMetric[] = req.mode === "events" ? ["events"]
    : ["flows", "connections", "distinct_dst", "distinct_src", "distinct_ports", "bytes"];
  const setGroup = (i: number, value: string) => {
    const g = [...(req.group_by ?? [])];
    if (value === "") g.splice(i);
    else g[i] = { dimension: value as SegmentDimension };
    update({ group_by: (g.length ? g : [{ dimension: groupDims[0] }]) as Req["group_by"] });
  };
  const switchMode = (mode: Req["mode"]) => {
    if (mode === req.mode) return;  // the mode already shown: the conditions built in it stay
    const { start, end } = req;
    alertBase.current = null;
    setAlertId(null);
    setReq(mode === "events"
      ? { mode: "events", view: "detail", start, end, limit: 200 }
      : { ...emptyFlows(24), start, end });
  };
  const choosePeriod = (value: string) => {
    setPeriodPick(value);
    if (value === "" || value === period) return;
    setPeriod(value);
    update(lastHours(Number(value)));
  };
  const periodKey = (e: KeyboardEvent<HTMLSelectElement>) => {
    if (e.key === "Enter") {
      e.preventDefault();
      choosePeriod(periodPick);
    } else if (!e.altKey && PERIOD_KEYS.has(e.key)) periodByKey.current = true;
  };
  const removeAlert = async () => {
    const id = alertId;
    let base = alertBase.current;
    if (!base && id) {
      const env = await call("workbench.from_alert", undefined, { alert_id: id });
      base = env.ok && env.data ? env.data.request : null;
    }
    alertBase.current = null;
    setAlertId(null);
    // what the alert put in, taken out; what was added here since stays
    const theirs = new Set(base ? chips(base, {}).map((c) => c.id) : []);
    setReq((now) => (now ? chips(now, {}).filter((c) => theirs.has(c.id)).reduce((r, c) => c.remove(r), now) : now));
    announce(t(base ? "wb_alert_removed" : "wb_alert_unlinked"));
  };
  const search = (e: FormEvent) => {
    e.preventDefault();
    if (req.mode === "events") update({ actor: text.trim() || null });
    else update({ condition: { ...(req.condition ?? {}), text: text.trim() || null } });
    setText("");
  };
  const stale = shown !== null && shown.req !== req;
  const asks = shown?.req;

  return (
    <section className="page wb" data-role="workbench">
      {alertId && <p><Link to={`/alerts/${alertId}`} data-role="back-to-alert">{t("wb_back_to_alert", { id: alertId })}</Link></p>}
      <div className="page-head">
        <div className="page-title"><h1>{t("nav_workbench")}</h1><Purpose>{t("purpose_investigate")}</Purpose></div>
        <div className="chips-row" role="group" aria-label={t("wb_mode")}>
          <button type="button" className="chip-btn" aria-pressed={req.mode === "flows"} onClick={() => switchMode("flows")}>
            {t("wb_mode_flows")}
          </button>
          <button type="button" className="chip-btn" aria-pressed={req.mode === "events"} onClick={() => switchMode("events")}>
            {t("wb_mode_events")}
          </button>
        </div>
      </div>
      {quarantine && <QuarantineDialog hosts={[quarantine]} onClose={() => setQuarantine(null)} />}
      <div className="card stack" data-role="conditions">
        <div className="row">
          <label>
            {t("wb_period")}
            <select name="period" value={periodPick} onKeyDown={periodKey}
                    onBlur={() => choosePeriod(periodPick)}
                    onChange={(e) => {
                      const byKey = periodByKey.current;
                      periodByKey.current = false;
                      if (byKey) setPeriodPick(e.target.value);
                      else choosePeriod(e.target.value);
                    }}>
              {period === "" && <option value="">{t("wb_period_asked")}</option>}
              {PERIODS.map(([k, h]) => <option key={k} value={String(h)}>{t(k)}</option>)}
            </select>
          </label>
          <span className="hint num" data-role="wb-range">{`${formatTime(req.start, lang)} – ${formatTime(req.end, lang)}`} {zoneName()}</span>
          <form className="row" onSubmit={search}>
            <input name="search" aria-label={t(req.mode === "events" ? "wb_search_actor" : "wb_search")} value={text} onChange={(e) => setText(e.target.value)}
              placeholder={t(req.mode === "events" ? "wb_search_actor" : "wb_search")} />
            <button type="submit" className="btn-quiet">{t("wb_search_add")}</button>
          </form>
        </div>
        <ul className="chips" data-role="chips">
          {alertId && (
            <li className="chip" data-chip="alert">
              <Link to={`/alerts/${alertId}`}>{t("wb_from_alert", { id: alertId })}</Link>
              <button type="button" className="btn-quiet" aria-label={t("wb_remove_alert", { id: alertId })}
                      title={t("wb_remove_alert", { id: alertId })} onClick={() => void removeAlert()}>✕</button>
            </li>
          )}
          {chips(req, names).map((c) => (
            <li key={c.id} className="chip" data-chip={c.id}>
              <span>{t(c.labelKey)}{c.value && <> = {c.value}</>}</span>
              <button type="button" className="btn-quiet" aria-label={t("inv_named", { action: t("wb_remove"), name: c.value ? `${t(c.labelKey)} = ${c.value}` : t(c.labelKey) })}
                      onClick={() => setReq(c.remove(req))}>✕</button>
            </li>
          ))}
        </ul>
        {busy && meta?.mode === "lightweight" && <p className="hint" data-role="pulling">{t("wb_pulling")}</p>}
        {shown?.pulled && !stale && <Pulled info={shown.pulled} />}
      </div>
      <div className="wb-body">
        <aside className="wb-dims card" data-role="dimensions">
          <p className="hint">{t("wb_dims_hint")}</p>
          {dims.map((d) => (
            <DimensionBox key={`${req.mode}:${dimId(d)}`} req={{ ...req, view: "detail", group_by: [] } as Req} dim={d}
              open={open.has(dimId(d))} mainError={error} names={names} onPick={pick} onQuarantine={setQuarantine}
              onToggle={() => {
                const s = new Set(open);
                if (s.has(dimId(d))) s.delete(dimId(d));
                else s.add(dimId(d));
                setOpen(s);
              }} />
          ))}
        </aside>
        <div className="wb-main card stack">
          <div className="row">
            <Tabs id="wb-view" value={req.view ?? "detail"} label={t("nav_workbench")}
                  items={(["detail", "ranking"] as const).map((v) => ({ value: v, label: t(v === "detail" ? "wb_view_detail" : "wb_view_ranking") }))}
                  onChange={(v) => update(v === "ranking"
                    ? { view: v, group_by: (req.group_by?.length ? req.group_by : [{ dimension: groupDims[0] }]) as Req["group_by"] }
                    : { view: v, group_by: [] })} />
            {req.view === "ranking" && (
              <>
                {[0, 1].map((i) => (
                  <label key={i}>
                    {t(i === 0 ? "wb_group_1" : "wb_group_2")}
                    <select name={`group_${i}`} value={req.group_by?.[i]?.dimension ?? ""} onChange={(e) => setGroup(i, e.target.value)}>
                      {i === 1 && <option value="">{t("wb_group_none")}</option>}
                      {groupDims.map((d) => <option key={d} value={d}>{t(DIM_KEYS[d] ?? d)}</option>)}
                    </select>
                  </label>
                ))}
                {req.mode === "flows" && (
                  <label>
                    {t("wb_metric")}
                    <select name="metric" value={req.metric ?? "flows"} onChange={(e) => update({ metric: e.target.value as SegmentMetric })}>
                      {metrics.map((m) => <option key={m} value={m}>{t(METRIC_KEYS[m] ?? m)}</option>)}
                    </select>
                  </label>
                )}
              </>
            )}
            {busy && <span className="muted">{t("loading")}</span>}
          </div>
          {error && (
            <p className="form-error" role="alert">
              {t(error.message_key, error.params)}{" "}
              <button type="button" className="btn-quiet" data-role="wb-retry" onClick={() => void run(req)}>{t("btn_try_again")}</button>
            </p>
          )}
          <TabPanel id="wb-view" value={req.view ?? "detail"} className="stack">
            {shown && asks && (
              <div className="stack" data-role="wb-result" data-stale={stale || undefined} aria-busy={stale || undefined}>
                {stale && <p className="notice" data-role="wb-stale">{t("wb_stale")}</p>}
                <Coverage result={shown.result} bytes={asks.mode === "flows" && asks.metric === "bytes"} />
                {shown.result.view === "ranking"
                  ? <Ranking result={shown.result} peer={shown.peer} metric={asks.mode === "events" ? "events" : (asks.metric ?? "flows")} dims={(asks.group_by ?? []).map((g) => g.dimension)} heads={[...(asks.group_by ?? []).map((g) => t(DIM_KEYS[g.dimension] ?? g.dimension)),
                      t(METRIC_KEYS[asks.mode === "events" ? "events" : (asks.metric ?? "flows")] ?? "")]} />
                  : <Detail result={shown.result} mode={asks.mode} />}
              </div>
            )}
          </TabPanel>
          <SaveSection req={req} />
          {req.mode === "flows" && <Predicted req={req} />}
        </div>
      </div>
    </section>
  );
}


registerNav({ section: "analyse", path: "/investigate", labelKey: "nav_workbench", order: 20, component: Workbench });
