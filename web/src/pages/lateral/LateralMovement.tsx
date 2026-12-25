// Lateral movement (spec §6.5.1, P6c): what could happen (exposure: reach now and once enforced, paths into critical
// assets and where to cut them), what is happening (detections), and what a suggested deny rule would block.
import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { Link, Navigate, useLocation, useSearchParams } from "react-router-dom";

import { type ApiError, call } from "../../api/client";
import type { AssetExposure, Cut, DenyProposal, EndpointFilter, ExposureResult, FocusView, Initiator, LateralInitiators, LateralPage } from "../../api/generated";
import { formatTime } from "../../components/ProbeResults";
import { HostLink } from "../../components/HostLink";
import { Disclosure, KpiStrip, NeedsAdvanced, PageHead, type Tone } from "../../components/ui";
import { t, useLang } from "../../i18n";
import { focusSoon } from "../../shell/focus";
import { useSearchParamsHere } from "../../shell/here";
import { registerNav } from "../../shell/nav";
import { decisionWord, portWord } from "../../terms";
import { DETECTOR_KEYS, SEVERITY_KEYS, SEVERITY_TONES, word } from "../alerts/common";
import { STATE_KEYS, STATE_TONES } from "../system/Lateral";
import { QuarantineDialog } from "../quarantine/QuarantineDialog";
import { Pulled } from "../workbench/Workbench";
import { Attention } from "../detect/Attention";
import { Simulation, type Suggestion } from "./Simulation";

type Port = [number, number];
type GroupEdge = [string | null, string | null, number, string];

const HOSTS_SHOWN = 20;
const WORKLOAD = /^\/orgs\/\d+\/workloads\//;  // only a managed workload can be quarantined
const GROUPS_SHOWN = 30;
const NAME_MAX = 22;  // a name longer than this is cut with "…" in the path diagram; the full name is its tooltip
const DAY_KEYS: Record<number, string> = { 1: "lat_days_1", 7: "lat_days_7", 30: "lat_days_30" };
const LIMIT_KEYS: Record<string, string> = { assets: "lat_limit_assets", cross_env: "lat_limit_cross_env" };
const GROUP_KEYS = ["app", "env"] as const;
const QUARANTINE_MAX = 50;  // what the server takes at once (services/quarantine.py MAX_BATCH)
/** A matrix cell's state in words: its colour is not read out, and not seen by everybody. */
/** A read that failed, said with a way to ask again. */
function Unread({ error, onRetry }: { error: ApiError; onRetry: () => void }) {
  return (
    <p className="form-error" role="alert">
      {t(error.message_key, error.params)}{" "}
      <button type="button" className="btn-quiet" data-role="lat-retry" onClick={onRetry}>{t("btn_try_again")}</button>
    </p>
  );
}

function cellState(st: string | undefined): string {
  return !st ? "" : st === "unknown" ? t("lat_state_unknown") : decisionWord(st);
}

function endpoint(key: string): EndpointFilter {
  return key.startsWith("ip:") ? { ips: [key.slice(3)] } : { hrefs: [key] };
}

