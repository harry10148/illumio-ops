// VEN fleet overview, filters, traffic reporting rate and action history.
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { type ApiError, call } from "../../api/client";
import type { FleetAction, FleetHost, FleetHostList, FleetOutcome, FleetOverview, FleetTarget, HostHit, RateCheck, Tally } from "../../api/generated";
import { formatTime } from "../../components/ProbeResults";
import { HostLink } from "../../components/HostLink";
import { DataTable, Disclosure, InlineDialog, KpiStrip, PageHead, Panel, Segmented, Tag } from "../../components/ui";
import { t, useLang } from "../../i18n";
import { syncWord, modeWord as plainMode } from "../../terms";
import { registerNav } from "../../shell/nav";
import { word } from "../alerts/common";

const MAX = 50;
const MODES = ["idle", "visibility_only", "selective", "full"] as const;
const ONLINE = ["online", "lost_24h", "lost_48h", "long_offline", "unknown"] as const;
// Literal maps: i18n keys are never built from data.
const MODE_KEYS: Record<string, string> = {
  full: "term_mode_full", selective: "term_mode_selective", visibility_only: "term_mode_visibility_only",
  idle: "term_mode_idle",
};
const ONLINE_KEYS: Record<string, string> = {
  online: "fleet_online_online", lost_24h: "fleet_online_lost_24h", lost_48h: "fleet_online_lost_48h",
  long_offline: "fleet_online_long_offline", unknown: "fleet_online_unknown",
};
const PROBLEM_KEYS: Record<string, string> = {
  sync_state: "rpt_ven_problem_sync_state", fw_stale: "rpt_ven_problem_fw_stale", behind: "rpt_ven_problem_behind",
  never_applied: "rpt_ven_problem_never_applied", health: "rpt_ven_problem_health",
};
const REASON_KEYS: Record<string, string> = {
  unmanaged: "fleet_reason_unmanaged", not_in_inventory: "fleet_reason_not_in_inventory",
};
const STATUS_KEYS: Record<string, string> = {
  ok: "fleet_status_ok", failed: "fleet_status_failed", skipped: "fleet_status_skipped",
  unknown: "fleet_status_unknown", refused: "fleet_status_refused", pending: "fleet_status_pending",
};
const DETAIL_KEYS: Record<string, string> = {
  ...REASON_KEYS, same_mode: "fleet_reason_same_mode", not_forward: "fleet_reason_not_forward",
  mode_changed: "fleet_reason_mode_changed", pce_changed: "fleet_detail_pce_changed", no_write_key: "fleet_detail_no_write_key",
};
const ACTION_KEYS: Record<string, string> = {
  enforcement: "fleet_action_enforcement", traffic_rate: "fleet_action_traffic_rate",
};

function modeWord(mode: string | null | undefined): string {
  return mode ? word(MODE_KEYS, mode) : t("fleet_not_reported");
}

function hostName(name: string | null, key: string): string {
  return name ?? t("fleet_unnamed", { id: key.split("/").pop()?.slice(-6) ?? key });
}

function nonEmpty<T>(xs: T[]): [T, ...T[]] {
  return xs as [T, ...T[]];
}

function TallyTable({ title, rows, wordOf, role }: {
  title: string; rows: Tally[]; wordOf: (v: string | null) => string; role: string;
}) {
  return (
    <Panel title={title} role={role}>
      <DataTable<Tally>
        rows={rows} rowKey={(r) => r.value ?? "\u0000"} empty={t("fleet_none_hosts")}
        columns={[
          { key: "v", label: "", render: (r) => wordOf(r.value) },
          { key: "n", label: t("fleet_col_hosts"), kind: "num", render: (r) => r.hosts.toLocaleString() },
        ]}
      />
    </Panel>
  );
}