export default function LateralMovement() {
  const [params] = useSearchParams();
  const lang = useLang();
  const [page, setPage] = useState<LateralPage | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [focus, setFocus] = useState<FocusView | null>(null);
  const [focusError, setFocusError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const [days, setDays] = useState(7);
  const [suggestion, setSuggestion] = useState<Suggestion | null>(null);
  // the button a simulation was asked from: the focus goes back there when it is closed
  const opener = useRef<HTMLElement | null>(null);
  const suggest = (s: Suggestion) => {
    opener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setSuggestion(s);
  };

  const [tries, setTries] = useState(0);
  useEffect(() => {
    let live = true;
    setError(null);
    setFocusError(null);
    void Promise.all([call("lateral.view"), call("home.focus")]).then(([env, listed]) => {
      if (!live) return;
      if (listed.ok && listed.data) setFocus(listed.data);
      else setFocusError(listed.error);
      if (env.ok && env.data) setPage(env.data);
      else setError(env.error);
    });
    return () => { live = false; };
  }, [tries]);
  const again = () => setTries((n) => n + 1);

  const section = params.get("section");
  useEffect(() => {
    if (page && section) document.getElementById(`lat-${section}`)?.scrollIntoView({ block: "start" });
  }, [page, section]);

  async function compute() {
    if (!page) return;
    const offered = page.lightweight_days.includes(days) ? days : page.lightweight_days[page.lightweight_days.length - 1] ?? 1;
    setBusy(true);
    setError(null);
    const env = await call("lateral.compute", { days: offered as 1 | 7 | 30 });
    setBusy(false);
    if (env.ok && env.data) setPage(env.data);
    else setError(env.error);
  }

  if (!page) {
    return <section className="page"><PageHead title={t("nav_detect")} purpose={t("purpose_detect")} />
      {error ? <Unread error={error} onRetry={again} /> : <p className="muted">{t("loading")}</p>}
    </section>;
  }

  const name = (key: string): string => page.names[key] ?? (key.startsWith("ip:") ? key.slice(3) : key);
  const serviceWord = ([port, proto]: Port): string => page.port_names[`${port}/${proto}`] ?? portWord(port, proto);
  const ex = page.exposure;
  const offered = page.lightweight_days.includes(days) ? days : page.lightweight_days[page.lightweight_days.length - 1];

  function suggestCut(cut: Cut, asset: string) {
    const ports = (cut.ports as Port[]);
    if (cut.kind === "edge" && cut.dst) {
      const proposal: DenyProposal = { src: endpoint(cut.src), dst: endpoint(cut.dst),
        ports: ports.map(([port, proto]) => ({ port, proto })) };
      suggest({ proposal, node: false, words: t("lat_rule_edge", { src: name(cut.src), dst: name(cut.dst),
        ports: ports.map(serviceWord).join("、") }) });
    } else {
      suggest({ proposal: { src: {}, dst: endpoint(cut.src) }, node: true,
        words: t("lat_rule_node", { host: name(cut.src), asset: name(asset) }) });
    }
  }

  function suggestEdge(src: string, dst: string, ports: Port[]) {
    suggest({ proposal: { src: endpoint(src), dst: endpoint(dst), ports: ports.map(([port, proto]) => ({ port, proto })) },
      node: false, words: t("lat_rule_edge", { src: name(src), dst: name(dst), ports: ports.map(serviceWord).join("、") }) });
  }

  return (
    <section className="page" data-role="lateral">
      <PageHead title={t("nav_detect")} purpose={t("purpose_detect")} />
      <Toc stamp={page.computed_at ?? ""} />
      <Surface page={page} />
      {/* what was just detected comes before the surface it moves on; with no detection here, the surface is the page */}
      {page.detections_available && <><Happening page={page} /><Attention view={focus} error={focusError} onRetry={again} /></>}
      <div className="card stack" data-section="status">
        {page.state === "not_computed" && (
          <p className="notice">{t("lat_not_computed")} <Link to="/system/jobs">{t("lat_open_jobs")}</Link></p>
        )}
        {page.state === "collection_off" && (
          <p className="notice">{t("lat_collection_off")} <Link to="/system/collection">{t("lat_open_collection")}</Link></p>
        )}
        {(page.state === "lightweight" || page.source === "pulled") && (
          <div className="stack" data-role="lightweight">
            <p className="hint">{t("lat_lightweight_intro")}</p>
            <div className="row">
              <label>
                {t("lat_days")}
                <select name="days" value={offered} onChange={(e) => setDays(Number(e.target.value))}>
                  {page.lightweight_days.map((d) => <option key={d} value={d}>{t(DAY_KEYS[d] ?? "lat_days_7")}</option>)}
                </select>
              </label>
              <button type="button" className="btn-primary" disabled={busy} aria-busy={busy || undefined} onClick={() => void compute()} data-role="lat-compute">
                {busy ? t("lat_computing") : t("lat_compute")}
              </button>
            </div>
            {busy && <p className="hint">{t("lat_computing_hint")}</p>}
          </div>
        )}
        {error && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
        {ex && page.computed_at && (
          <p data-role="lat-computed">{t("lat_computed", { at: formatTime(page.computed_at, lang),
            start: formatTime(ex.observation_from, lang), end: formatTime(ex.observation_to, lang), hops: String(ex.hops) })}</p>
        )}
        {page.stale && <p className="notice" data-role="lat-stale">{t("lat_stale")}</p>}
        {ex && page.last_run_failed && <p className="notice" data-role="lat-run-failed">{t("lat_run_failed")} <Link to="/system/jobs">{t("lat_open_jobs")}</Link></p>}
        {ex && page.collection_stopped && <p className="notice" data-role="lat-collection-stopped">{t("lat_collection_stopped")} <Link to="/system/collection">{t("lat_open_collection")}</Link></p>}
        {page.pull && <Pulled info={page.pull} />}
        {page.source === "pulled" && ex && (
          <p className="hint" data-role="lat-period-note">{t("lat_period_note", {
            days: String(Math.round((Date.parse(ex.observation_to) - Date.parse(ex.observation_from)) / 86_400_000)),
            setting: String(page.observation_days_setting) })}</p>
        )}
        {ex && ex.unknown_edges > 0 && <p className="hint">{t("lat_unknown_edges", { n: String(ex.unknown_edges) })}</p>}
        {ex?.limits_hit.map((l) => (
          <p key={l} className="hint" data-role="lat-limit">
            {l.startsWith("groups:") ? t("lat_limit_groups", { key: l.slice(7) }) : t(LIMIT_KEYS[l] ?? "lat_limit_other")}
          </p>
        ))}
      </div>
      {!page.detections_available && <Attention view={focus} error={focusError} onRetry={again} />}
      {suggestion && <Simulation suggestion={suggestion} criticalSet={page.critical_set} onClose={() => {
        setSuggestion(null);
        const back = opener.current;
        if (back?.isConnected) focusSoon(() => back);
      }} />}
      {ex && <Compare ex={ex} critical={page.critical_set} />}
      {ex && (
        <Assets ex={ex} critical={page.critical_set} name={name} onCut={suggestCut} />
      )}
      {ex && <Reach ex={ex} name={name} focus={params.get("host")} />}
      {ex && <Groups ex={ex} />}
      {ex && (
        <div className="card stack" id="lat-cross_env" data-section="cross-env">
          <h2>{t("lat_cross_env")}</h2>
          {ex.cross_env.length === 0 ? <p className="muted">{t("lat_cross_env_none")}</p> : (
            <div className="table-wrap">
              <table className="table" data-narrow="cards" data-role="cross-env">
                <thead><tr><th>{t("lat_col_src")}</th><th>{t("lat_col_dst")}</th><th>{t("lat_col_envs")}</th>
                  <th>{t("lat_col_ports")}</th><th>{t("lat_col_state")}</th><th><span className="sr-only">{t("table_actions")}</span></th></tr></thead>
                <tbody>
                  {ex.cross_env.map((x) => (
                    <tr key={`${x.src}>${x.dst}`}>
                      <td data-label={t("lat_col_src")}>{name(x.src)}</td><td data-label={t("lat_col_dst")}>{name(x.dst)}</td>
                      <td className="nowrap" data-label={t("lat_col_envs")}>{x.src_env} → {x.dst_env}</td>
                      <td data-label={t("lat_col_ports")}>{(x.ports as Port[]).map(serviceWord).join("、")}</td>
                      <td data-label={t("lat_col_state")}>{cellState(x.state)}</td>
                      <td><button type="button" className="btn-quiet" data-role="sim-cross"
                        aria-label={t("inv_named", { action: t("lat_simulate"), name: `${name(x.src)} → ${name(x.dst)}` })}
                        onClick={() => suggestEdge(x.src, x.dst, x.ports as Port[])}>{t("lat_simulate")}</button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {ex.cross_env_total > ex.cross_env.length && (
            <p className="hint">{t("lat_cross_env_more", { shown: String(ex.cross_env.length), total: String(ex.cross_env_total) })}</p>
          )}
        </div>
      )}
      {ex && (
        <FoldCard id="lat-footholds" section="footholds" title={t("lat_footholds")}>
          <p className="hint">{t("lat_footholds_hint")}</p>
          {!page.ransomware_unsupported && page.ransomware_unread > 0 && (
            <p className="notice" data-role="rw-unread">{t("lat_rw_unread", { n: String(page.ransomware_unread),
              total: String(page.ransomware_rated) })}</p>
          )}
          {page.ransomware_unsupported ? <p className="notice">{t("rpt_rw_unsupported")}</p>
            : ex.footholds.length === 0 && page.ransomware_rated === 0 ? <p className="muted" data-role="rw-not-rated">{t("lat_rw_not_rated")}</p>
            : ex.footholds.length === 0 ? <p className="muted">{t(page.ransomware_unread > 0 ? "lat_footholds_none_read" : "lat_footholds_none")}</p> : (
              <ul className="plain-list">
                {ex.footholds.map((f) => (
                  <li key={`${f.host}|${f.port}/${f.proto}`}>
                    <HostLink hostKey={f.host} name={name(f.host)} section="connections" />　{f.name}（{portWord(f.port, f.proto)}）
                    {f.severity && <span className="badge">{word(SEVERITY_KEYS, f.severity.toLowerCase())}</span>}
                  </li>
                ))}
              </ul>
            )}
        </FoldCard>
      )}
      {!page.detections_available && <Happening page={page} />}
      <Initiators />
    </section>
  );
}

function Compare({ ex, critical }: { ex: ExposureResult; critical: boolean }) {
  const pivotsNow = ex.hosts.filter((h) => h.pivot_now).length;
  const pivotsEnf = ex.hosts.filter((h) => h.pivot_enforced).length;
  const assetsNow = ex.assets.filter((a) => a.sources_now > 0).length;
  const assetsEnf = ex.assets.filter((a) => a.sources_enforced > 0).length;
  return (
    <div className="lat-compare" data-section="compare">
      <div className="card">
        <h2>{t("lat_now")}</h2>
        <p className="hint">{t("lat_now_hint")}</p>
        <dl className="host-facts">
          <dt>{t("lat_edges")}</dt><dd data-role="edges-now">{ex.edges_now.toLocaleString()}</dd>
          <dt>{t("lat_assets_reachable")}</dt><dd data-role="assets-now">{critical ? assetsNow : t("lat_not_set")}</dd>
          <dt>{t("lat_pivots")}</dt><dd>{pivotsNow}</dd>
        </dl>
      </div>
      <div className="card">
        <h2>{t("lat_enforced")}</h2>
        <p className="hint">{t("lat_enforced_hint")}</p>
        <dl className="host-facts">
          <dt>{t("lat_edges")}</dt><dd data-role="edges-enforced">{ex.edges_enforced.toLocaleString()}</dd>
          <dt>{t("lat_assets_reachable")}</dt><dd data-role="assets-enforced">{critical ? assetsEnf : t("lat_not_set")}</dd>
          <dt>{t("lat_pivots")}</dt><dd>{pivotsEnf}</dd>
        </dl>
      </div>
    </div>
  );
}

function short(s: string): string {
  return s.length > NAME_MAX ? `${s.slice(0, NAME_MAX - 1)}…` : s;
}

/** The shortest paths into one asset, drawn in columns by hops from it: the asset on the right. */
function PathDiagram({ asset, name, cuts }: { asset: AssetExposure; name: (k: string) => string; cuts: Cut[] }) {
  const cutEdges = new Set(cuts.filter((c) => c.kind === "edge").map((c) => `${c.src}>${c.dst}`));
  const cutNodes = new Set(cuts.filter((c) => c.kind === "node").map((c) => c.src));
  const dist = new Map<string, number>();
  const edges = new Map<string, [string, string]>();
  for (const p of asset.paths) {
    p.forEach((k, i) => dist.set(k, Math.min(dist.get(k) ?? Infinity, p.length - 1 - i)));
    p.slice(1).forEach((b, i) => edges.set(`${p[i]}>${b}`, [p[i] ?? "", b]));
  }
  const maxD = Math.max(0, ...dist.values());
  const cols: string[][] = Array.from({ length: maxD + 1 }, () => []);
  for (const [k, d] of [...dist.entries()].sort((a, b) => name(a[0]).localeCompare(name(b[0])))) cols[d]?.push(k);
  const W = 190, H = 34, GAP = 70;
  const pos = new Map<string, { x: number; y: number }>();
  cols.forEach((col, d) => col.forEach((k, i) => pos.set(k, { x: (maxD - d) * (W + GAP), y: i * (H + 12) })));
  const width = (maxD + 1) * W + maxD * GAP;
  const height = Math.max(...cols.map((c) => c.length)) * (H + 12);
  return (
    <svg className="lat-paths" viewBox={`-2 -2 ${width + 4} ${height + 4}`} width={width + 4} height={height + 4}
      role="img" aria-label={t("lat_paths")} data-role="path-diagram">
      <defs>
        <marker id="lat-arrow" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="7" markerHeight="7" orient="auto">
          <path d="M0,0 L10,5 L0,10 z" className="lat-arrow" />
        </marker>
      </defs>
      {[...edges].map(([e, [a, b]]) => {
        const p = pos.get(a), q = pos.get(b);
        if (!p || !q) return null;
        return <line key={e} x1={p.x + W} y1={p.y + H / 2} x2={q.x} y2={q.y + H / 2} markerEnd="url(#lat-arrow)"
          className={cutEdges.has(e) ? "lat-edge lat-edge-cut" : "lat-edge"} />;
      })}
      {[...pos.entries()].map(([k, p]) => (
        <g key={k} transform={`translate(${p.x},${p.y})`}>
          <rect width={W} height={H} rx={6} className={k === asset.key ? "lat-node lat-node-asset"
            : cutNodes.has(k) ? "lat-node lat-node-cut" : "lat-node"} />
          <text x={10} y={H / 2 + 5} className="lat-node-text"><title>{name(k)}</title>{short(name(k))}</text>
        </g>
      ))}
    </svg>
  );
}

function Assets({ ex, critical, name, onCut }: {
  ex: ExposureResult; critical: boolean; name: (k: string) => string;
  onCut: (c: Cut, asset: string) => void;
}) {
  // the asset shown is the one the address names: a link to one no longer computed says so, never shows another
  const [params, setParams] = useSearchParamsHere();
  const asked = params.get("asset");
  const missing = asked !== null && !ex.assets.some((a) => a.key === asked);
  const key = missing ? null : asked ?? ex.assets[0]?.key ?? null;
  const asset = ex.assets.find((a) => a.key === key) ?? null;
  const choose = (k: string) => {
    const next = new URLSearchParams(params);
    next.set("asset", k);
    setParams(next, { replace: true });
  };
  return (
    <div className="card stack" id="lat-assets" data-section="assets">
      <h2>{t("lat_assets")}</h2>
      {!critical ? (
        <p className="notice" data-role="critical-not-set">{t("lat_critical_not_set")} <Link to="/system/lateral">{t("lat_open_settings")}</Link></p>
      ) : ex.assets.length === 0 ? <p className="muted">{t("lat_assets_none")}</p> : (
        <>
          {missing && <p className="notice" data-role="asset-missing">{t("lat_asset_missing", { asset: name(asked ?? "") })}</p>}
          <label>
            {t("lat_asset")}
            <select name="asset" value={key ?? ""} onChange={(e) => choose(e.target.value)}>
              {key === null && <option value="" disabled>{t("lat_asset_pick")}</option>}
              {ex.assets.map((a) => <option key={a.key} value={a.key}>{name(a.key)}（{a.sources_now}）</option>)}
            </select>
          </label>
          {asset && (
            <div className="stack" data-role="asset" data-asset={asset.key}>
              <p data-role="asset-sources">{t("lat_asset_sources", { asset: name(asset.key), now: String(asset.sources_now),
                enforced: String(asset.sources_enforced), hops: String(ex.hops) })}</p>
              {asset.sources_now === 0 ? <p className="muted">{t("lat_asset_unreachable")}</p>
                : asset.paths.length === 0 ? <p className="hint">{t("lat_asset_numbers_only")}</p> : (
                  <>
                    <h3>{t("lat_paths")}</h3>
                    <div className="lat-paths-wrap"><PathDiagram asset={asset} name={name} cuts={asset.cuts} /></div>
                    <ul className="plain-list" data-role="paths">
                      {asset.paths.map((p) => <li key={p.join(">")} className="lat-path">{p.map(name).join(" → ")}</li>)}
                    </ul>
                    <h3>{t("lat_cuts")}</h3>
                    {asset.cuts.length === 0 ? <p className="muted">{t("lat_cuts_none")}</p> : (
                      <ul className="plain-list" data-role="cuts">
                        {asset.cuts.map((c) => (
                          <li key={`${c.kind}|${c.src}|${c.dst ?? ""}`} className="lat-cut">
                            {c.kind === "edge" && c.dst
                              ? t("lat_cut_edge", { src: name(c.src), dst: name(c.dst), ports: (c.ports as Port[]).map(
                                ([p, pr]) => portWord(p, pr)).join("、"), asset: name(asset.key),
                              before: String(c.before), after: String(c.after) })
                              : t("lat_cut_node", { host: name(c.src), asset: name(asset.key), before: String(c.before),
                                after: String(c.after) })}
                            {" "}
                            <button type="button" className="btn-quiet" data-role="sim-cut" onClick={() => onCut(c, asset.key)}
                              aria-label={t("inv_named", { action: t("lat_simulate"), name: c.kind === "edge" && c.dst ? `${name(c.src)} → ${name(c.dst)}` : name(c.src) })}>
                              {t("lat_simulate")}
                            </button>
                          </li>
                        ))}
                      </ul>
                    )}
                  </>
                )}
            </div>
          )}
        </>
      )}
    </div>
  );
}

function Reach({ ex, name, focus }: { ex: ExposureResult; name: (k: string) => string; focus: string | null }) {
  const focusAt = focus ? ex.hosts.findIndex((h) => h.key === focus) : -1;
  const [all, setAll] = useState(focusAt >= HOSTS_SHOWN);
  useEffect(() => {
    if (focus) document.querySelector(`[data-host="${CSS.escape(focus)}"]`)?.scrollIntoView({ block: "center" });
  }, [focus]);
  const shown = all ? ex.hosts : ex.hosts.slice(0, HOSTS_SHOWN);
  const pivots = ex.hosts.filter((h) => h.pivot_now);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [isolating, setIsolating] = useState(false);
  // what can be picked is what is listed now: a host that is no pivot after computing again leaves the selection
  const pickable = useMemo(() => new Set(ex.hosts.filter((h) => h.pivot_now && WORKLOAD.test(h.key)).map((h) => h.key)), [ex.hosts]);
  const chosen = [...picked].filter((k) => pickable.has(k));
  useEffect(() => {
    setPicked((cur) => ([...cur].every((k) => pickable.has(k)) ? cur : new Set([...cur].filter((k) => pickable.has(k)))));
  }, [pickable]);
  const full = chosen.length >= QUARANTINE_MAX;
  const toggle = (k: string) => setPicked((cur) => {
    const next = new Set(cur);
    if (next.has(k)) next.delete(k);
    else if ([...next].filter((x) => pickable.has(x)).length < QUARANTINE_MAX) next.add(k);
    return next;
  });
  return (
    <>
      <FoldCard id="lat-reach" section="reach" title={t("lat_reach")} open={Boolean(focus)}>
        <p className="hint">{t("lat_reach_hint", { hops: String(ex.hops) })}</p>
        {focus && focusAt < 0 && <p className="hint">{t("lat_host_not_in_graph", { host: name(focus) })}</p>}
        <div className="table-wrap">
          <table className="table" data-role="reach" data-narrow="cards">
            <thead><tr><th>{t("lat_col_host")}</th><th>{t("lat_now")}</th><th>{t("lat_enforced")}</th><th>{t("lat_pivot")}</th></tr></thead>
            <tbody>
              {shown.map((h) => (
                <tr key={h.key} data-host={h.key} className={h.key === focus ? "lat-focus" : undefined}>
                  <td><HostLink hostKey={h.key} name={name(h.key)} section="connections" /></td>
                  <td className="wb-num" data-label={t("lat_now")}>{h.reach_now}</td><td className="wb-num" data-label={t("lat_enforced")}>{h.reach_enforced}</td>
                  <td data-label={t("lat_pivot")}>{h.pivot_now ? t("lat_pivot_yes") : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {!all && ex.hosts.length > HOSTS_SHOWN && (
          <button type="button" className="btn-quiet" data-role="lat-more" onClick={() => setAll(true)}>
            {t("lat_more", { n: String(ex.hosts.length - HOSTS_SHOWN) })}
          </button>
        )}
      </FoldCard>
      <div className="card stack" id="lat-pivots" data-section="pivots">
        <h2>{t("lat_pivots")}</h2>
        <p className="hint">{t("lat_pivots_hint")}</p>
        {pivots.length === 0 ? <p className="muted">{t("lat_pivots_none")}</p> : (
          <>
            <ul className="plain-list" data-role="pivots">
              {pivots.map((h) => (
                <li key={h.key}>
                  <label className="hit-target"><input type="checkbox" checked={picked.has(h.key)}
                    disabled={!WORKLOAD.test(h.key) || (full && !picked.has(h.key))}
                    onChange={() => toggle(h.key)} aria-label={name(h.key)} /></label>{" "}
                  <HostLink hostKey={h.key} name={name(h.key)} section="connections" />{" "}
                  <span className="hint">{h.pivot_enforced ? t("lat_pivot_still") : t("lat_pivot_gone")}</span>
                </li>
              ))}
            </ul>
            <p className="hint" data-role="pivots-max">{t(full ? "lat_quarantine_full" : "lat_quarantine_max", { max: String(QUARANTINE_MAX) })}</p>
            <button type="button" className="btn-quiet" data-role="pivots-quarantine" disabled={chosen.length === 0}
              onClick={() => setIsolating(true)}>{t("lat_quarantine_picked", { n: String(chosen.length) })}</button>
            {isolating && chosen.length > 0 && (
              <QuarantineDialog hosts={chosen.map((k) => ({ key: k, name: name(k) }))} onClose={() => setIsolating(false)} />
            )}
          </>
        )}
      </div>
    </>
  );
}

function Groups({ ex }: { ex: ExposureResult }) {
  const [by, setBy] = useState<(typeof GROUP_KEYS)[number]>("app");
  const groups = ex.groups ?? {};
  const keys = Object.keys(groups);
  const label = by === "app" ? "app" : keys.find((k) => k !== "app") ?? "env";
  const g = groups[label];
  const view = useMemo(() => {
    if (!g) return null;
    const edges = g.edges as GroupEdge[];
    const weight = new Map<string, number>();
    for (const [a, b, n] of edges) {
      weight.set(String(a), (weight.get(String(a)) ?? 0) + n);
      weight.set(String(b), (weight.get(String(b)) ?? 0) + n);
    }
    const ranked = g.groups.map(String).sort((a, b) => (weight.get(b) ?? 0) - (weight.get(a) ?? 0) || a.localeCompare(b));
    const shown = ranked.slice(0, GROUPS_SHOWN);
    const cell = new Map(edges.map(([a, b, n, st]) => [`${String(a)}>${String(b)}`, { n, st }]));
    return { shown, total: ranked.length, cell };
  }, [g]);
  const groupName = (s: string) => (s === "null" ? t("lat_group_none") : s);
  const fold = useFold("lat-groups");
  return (
    <div className="card stack" id="lat-groups" data-section="groups" data-folded={!fold.open || undefined}>
      <div className="row card-head">
        <h2>{t("lat_groups")}</h2>
        {fold.button}
        <select name="group-by" aria-label={t("lat_groups")} value={by} onChange={(e) => setBy(e.target.value as (typeof GROUP_KEYS)[number])}>
          <option value="app">{t("lat_group_app")}</option>
          <option value="env">{t("lat_group_env")}</option>
        </select>
      </div>
      {!view ? <p className="muted" data-role="groups-later">{t("lat_groups_later")}</p> : (
        <>
          <p className="hint">{t("lat_groups_hint")}</p>
          <div className="table-wrap">
            <table className="table lat-matrix" data-role="matrix">
              <thead><tr><th>{t("lat_groups_from_to")}</th>{view.shown.map((c) => <th key={c}>{groupName(c)}</th>)}</tr></thead>
              <tbody>
                {view.shown.map((r) => (
                  <tr key={r}>
                    <th>{groupName(r)}</th>
                    {view.shown.map((c) => {
                      const x = view.cell.get(`${r}>${c}`);
                      const said = cellState(x?.st);
                      return <td key={c} className="wb-num" data-state={x?.st} title={said || undefined}>
                        {x ? x.n : ""}{said && <span className="sr-only">（{said}）</span>}</td>;
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {view.total > view.shown.length && (
            <p className="hint">{t("lat_groups_more", { shown: String(view.shown.length), total: String(view.total) })}</p>
          )}
        </>
      )}
    </div>
  );
}

/** Who initiates management-port connections (spec §6.5.7): users, processes and system accounts by the number of
 * distinct destination hosts — the rankings the lateral posture report prints, from the same computation — with how
 * much of that traffic names a user or a process at all. */
function Initiators() {
  const [view, setView] = useState<LateralInitiators | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [tries, setTries] = useState(0);
  useEffect(() => {
    let live = true;
    setError(null);
    void call("lateral.initiators").then((env) => {
      if (!live) return;
      if (env.ok && env.data) setView(env.data);
      else setError(env.error);
    });
    return () => { live = false; };
  }, [tries]);
  const r = view?.result;
  const share = (n: number, d: number): string => (d ? `${(100 * n / d).toFixed(1)}%` : "0.0%");
  // A read that stopped at its limit: more rows exist, uncounted; for the system accounts the accounts past it were
  // not checked, so an empty table says "none among the first N", never "none".
  const table = (role: string, title: string, col: string, rows: Initiator[], none: string, more: number | undefined,
                 capped: number | undefined, cappedKey: string, noneCapped?: string) => (
    <div className="stack" data-role={role}>
      <h3>{title}</h3>
      {rows.length === 0 ? <p className="muted">{capped && noneCapped ? t(noneCapped, { n: String(capped) }) : none}</p> : (
        <table className="table">
          <thead><tr><th>{col}</th><th className="num">{t("lat_init_col_dst")}</th></tr></thead>
          <tbody>{rows.map((x) => <tr key={x.name}><td className="wrap-any">{x.name}</td><td className="num">{x.destinations.toLocaleString()}</td></tr>)}</tbody>
        </table>
      )}
      {more ? <p className="hint">{t("lat_init_more", { n: String(more) })}</p> : null}
      {capped && !(rows.length === 0 && noneCapped) ? <p className="hint" data-role="init-capped">{t(cappedKey, { n: String(capped) })}</p> : null}
    </div>
  );
  return (
    <FoldCard id="lat-initiators" section="initiators" title={t("lat_init_title")}>
      {error && <Unread error={error} onRetry={() => setTries((n) => n + 1)} />}
      {!view && !error && <p className="muted">{t("loading")}</p>}
      {view && view.state === "lightweight" && <div data-role="initiators-need-mode"><NeedsAdvanced what={t("lat_init_need_mode")} /></div>}
      {view && view.state === "collection_off" && <p className="notice" data-role="initiators-off">{t("lat_init_collection_off")}</p>}
      {r && (
        <>
          <p className="hint" data-role="initiators-coverage">{t("lat_init_coverage", { days: String(view.days),
            total: r.flows.toLocaleString(), user: r.with_user.toLocaleString(), user_pct: share(r.with_user, r.flows),
            process: r.with_process.toLocaleString(), process_pct: share(r.with_process, r.flows) })}</p>
          <div className="lat-initiators">
            {table("init-users", t("lat_init_users"), t("lat_init_col_user"), r.users, t("lat_init_none_users"), r.more.users, r.capped.users, "lat_init_capped")}
            {table("init-processes", t("lat_init_processes"), t("lat_init_col_process"), r.processes, t("lat_init_none_processes"), r.more.processes, r.capped.processes, "lat_init_capped")}
            {table("init-system", t("lat_init_system"), t("lat_init_col_user"), r.system_accounts, t("lat_init_none_system"), r.more.system_accounts, r.capped.system_accounts,
              "lat_init_capped_system", "lat_init_none_system_capped")}
          </div>
        </>
      )}
    </FoldCard>
  );
}

type Detection = LateralPage["detections"][number];

/** One detector's findings about one host are one entry: listed one by one, a host that opened nine connections on one
 * port filled a screen. The page's order stays (the first of a group places it). */
function grouped(all: Detection[]): Detection[][] {
  const groups = new Map<string, Detection[]>();
  for (const d of all) {
    const key = `${d.detector}|${d.subject}`;
    groups.set(key, [...(groups.get(key) ?? []), d]);
  }
  return [...groups.values()];
}

function detectionText(d: Detection): string {
  const p = Object.fromEntries(Object.entries(d.params).filter(([, v]) => v !== null && typeof v !== "object")
    .map(([k, v]) => [k, String(v).startsWith("ip:") ? String(v).slice(3) : String(v)]));
  return t(d.title_key, p);
}

function DetectionLine({ d }: { d: Detection }) {
  return <>{detectionText(d)}</>;
}

function DetectionGroup({ group }: { group: Detection[] }) {
  const lang = useLang();
  const first = group[0]!;
  const seen = (d: Detection) => t("lat_seen", { first: formatTime(d.first_seen, lang), last: formatTime(d.last_seen, lang) });
  const open = (d: Detection) => d.link_q && <Link to={`/investigate?${new URLSearchParams({ q: d.link_q }).toString()}`}
    aria-label={t("inv_named", { action: t("lat_open_workbench"), name: detectionText(d) })}>{t("lat_open_workbench")}</Link>;
  return (
    <li className="focus-item" data-count={group.length}>
      <div className="row">
        <span className="badge" data-tone={SEVERITY_TONES[first.severity]}>{word(SEVERITY_KEYS, first.severity)}</span>
        {first.critical_asset && <span className="badge">{t("lat_critical_badge")}</span>}
        <strong><DetectionLine d={first} /></strong>
      </div>
      <p className="hint">{seen(first)} {open(first)}</p>
      {group.length > 1 && (
        <Disclosure role="detection-more" summary={t("detect_group_more", { n: String(group.length - 1) })}>
          <ul className="plain-list">
            {group.slice(1).map((d) => (
              <li key={`${d.subject}|${d.first_seen}`}>
                <span className="badge" data-tone={SEVERITY_TONES[d.severity]}>{word(SEVERITY_KEYS, d.severity)}</span>{" "}
                {d.critical_asset && <><span className="badge">{t("lat_critical_badge")}</span>{" "}</>}<DetectionLine d={d} />
                <div className="hint">{seen(d)} {open(d)}</div>
              </li>
            ))}
          </ul>
        </Disclosure>
      )}
    </li>
  );
}

/** The detectors' states: the ones that do not run or say something about what they can see first; the rest are
 * working as they should, which one line says. */
function Detectors({ page }: { page: LateralPage }) {
  if (page.detectors.length === 0) return null;
  const quiet = (d: LateralPage["detectors"][number]) => d.state === "ok" && !d.reason_key && !page.unalerted.includes(d.detector);
  const running = page.detectors.filter((d) => d.state === "ok").length;
  const row = (d: LateralPage["detectors"][number]) => (
    <li key={d.detector} data-detector={d.detector} data-state={d.state}>
      <span className="status-name">{word(DETECTOR_KEYS, d.detector)}</span>
      <span className="badge" data-tone={STATE_TONES[d.state] ?? "neutral"}>{word(STATE_KEYS, d.state)}</span>
      {d.reason_key && <span className="hint">{t(d.reason_key, Object.fromEntries(Object.entries(d.params).map(([k, v]) => [k, String(v)])))}</span>}
      {page.unalerted.includes(d.detector) && <span className="hint" data-role="no-rule">{t("detect_no_rule")}</span>}
    </li>
  );
  const attention = page.detectors.filter((d) => !quiet(d));
  const fine = page.detectors.filter(quiet);
  return (
    <div className="stack" data-role="detector-states">
      <h3>{t("detect_detectors_title", { on: String(running), all: String(page.detectors.length) })} <Link to="/system/lateral" className="hint">{t("detect_tune")}</Link></h3>
      {attention.length > 0 && <ul className="status-list">{attention.map(row)}</ul>}
      {fine.length > 0 && <Disclosure role="detectors-fine" summary={t("detect_detectors_fine", { n: String(fine.length) })}>
        <ul className="status-list">{fine.map(row)}</ul></Disclosure>}
    </div>
  );
}

const GROUPS_FIRST = 10;  // as many as the list under it shows first, so that one is not pushed out of sight

function Happening({ page }: { page: LateralPage }) {
  const [all, setAll] = useState(false);
  const groups = grouped(page.detections);
  return (
    <div className="card stack" id="lat-detections" data-section="detections">
      <h2>{t("lat_happening")}</h2>
      {!page.detections_available ? (
        <div data-role="detections-need-mode"><NeedsAdvanced what={t("lat_detections_need_mode")} /></div>
      ) : (
        <>
          {page.detect_state === "failed" && <p className="notice" data-role="detect-failed">{t("lat_detect_failed")} <Link to="/system/jobs">{t("lat_open_jobs")}</Link></p>}
          {page.detect_state === "not_run" && page.detections.length === 0 ? <p className="notice" data-role="detect-not-run">{t("lat_detect_not_run")}</p>
            : page.detections.length === 0 ? <p className="muted">{t(page.detect_state === "failed" ? "lat_detections_none_before" : "lat_detections_none")}</p> : (
            <ul className="focus-list" data-role="detections">
              {(all ? groups : groups.slice(0, GROUPS_FIRST)).map((group) => <DetectionGroup key={`${group[0]!.detector}|${group[0]!.subject}`} group={group} />)}
            </ul>
          )}
          {!all && groups.length > GROUPS_FIRST && (
            <button type="button" className="btn-quiet" data-role="detections-more" onClick={() => setAll(true)}>
              {t("detect_groups_more", { shown: String(GROUPS_FIRST), total: String(groups.length) })}
            </button>
          )}
          {page.detections_total > page.detections.length && (
            <p className="hint">{t("lat_detections_more", { shown: String(page.detections.length), total: String(page.detections_total) })}</p>
          )}
          <Detectors page={page} />
        </>
      )}
    </div>
  );
}

function delta(now: number | null | undefined, before: number | null | undefined): string | undefined {
  if (now === null || now === undefined || before === null || before === undefined) return undefined;
  const d = now - before;
  return d === 0 ? t("detect_delta_same") : t("detect_delta", { d: d > 0 ? `+${d}` : String(d) });
}

/** The attack surface in numbers (spec §4.2): each with the previous stored day, or why it is not computed. */
function Surface({ page }: { page: LateralPage }) {
  const s = page.surface;
  const none = t(page.state === "lightweight" ? "detect_surface_pull_first" : "detect_surface_not_computed");
  const critical = s?.critical_reason ? t(s.critical_reason) : none;
  const tone = (n: number | null | undefined): Tone => (n ? "high" : "muted");
  return (
    <KpiStrip items={[
      { key: "reachable", label: t("detect_kpi_reachable"), value: s?.reachable_critical ?? null, reason: s ? critical : none,
        tone: tone(s?.reachable_critical), delta: delta(s?.reachable_critical, s?.reachable_critical_prev) },
      { key: "hubs", label: t("detect_kpi_hubs"), value: s ? s.hubs : null, reason: none,
        delta: delta(s?.hubs, s?.hubs_prev) },
      { key: "residual", label: t("detect_kpi_residual"), value: s?.residual_after_enforce ?? null, reason: s ? critical : none,
        delta: delta(s?.residual_after_enforce, s?.residual_after_enforce_prev) },
      { key: "cross_env", label: t("detect_kpi_cross_env"), value: s ? s.cross_env : null, reason: none,
        delta: delta(s?.cross_env, s?.cross_env_prev) },
      { key: "new_week", label: t("detect_kpi_new_week"), value: s?.new_this_week ?? null,
        reason: t("detect_kpi_new_week_needs_advanced") },
    ]} />
  );
}

/** Old bookmarks of the lateral page land on the detection page with their query (asset=, host=, section=). */
function LateralRedirect() {
  const { search } = useLocation();
  return <Navigate to={`/detect${search}`} replace />;
}

// ── the page's table of contents, and the sections that start folded (purpose-led UI spec §6.5) ──

const TOC: [string, string][] = [
  ["lat-detections", "lat_happening"], ["attention", "detect_attention_title"], ["lat-assets", "lat_assets"], ["lat-pivots", "lat_pivots"], ["lat-cross_env", "lat_cross_env"],
  ["lat-reach", "lat_reach"], ["lat-groups", "lat_groups"],
  ["lat-footholds", "lat_footholds"], ["lat-initiators", "lat_init_title"],
];

/** The sections this page has now (some depend on the mode and on what was computed), each a link that brings its
 * section into view — and opens it when it starts folded. */
function Toc({ stamp }: { stamp: string }) {
  const { hash } = useLocation();
  const [have, setHave] = useState<string[]>([]);
  useEffect(() => { setHave(TOC.map(([id]) => id).filter((id) => document.getElementById(id))); }, [stamp]);
  useEffect(() => {
    if (!hash) return;
    const el = document.getElementById(hash.slice(1));
    if (el) window.requestAnimationFrame(() => el.scrollIntoView({ block: "start" }));
  }, [hash, have]);
  if (have.length === 0) return null;
  return (
    <nav className="page-toc" data-role="page-toc" aria-label={t("page_toc")}>
      {TOC.filter(([id]) => have.includes(id)).map(([id, key]) => <Link key={id} to={{ hash: `#${id}` }}>{t(key)}</Link>)}
    </nav>
  );
}

/** A section of detail that starts folded: its heading stays, with a button that opens it. Arriving at its anchor
 * opens it. */
function useFold(id: string, asked = false) {
  const { hash } = useLocation();
  const [open, setOpen] = useState(asked);
  useEffect(() => { if (asked || hash === `#${id}`) setOpen(true); }, [asked, hash, id]);
  const button = (
    <button type="button" className="btn-text" data-role="fold-toggle" aria-expanded={open} aria-controls={id}
            onClick={() => setOpen((o) => !o)}>
      {t(open ? "fold_close" : "fold_open")}
    </button>
  );
  return { open, button };
}

function FoldCard({ id, section, title, children, open }: {
  id: string; section: string; title: string; children: ReactNode; /** something in it was asked for: starts open */ open?: boolean;
}) {
  const fold = useFold(id, open);
  return (
    <div className="card stack" id={id} data-section={section} data-folded={!fold.open || undefined}>
      <div className="row card-head"><h2>{title}</h2>{fold.button}</div>
      {children}
    </div>
  );
}

registerNav({ section: "analyse", path: "/detect", labelKey: "nav_detect", order: 10, component: LateralMovement, needs: "advanced" });
registerNav({ section: "analyse", path: "/lateral", labelKey: "nav_detect", order: 10, component: LateralRedirect, hidden: true });