function Outcome({ outcome, lang }: { outcome: FleetOutcome; lang: string }) {
  return (
    <div className="stack" data-role="fleet-outcome">
      {outcome.until && <p className="hint" data-role="fleet-rate-until">{t("fleet_rate_until", { at: formatTime(outcome.until, lang) })}</p>}
      <div className="table-wrap">
        <table className="table">
          <thead><tr><th>{t("fleet_col_host")}</th><th>{t("fleet_col_result")}</th><th>{t("fleet_col_before")}</th><th>{t("fleet_col_note")}</th></tr></thead>
          <tbody>
            {outcome.results.map((r) => (
              <tr key={r.key} data-status={r.status}>
                <td>{hostName(r.name, r.key)}</td><td>{word(STATUS_KEYS, r.status)}</td>
                <td>{r.previous ? modeWord(r.previous) : "—"}</td>
                <td className="q-detail">{r.detail ? word(DETAIL_KEYS, r.detail) : ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function TargetsTable({ targets }: { targets: FleetTarget[] }) {
  return (
    <div className="table-wrap">
      <table className="table" data-role="fleet-targets">
        <thead><tr><th>{t("fleet_col_host")}</th><th>{t("fleet_col_now")}</th><th>{t("fleet_col_online")}</th><th>{t("fleet_col_note")}</th></tr></thead>
        <tbody>
          {targets.map((x) => (
            <tr key={x.key} data-ok={x.ok}>
              <td>{hostName(x.name, x.key)}</td>
              <td>{x.current ? modeWord(x.current) : "—"}</td>
              <td>{x.online ? word(ONLINE_KEYS, x.online) : "—"}</td>
              <td>{x.reason ? word(REASON_KEYS, x.reason) : ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function RateDialog({ chosen, onClose, onDone }: { chosen: FleetHost[]; onClose: () => void; onDone: () => void }) {
  const lang = useLang();
  const [check, setCheck] = useState<RateCheck | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState<FleetOutcome | null>(null);
  const keys = JSON.stringify(chosen.map((h) => h.key));

  useEffect(() => {
    let live = true;
    void call("fleet.rate_check", { keys: nonEmpty(JSON.parse(keys) as string[]) }).then((env) => {
      if (!live) return;
      if (env.ok && env.data) setCheck(env.data);
      else setError(env.error);
    });
    return () => { live = false; };
  }, [keys]);

  async function apply() {
    if (!check) return;
    setBusy(true);
    setError(null);
    const env = await call("fleet.rate_apply", { keys: nonEmpty(check.targets.filter((x) => x.ok).map((x) => x.key)) });
    setBusy(false);
    if (env.ok && env.data) {
      setOutcome(env.data);
      onDone();
    } else {
      setError(env.error);
    }
  }

  const usable = check?.targets.filter((x) => x.ok) ?? [];
  return (
    <InlineDialog role="fleet-rate" headingId="fleet-rate-heading" title={t("fleet_rate_title")} onClose={onClose}>
      {check && <p className="hint">{t("fleet_rate_intro", { minutes: String(check.minutes) })}</p>}
      {check && !check.write_key && <p className="notice" data-role="fleet-no-write-key">{t("fleet_no_write_key")}</p>}
      {error && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
      {!check && !error && <p className="muted">{t("loading")}</p>}
      {check && <TargetsTable targets={check.targets} />}
      {check && usable.some((x) => x.online !== "online") && <p className="hint">{t("fleet_rate_offline")}</p>}
      {check && !outcome && (
        <button type="button" className="btn-primary" data-role="fleet-rate-apply"
                disabled={!check.write_key || usable.length === 0 || busy} onClick={() => void apply()}>
          {busy ? t("fleet_applying") : t("fleet_rate_apply", { n: String(usable.length) })}
        </button>
      )}
      {outcome && <Outcome outcome={outcome} lang={lang} />}
      {outcome?.until && <p className="hint">{t("fleet_rate_again")}</p>}
    </InlineDialog>
  );
}

function History({ actions, lang }: { actions: FleetAction[]; lang: string }) {
  return (
    <DataTable<FleetAction>
      rows={actions} rowKey={(a) => String(a.id)} empty={t("fleet_history_none")}
      columns={[
        { key: "at", label: t("fleet_col_at"), kind: "time", render: (a) => formatTime(a.at, lang) },
        { key: "by", label: t("fleet_col_by"), render: (a) => a.by },
        { key: "host", label: t("fleet_col_host"), render: (a) => <HostLink hostKey={a.workload_href} name={hostName(a.hostname, a.workload_href)} section="status" /> },
        { key: "action", label: t("fleet_col_action"), render: (a) => (
          <span>{word(ACTION_KEYS, a.action)}{a.action === "enforcement" ? `：${a.previous_mode ? modeWord(a.previous_mode) : "—"} → ${modeWord(a.target_mode)}` : ""}</span>) },
        { key: "result", label: t("fleet_col_result"), render: (a) => (
          <span data-result={a.result}>{word(STATUS_KEYS, a.result)}{a.detail ? ` · ${word(DETAIL_KEYS, a.detail)}` : ""}</span>) },
      ]}
    />
  );
}

type Group = "" | "alerted" | "lost" | "quarantined";
interface Filter { mode: string; env: string; online: string; q: string; group: Group }
const GROUP_KEYS: Record<Exclude<Group, "">, string> = {
  alerted: "fleet_group_alerted", lost: "fleet_group_lost", quarantined: "fleet_group_quarantined",
};

const ADDRESSES_SHOWN = 2;

const BRIDGE = /^172\.(1[6-9]|2\d|3[01])\.0\.1$/;  // what docker gives the host's end of its own networks

/** What a person would look a host up by comes first: IPv4, then container bridges and other addresses, then the
 * link-local ones every interface has (a container host listed twenty). The rest are one click away. */
function Addresses({ all }: { all: string[] }) {
  const rank = (a: string) => (a.toLowerCase().startsWith("fe80:") || a.startsWith("169.254.") ? 2 : a.includes(":") || BRIDGE.test(a) ? 1 : 0);
  const sorted = [...all].sort((a, b) => rank(a) - rank(b));
  const rest = sorted.slice(ADDRESSES_SHOWN);
  return (
    <div className="hint" data-role="host-addresses">
      <span className="mono">{sorted.slice(0, ADDRESSES_SHOWN).join("  ")}</span>
      {rest.length > 0 && <Disclosure summary={t("fleet_more_addresses", { n: String(rest.length) })}><span className="mono wrap-any">{rest.join("  ")}</span></Disclosure>}
    </div>
  );
}

function Fleet() {
  const lang = useLang();
  const [overview, setOverview] = useState<FleetOverview | null>(null);
  const [list, setList] = useState<FleetHostList | null>(null);
  const [actions, setActions] = useState<FleetAction[]>([]);
  const [error, setError] = useState<ApiError | null>(null);
  // ?q= and ?group=: what another page asked to be found here (the old host search led to /hosts?…)
  const [params] = useSearchParams();
  const asked = params.get("group");
  const [filter, setFilter] = useState<Filter>({
    mode: "", env: "", online: "", q: params.get("q") ?? "",
    group: asked === "alerted" || asked === "lost" || asked === "quarantined" ? asked : "" });
  // a searched address the inventory does not hold: offered as the unmanaged address it then is
  const [loose, setLoose] = useState<HostHit[]>([]);
  const [chosen, setChosen] = useState<Map<string, FleetHost>>(new Map());
  const [open, setOpen] = useState<"rate" | null>(null);

  const load = useCallback(async () => {
    const [o, h] = await Promise.all([call("fleet.overview"), call("fleet.history")]);
    if (o.ok && o.data) setOverview(o.data);
    else setError(o.error);
    if (h.ok && h.data) setActions(h.data.actions);
    else setError(h.error);
  }, []);

  // Only the newest filter's answer is shown (review 2026-11-06): a slower answer to an earlier filter arriving
  // last showed and chose another filter's hosts.
  const latest = useRef(0);
  const loadList = useCallback(async (f: Filter) => {
    const seq = ++latest.current;
    const query: Record<string, string> = { mode: f.mode, online: f.online, q: f.q.trim() };
    if (f.group) query.group = f.group;
    if (f.env === "\u0000") query.no_env = "true";
    else query.env = f.env;
    const env = await call("fleet.hosts", undefined, undefined, query);
    if (seq !== latest.current) return;
    if (env.ok && env.data) setList(env.data);
    else setError(env.error);
    let found: HostHit[] = [];
    if (env.ok && env.data && env.data.total === 0 && env.data.unmanaged.length === 0 && f.q.trim() && !f.group) {
      const hits = await call("hosts.search", undefined, undefined, { q: f.q.trim() });
      if (seq !== latest.current) return;
      found = hits.ok && hits.data ? hits.data.items.filter((h) => !h.managed) : [];
    }
    setLoose(found);
  }, []);

  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    const timer = window.setTimeout(() => void loadList(filter), 300);
    return () => window.clearTimeout(timer);
  }, [filter, loadList]);

  function toggle(h: FleetHost) {
    const next = new Map(chosen);
    if (next.has(h.key)) next.delete(h.key);
    else if (next.size < MAX) next.set(h.key, h);
    setChosen(next);
  }

  function chooseShown() {
    const next = new Map(chosen);
    for (const h of list?.hosts ?? []) if (next.size < MAX) next.set(h.key, h);
    setChosen(next);
  }

  function refresh() {
    void load();
    void loadList(filter);
  }

  const o = overview;
  const lost = o ? (o.online.lost_24h ?? 0) + (o.online.lost_48h ?? 0) + (o.online.long_offline ?? 0) : null;
  const picked = [...chosen.values()];
  const set = (k: keyof Filter) => (v: string) => setFilter({ ...filter, [k]: v });
  return (
    <section className="page" data-role="fleet">
      <PageHead title={t("nav_fleet")} purpose={t("purpose_fleet")} />
      {error && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
      <div className="fleet-find" data-role="fleet-find">
        <label>{t("fleet_search_label")}
          <input name="q" type="search" value={filter.q} placeholder={t("fleet_search_placeholder")} maxLength={200}
                 onChange={(e) => set("q")(e.target.value)} autoFocus />
        </label>
        <Segmented<Group> label={t("fleet_group_label")} role="fleet-groups" value={filter.group}
                          onChange={(g) => setFilter({ ...filter, group: g })}
                          options={[{ value: "", label: t("fleet_any"), count: list?.groups.all },
                                    ...(["alerted", "lost", "quarantined"] as const).map((g) => (
                                      { value: g as Group, label: t(GROUP_KEYS[g]), count: list?.groups[g] }))]} />
      </div>
      {o && <p className="hint" data-role="fleet-fetched">{o.fetched_at ? t("fleet_inventory_at", { at: formatTime(o.fetched_at, lang) }) : t("fleet_inventory_never")}</p>}
      <KpiStrip items={[
        { key: "total", label: t("fleet_kpi_total"), value: o ? o.total : null },
        { key: "online", label: t("fleet_online_online"), value: o ? o.online.online ?? 0 : null, tone: "ok" },
        { key: "lost", label: t("fleet_kpi_lost"), value: lost, tone: lost ? "high" : "muted" },
        { key: "unknown", label: t("fleet_online_unknown"), value: o ? o.online.unknown ?? 0 : null },
        { key: "sync", label: t("fleet_kpi_sync"), value: o ? o.sync_problems : null, tone: o?.sync_problems ? "high" : "muted" },
      ]} />
      <Disclosure summary={t("fleet_online_title")}><p className="hint">{t("fleet_online_rule")}</p></Disclosure>
      <Panel title={t("fleet_list_title")} role="fleet-list"
             meta={list ? t("fleet_list_count", { n: list.total.toLocaleString() }) : undefined}>
        <div className="row" data-role="fleet-filter">
          <label>{t("hosts_mode")}
            <select name="mode" value={filter.mode} onChange={(e) => set("mode")(e.target.value)}>
              <option value="">{t("fleet_any")}</option>
              {MODES.map((m) => <option key={m} value={m}>{modeWord(m)}</option>)}
              <option value="unknown">{t("fleet_not_reported")}</option>
            </select>
          </label>
          <label>{t("fleet_filter_env", { key: o?.env_key ?? "env" })}
            <select name="env" value={filter.env} onChange={(e) => set("env")(e.target.value)}>
              <option value="">{t("fleet_any")}</option>
              {(o?.environments ?? []).map((v) => <option key={v} value={v}>{v}</option>)}
              <option value={"\u0000"}>{t("fleet_no_env")}</option>
            </select>
          </label>
          <label>{t("fleet_tally_online")}
            <select name="online" value={filter.online} onChange={(e) => set("online")(e.target.value)}>
              <option value="">{t("fleet_any")}</option>
              {ONLINE.map((s) => <option key={s} value={s}>{word(ONLINE_KEYS, s)}</option>)}
            </select>
          </label>
        </div>
        {list?.limit_hit && <p className="notice">{t("fleet_list_limit", { shown: String(list.hosts.length), n: list.total.toLocaleString() })}</p>}
        <div className="row" data-role="fleet-actions">
          <span data-role="fleet-chosen">{t("fleet_chosen", { n: String(chosen.size), max: String(MAX) })}</span>
          <button type="button" className="btn-quiet" onClick={chooseShown}>{t("fleet_choose_shown")}</button>
          <button type="button" className="btn-quiet" disabled={!chosen.size} onClick={() => setChosen(new Map())}>{t("fleet_clear")}</button>
          <button type="button" className="btn-quiet" data-role="fleet-open-rate" disabled={!chosen.size} onClick={() => setOpen("rate")}>{t("fleet_btn_rate")}</button>
        </div>
        {open === "rate" && picked.length > 0 && (
          <RateDialog key={JSON.stringify([...chosen.keys()])} chosen={picked} onClose={() => setOpen(null)} onDone={refresh} />
        )}
        <DataTable<FleetHost>
          rows={list?.hosts ?? []} rowKey={(h) => h.key} empty={list ? t("fleet_none") : t("loading")}
          columns={[
            { key: "pick", label: t("fleet_col_pick"), render: (h) => (
              <label className="hit-target">
                <input type="checkbox" aria-label={hostName(h.name, h.key)} checked={chosen.has(h.key)}
                       disabled={!chosen.has(h.key) && chosen.size >= MAX} onChange={() => toggle(h)} />
              </label>) },
            { key: "host", label: t("fleet_col_host"), render: (h) => (
              <div data-host={h.key}>
                <HostLink hostKey={h.key} name={hostName(h.name, h.key)} section="status" />
                {h.quarantine && <> <Tag tone="high">{t("fleet_host_quarantined", { level: h.quarantine })}</Tag></>}
                {h.addresses.length > 0 && <Addresses all={h.addresses} />}
                {h.alerts > 0 && (
                  <div className="hint"><Link to={`/?${new URLSearchParams({ device: h.key }).toString()}`}>
                    {t("fleet_host_alerts", { n: String(h.alerts) })}
                  </Link></div>
                )}
              </div>) },
            { key: "mode", label: t("hosts_mode"), nowrap: true, render: (h) => (h.mode ? plainMode(h.mode) : t("fleet_not_reported")) },
            { key: "online", label: t("fleet_tally_online"), nowrap: true, render: (h) => word(ONLINE_KEYS, h.online) },
            { key: "beat", label: t("fleet_col_heartbeat"), kind: "time", render: (h) => (h.last_heartbeat_at ? formatTime(h.last_heartbeat_at, lang) : "—") },
            { key: "sync", label: t("hosts_policy_sync"), render: (h) => (
              <span>{h.policy_sync_state ? syncWord(h.policy_sync_state) : "—"}{h.problems.length ? ` · ${h.problems.map((p) => word(PROBLEM_KEYS, p)).join("、")}` : ""}</span>) },
            { key: "version", label: t("fleet_tally_versions"), nowrap: true, render: (h) => h.ven_version ?? "—" },
            { key: "os", label: t("fleet_tally_os"), render: (h) => h.os_id ?? "—" },
            { key: "env", label: t("fleet_col_env"), render: (h) => h.env ?? "—" },
            { key: "app", label: t("fleet_col_app"), render: (h) => h.app ?? "—" },
          ]}
        />
        {(list?.unmanaged.length ?? 0) > 0 && (
          <div className="stack" data-role="fleet-unmanaged">
            <h3 className="side-h">{t("fleet_unmanaged_title")}</h3>
            <ul className="plain-list">
              {list?.unmanaged.map((u) => (
                <li key={u.key}>
                  <HostLink hostKey={u.key} name={u.name} section="alerts" />{" "}
                  <span className="hint">{t("fleet_host_alerts", { n: String(u.alerts) })}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
        {loose.length > 0 && (
          <p data-role="fleet-open-unmanaged">
            {t("fleet_open_unmanaged")}{" "}
            {loose.map((h) => <HostLink key={h.key} hostKey={h.key} name={h.name} />)}
          </p>
        )}
      </Panel>
      {/* the list a search narrows sits right under the search; how the fleet divides comes after it */}
      {o && (
        <div className="host-grid" data-role="fleet-tallies">
          <TallyTable title={t("fleet_tally_modes")} role="fleet-modes" rows={o.modes} wordOf={modeWord} />
          <TallyTable title={t("fleet_tally_versions")} role="fleet-versions" rows={o.versions} wordOf={(v) => v ?? t("fleet_not_reported")} />
          <TallyTable title={t("fleet_tally_os")} role="fleet-os" rows={o.systems} wordOf={(v) => v ?? t("fleet_not_reported")} />
          <TallyTable title={t("fleet_tally_online")} role="fleet-online"
                      rows={ONLINE.map((s) => ({ value: s, hosts: o.online[s] ?? 0 }))} wordOf={(v) => word(ONLINE_KEYS, v ?? "")} />
          <TallyTable title={t("fleet_tally_sync")} role="fleet-sync" rows={o.sync_states}
                      wordOf={(v) => (v ? syncWord(v) : t("fleet_not_reported"))} />
        </div>
      )}
      <Panel title={t("fleet_history_title")} role="fleet-history"><History actions={actions} lang={lang} /></Panel>
    </section>
  );
}

registerNav({ section: "devices", path: "/fleet", labelKey: "nav_fleet", order: 20, component: Fleet });
