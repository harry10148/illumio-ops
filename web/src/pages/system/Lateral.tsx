import { type FormEvent, Fragment, useState } from "react";
import { Link } from "react-router-dom";

import { call } from "../../api/client";
import type { AdminPortView, DetectorStatusView, LabelChoice, LabelSelector, LateralSettings, LateralView, PortClass, PortEntry } from "../../api/generated";
import { NumberInput } from "../../components/NumberInput";
import { formatTime } from "../../components/ProbeResults";
import type { Tone } from "../../components/ui";
import { Disclosure, Purpose } from "../../components/ui";
import { t, useLang } from "../../i18n";
import { announce } from "../../shell/announce";
import { focusSoon } from "../../shell/focus";
import { registerNav } from "../../shell/nav";
import { ConflictNote, useSavedForm } from "../../shell/savedForm";
import { parseNumber, splitLines, splitList } from "../../typed";
import { afterSave } from "./afterSave";
import { portWord } from "../../terms";
import { DETECTOR_KEYS } from "../alerts/common";
import { KnownMarks } from "./KnownMarks";

// The allowed-traffic anomaly detectors (spec §6.5.8), listed apart from the lateral-movement ones.
const ANOMALY_DETECTORS = new Set(["peer_deviation", "volume_surge", "account_new_source", "suspicious_tool", "new_process",
                                   "auth_to_non_dc", "new_dc_client", "directory_surge", "direction_reversal",
                                   "new_pair_port", "quiet_host_wakes", "data_staging", "off_hours"]);
const CLASS_KEYS: Record<string, string> = {
  remote: "port_class_remote", directory: "port_class_directory", database: "port_class_database",
};
export const STATE_KEYS: Record<string, string> = {
  ok: "detector_state_ok",
  disabled: "detector_state_disabled",
  accumulating: "detector_state_accumulating",
  no_data: "detector_state_no_data",
  collection_off: "detector_state_collection_off",
  incomplete: "detector_state_incomplete",
};
export const STATE_TONES: Record<string, Tone> = { ok: "ok", incomplete: "warn", no_data: "warn", accumulating: "info" };
const SOURCE_KEYS: Record<string, string> = { builtin: "port_source_builtin", pce: "port_source_pce", added: "port_source_added" };
const SETTING_KEYS: Record<string, string> = { critical_assets: "lateral_critical_title", admin_groups: "lateral_admin_title" };
// Detector thresholds and graph settings by what they tune, shown as text while edited.
const NUMBER_GROUPS: { id: string; titleKey: string; numbers: { key: string; labelKey: string }[] }[] = [
  { id: "exposure", titleKey: "lateral_group_exposure", numbers: [
    { key: "graph_hops", labelKey: "lateral_graph_hops" },
    { key: "observation_days", labelKey: "lateral_observation_days" },
  ] },
  { id: "fanout", titleKey: "lateral_group_fanout", numbers: [
    { key: "fanout_targets", labelKey: "det_fanout_targets" },
    { key: "fanout_window_minutes", labelKey: "det_fanout_window" },
    { key: "account_fanout_targets", labelKey: "det_account_targets" },
    { key: "account_fanout_window_minutes", labelKey: "det_account_window" },
    { key: "account_history_days", labelKey: "det_account_history" },
  ] },
  { id: "blocked", titleKey: "lateral_group_blocked", numbers: [
    { key: "chain_window_minutes", labelKey: "det_chain_window" },
    { key: "blocked_targets", labelKey: "det_blocked_targets" },
    { key: "blocked_window_minutes", labelKey: "det_blocked_window" },
    { key: "blocked_surge_factor", labelKey: "det_blocked_factor" },
    { key: "precursor_hours", labelKey: "det_precursor_hours" },
  ] },
  { id: "volume", titleKey: "lateral_group_volume", numbers: [
    { key: "volume_surge_factor", labelKey: "det_volume_factor" },
    { key: "volume_min_connections", labelKey: "det_volume_min_connections" },
    { key: "volume_min_mb", labelKey: "det_volume_min_mb" },
    { key: "staging_min_sources", labelKey: "det_staging_min_sources" },
    { key: "staging_min_mb", labelKey: "det_staging_min_mb" },
  ] },
  { id: "directory", titleKey: "lateral_group_directory", numbers: [
    { key: "directory_min_connections", labelKey: "det_directory_min_connections" },
    { key: "directory_min_sources", labelKey: "det_directory_min_sources" },
    { key: "directory_followup_minutes", labelKey: "det_directory_followup" },
  ] },
  { id: "habit", titleKey: "lateral_group_habit", numbers: [
    { key: "peer_min_group", labelKey: "det_peer_min_group" },
    { key: "process_history_days", labelKey: "det_process_history" },
    { key: "quiet_days", labelKey: "det_quiet_days" },
    { key: "quiet_min_connections", labelKey: "det_quiet_min_connections" },
    { key: "off_hours_min_connections", labelKey: "det_off_hours_min_connections" },
    { key: "off_hours_min_days", labelKey: "det_off_hours_min_days" },
  ] },
];
const NUMBERS = NUMBER_GROUPS.flatMap((g) => g.numbers);
const GRAPH_FIELDS = new Set(["graph_hops", "observation_days"]);

function label(keys: Record<string, string>, value: string): string {
  const key = keys[value];
  return key ? t(key) : value;
}

function portText(p: PortEntry): string {
  return portWord(p.port, p.proto);
}

function samePort(a: PortEntry, b: PortEntry): boolean {
  return a.port === b.port && a.proto === b.proto;
}

function asText(params: Record<string, unknown>): Record<string, string> {
  return Object.fromEntries(Object.entries(params).map(([k, v]) => [k, String(v)]));
}

function toNumbers(s: LateralSettings): Record<string, number | null> {
  const d = s.detectors as unknown as Record<string, number>;
  return Object.fromEntries(NUMBERS.map(({ key }) => [key, (GRAPH_FIELDS.has(key) ? (s as unknown as Record<string, number>)[key] : d[key]) ?? null]));
}
const FRACTIONS = new Set(["blocked_surge_factor", "volume_surge_factor"]);  // settings/schema.py DetectorSettings: floats

/** The page's copy: the settings, each number as typed under its own key (none while a box is empty; one threshold
 * changed elsewhere is no conflict with another changed here), the lists as typed. */
type NumKey = `num_${string}`;
type Form = LateralSettings & { [k: NumKey]: number | null } & { lists: Record<string, string>; processes: Record<string, string> };
const nk = (key: string): NumKey => `num_${key}`;
const numbersOf = (f: Form): Record<string, number | null> => Object.fromEntries(NUMBERS.map(({ key }) => [key, f[nk(key)] ?? null]));

function toForm(v: LateralView): Form {
  const s = v.settings;
  return {
    ...s,
    ...Object.fromEntries(Object.entries(toNumbers(s)).map(([k, n]) => [nk(k), n])),
    processes: Object.fromEntries(s.expected_initiators.map((e) => [portText(e), e.processes.join(", ")])),
    lists: { peer_group_keys: listText(s.peer_group_keys), directory_server_ips: listText(s.directory_server_ips),
             suspicious_tools: listText(s.suspicious_tools) },
  };
}

/** The settings to send: a box left empty goes as no number, which the server refuses at that field. */
function fromForm(f: Form): LateralSettings {
  const { lists, processes, ...rest } = f;
  const s = Object.fromEntries(Object.entries(rest).filter(([k]) => !k.startsWith("num_"))) as unknown as LateralSettings;
  const n = (k: string) => f[nk(k)] ?? NaN;
  const detectors = { ...s.detectors } as unknown as Record<string, number | boolean>;
  for (const { key } of NUMBERS) if (!GRAPH_FIELDS.has(key)) detectors[key] = n(key);
  return {
    ...s,
    graph_hops: n("graph_hops"),
    observation_days: n("observation_days"),
    detectors: detectors as unknown as LateralSettings["detectors"],
    peer_group_keys: splitList(lists.peer_group_keys ?? "") as LateralSettings["peer_group_keys"],
    directory_server_ips: splitList(lists.directory_server_ips ?? ""),
    suspicious_tools: splitLines(lists.suspicious_tools ?? ""),  // a program's name may hold spaces
    expected_initiators: s.expected_initiators.map((e) => ({
      ...e, processes: splitLines(processes[portText(e)] ?? "") as [string, ...string[]],
    })),
  };
}

function detectorLine(d: DetectorStatusView): string {
  return d.reason_key ? t(d.reason_key, asText(d.params)) : "";
}

function listText(items: readonly string[]): string {
  return items.join(", ");
}

/** `said`: the page already says why no detector runs (no traffic kept), so a row shows only its state, not that
 *  sentence once per detector (6.20.8: 21 times on a lightweight install). */
function DetectorList({ items, titleKey, said }: { items: DetectorStatusView[]; titleKey: string; said: boolean }) {
  if (items.length === 0) return null;
  const row = (d: DetectorStatusView) => (
    <li key={d.detector} data-detector={d.detector}>
      <span className="status-name">{label(DETECTOR_KEYS, d.detector)}</span>
      <span className="badge" data-tone={STATE_TONES[d.state] ?? "neutral"}>{label(STATE_KEYS, d.state)}</span>
      {d.reason_key && !(said && d.state === "collection_off") && <span className="hint">{detectorLine(d)}</span>}
    </li>
  );
  // Folded as on the detection page: only those that run and have nothing to say.
  const fine = items.filter((d) => d.state === "ok" && !d.reason_key);
  const attention = items.filter((d) => !fine.includes(d));
  return (
    <>
      <h3>{t(titleKey)}</h3>
      {attention.length > 0 && <ul className="status-list">{attention.map(row)}</ul>}
      {fine.length > 0 && (
        <Disclosure role="detectors-fine" summary={t(attention.length > 0 ? "detect_detectors_fine" : "lateral_detectors_all_fine", { n: String(fine.length) })}>
          <ul className="status-list">{fine.map(row)}</ul>
        </Disclosure>
      )}
    </>
  );
}

/** Pick key=value from the labels the current inventory carries. */
function LabelPicker({ name, choices, selected, onChange }: {
  name: string; choices: LabelChoice[]; selected: LabelSelector[]; onChange: (next: LabelSelector[]) => void;
}) {
  const [key, setKey] = useState(choices[0]?.key ?? "");
  const choice = choices.find((c) => c.key === key);
  const [value, setValue] = useState("");
  const add = () => {
    const v = value || choice?.values[0] || "";
    if (!key || !v || selected.some((s) => s.key === key && s.value === v)) return;
    onChange([...selected, { key, value: v }]);
  };
  return (
    <div className="stack" data-picker={name}>
      {selected.length === 0 ? <p className="muted">{t("lateral_none_set")}</p> : (
        <ul className="chips">
          {selected.map((s) => (
            <li key={`${s.key}=${s.value}`} className="chip">
              {`${s.key}=${s.value}`}
              <button type="button" className="btn-quiet" aria-label={t("lateral_remove_label")}
                      onClick={() => onChange(selected.filter((x) => x !== s))}>×</button>
            </li>
          ))}
        </ul>
      )}
      <div className="row">
        <label>
          {t("lateral_label_key")}
          <select name={`${name}_key`} value={key} onChange={(e) => { setKey(e.target.value); setValue(""); }}>
            {choices.map((c) => <option key={c.key} value={c.key}>{c.key}</option>)}
          </select>
        </label>
        <label>
          {t("lateral_label_value")}
          <select name={`${name}_value`} value={value || choice?.values[0] || ""} onChange={(e) => setValue(e.target.value)}>
            {(choice?.values ?? []).map((v) => <option key={v} value={v}>{v}</option>)}
          </select>
        </label>
        <button type="button" className="btn-quiet" onClick={add}>{t("lateral_add_label")}</button>
      </div>
      {choice?.truncated && <p className="hint">{t("lateral_labels_truncated", { n: "500" })}</p>}
    </div>
  );
}

export function Lateral() {
  const lang = useLang();
  const at = useSavedForm<LateralView, Form>({
    read: () => call("system.lateral.get"),
    write: (revision, f) => call("system.lateral.update", { revision, settings: fromForm(f) }),
    toForm,
  });
  const { view, form: settings, error } = at;
  const [newPort, setNewPort] = useState<{ port: string; proto: string; category: PortClass }>({ port: "", proto: "6", category: "remote" });
  const [portError, setPortError] = useState<string | null>(null);
  const change = (next: Form) => at.set(next);

  async function save(e: FormEvent) {
    e.preventDefault();
    const kept = await at.submit();
    afterSave(at.ref.current, kept !== null);
  }

  if (!view || !settings) {
    return (
      <section className="page">
        <div className="page-title"><h1>{t("nav_system_lateral")}</h1><Purpose>{t("purpose_system_lateral")}</Purpose></div>
        {error ? (
          <p className="form-error" role="alert" data-role="lateral-unread">
            {t(error.message_key, error.params)}{" "}
            <button type="button" className="btn-quiet inline-action" onClick={() => void at.reload()}>{t("btn_try_again")}</button>
          </p>
        ) : <p className="muted">{t("loading")}</p>}
      </section>
    );
  }
  const numbers = numbersOf(settings);
  const lists = settings.lists;
  const processes = settings.processes;
  const setNumber = (key: string, v: number | null) => at.set({ [nk(key)]: v } as Partial<Form>);
  const setList = (key: string, v: string) => at.set((f) => ({ ...f, lists: { ...f.lists, [key]: v } }));
  const st = view.status;
  const removed = settings.removed_admin_ports;
  // The ports as the form has them now, saved or not: the rules of effective_admin_ports (domain/lateral.py).
  const ports: AdminPortView[] = [
    ...view.port_choices.filter((p) => p.source !== "pce" || settings.include_pce_admin_services),
    ...settings.extra_admin_ports.map((x) => ({ ...x, category: x.category ?? "remote", source: "added" as const, name: null })),
  ].filter((p) => !removed.some((x) => x.port === p.port && (x.proto === null || x.proto === p.proto)));
  // One port counts in one class: the first entry decides, as for the detectors (AdminPortSet._lookup).
  const classOf = new Map<string, string>();
  for (const p of ports) if (!classOf.has(portText(p))) classOf.set(portText(p), p.category);
  const defaults = toNumbers(view.defaults);
  const systemAccountsChanged = settings.detectors.exclude_system_accounts !== view.defaults.detectors.exclude_system_accounts;
  const changed = NUMBERS.filter(({ key }) => numbers[key] !== defaults[key]);
  const refusedNumber = NUMBERS.find(({ key }) => error?.field?.split(".").includes(key));
  const refused = refusedNumber?.key;
  const refusedLabel = refusedNumber ? t(refusedNumber.labelKey) : null;
  // a port that cannot be added says why, at the box (review C02: nothing happened, and 0 was added)
  const addPort = () => {
    const port = parseNumber(newPort.port);
    const refuse = (why: string) => { setPortError(why); announce(why); focusSoon("input[name=new_port]"); };
    if (newPort.port.trim() === "") return refuse(t("lateral_port_needed"));
    if (port === null || !Number.isInteger(port) || port < 1 || port > 65535) return refuse(t("lateral_port_range"));
    const entry: PortEntry = { port, proto: newPort.proto === "" ? null : Number(newPort.proto), category: newPort.category };
    if (settings.extra_admin_ports.some((p) => samePort(p, entry))) {
      return refuse(t("lateral_port_added_before", { port: portText(entry) }));
    }
    change({ ...settings, extra_admin_ports: [...settings.extra_admin_ports, entry],
             removed_admin_ports: removed.filter((x) => !samePort(x, entry)) });
    setNewPort({ port: "", proto: "6", category: "remote" });
    setPortError(null);
    announce(t("lateral_port_added", { port: portText(entry) }));
  };
  return (
    <section className="page stack">
      <div className="page-title"><h1>{t("nav_system_lateral")}</h1><Purpose>{t("purpose_system_lateral")}</Purpose></div>
      <div className="card" data-role="lateral-status">
        <h2>{t("lateral_status_title")}</h2>
        {!st.collected && (
          <p className="notice" data-role="lateral-needs-traffic">
            {t("lateral_needs_traffic")} <Link to="/system/collection">{t("lateral_go_collection")}</Link>
          </p>
        )}
        <p data-role="baseline">
          {t("lateral_baseline", { days: String(st.baseline_days), required: String(st.baseline_required) })}
          {st.baseline_backfilling && <span className="hint"> {t("lateral_baseline_backfilling")}</span>}
        </p>
        <p className="hint">
          {st.detect_last_ok_at ? t("lateral_detect_last", { at: formatTime(st.detect_last_ok_at, lang) }) : t("lateral_detect_never")}
          {" · "}
          {st.exposure_last_ok_at ? t("lateral_exposure_last", { at: formatTime(st.exposure_last_ok_at, lang) }) : t("lateral_exposure_never")}
        </p>
        <DetectorList said={!st.collected} titleKey="lateral_detectors_lateral" items={st.detectors.filter((d) => !ANOMALY_DETECTORS.has(d.detector))} />
        <DetectorList said={!st.collected} titleKey="lateral_detectors_anomaly" items={st.detectors.filter((d) => ANOMALY_DETECTORS.has(d.detector))} />
        {st.stale_selectors.map((s) => (
          <p key={`${s.setting}-${s.key}-${s.value}`} className="badge" data-tone="warn">
            {t("lateral_stale_selector", { setting: label(SETTING_KEYS, s.setting), key: s.key, value: s.value })}
          </p>
        ))}
      </div>

      <form ref={at.ref} className="card stack" onSubmit={save} data-role="lateral-settings">
        <h2>{t("lateral_settings_title")}</h2>

        <div className="block">
        <h3>{t("lateral_critical_title")}</h3>
        <p className="hint">{t("lateral_critical_hint")}</p>
        <LabelPicker name="critical_assets" choices={view.label_choices} selected={settings.critical_assets}
                     onChange={(next) => change({ ...settings, critical_assets: next })} />
        </div>
        <div className="block">
        <h3>{t("lateral_admin_title")}</h3>
        <p className="hint">{t("lateral_admin_hint")}</p>
        <LabelPicker name="admin_groups" choices={view.label_choices} selected={settings.admin_groups}
                     onChange={(next) => change({ ...settings, admin_groups: next })} />
        </div>
        <label className="field-short">
          {t("lateral_env_key")}
          <input name="environment_label_key" value={settings.environment_label_key}
                 onChange={(e) => change({ ...settings, environment_label_key: e.target.value })} />
        </label>

        <div className="block">
        <h3>{t("lateral_ports_title")}</h3>
        <p className="hint">{t("lateral_ports_hint")}</p>
        <dl className="kv-list" data-role="ports-by-class">
          {Object.keys(CLASS_KEYS).map((c) => {
            const own = [...classOf].filter(([, category]) => category === c).map(([port]) => port);
            return <Fragment key={c}><dt>{label(CLASS_KEYS, c)}</dt><dd data-ports={c}>{own.join(", ") || t("lateral_ports_none")}</dd></Fragment>;
          })}
        </dl>
        <Disclosure role="ports-list" summary={t("lateral_ports_list", { n: String(ports.length) })}>
        <div className="table-wrap">
        <table className="table" data-role="admin-ports">
          <tbody>
            {ports.map((p) => (
              <tr key={`${p.source}-${p.port}-${p.proto}`} data-port={p.port}>
                <td>{portText(p)}</td>
                <td>{p.name ?? ""}</td>
                <td><span className="badge" data-tone="info" data-class={p.category}>{label(CLASS_KEYS, p.category)}</span></td>
                <td><span className="badge" data-tone="neutral">{label(SOURCE_KEYS, p.source)}</span></td>
                <td>
                  <button type="button" className="btn-quiet" onClick={() => p.source === "added"
                    ? change({ ...settings, extra_admin_ports: settings.extra_admin_ports.filter((x) => !samePort(x, p)) })
                    // the same port added by hand goes too: settings that both add and remove a port are refused
                    : change({ ...settings, removed_admin_ports: [...removed, { port: p.port, proto: p.proto }],
                               extra_admin_ports: settings.extra_admin_ports.filter((x) => !samePort(x, p)) })}>
                    {t("lateral_port_remove")}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        </div>
        </Disclosure>
        {removed.length > 0 && (
          <p className="hint">
            {t("lateral_removed_ports")}{" "}
            {removed.map((p) => (
              <button key={portText(p)} type="button" className="btn-quiet"
                      onClick={() => change({ ...settings, removed_admin_ports: removed.filter((x) => !samePort(x, p)) })}>
                {t("lateral_port_restore", { port: portText(p) })}
              </button>
            ))}
          </p>
        )}
        <div className="row">
          <label>
            {t("lateral_port")}
            <input name="new_port" inputMode="numeric" autoComplete="off" value={newPort.port}
                   aria-invalid={portError ? true : undefined} aria-describedby={portError ? "lateral-port-error" : undefined}
                   onChange={(e) => { setNewPort({ ...newPort, port: e.target.value }); setPortError(null); }}
                   onKeyDown={(e) => { if (e.key === "Enter" && !e.nativeEvent.isComposing) { e.preventDefault(); addPort(); } }} />
            {portError && <span className="field-error" id="lateral-port-error" data-role="lateral-port-error">{portError}</span>}
          </label>
          <label>
            {t("lateral_proto")}
            <select name="new_proto" value={newPort.proto} onChange={(e) => setNewPort({ ...newPort, proto: e.target.value })}>
              <option value="6">TCP</option>
              <option value="17">UDP</option>
              <option value="">{t("proto_any")}</option>
            </select>
          </label>
          <label>
            {t("lateral_port_class")}
            <select name="new_category" value={newPort.category} onChange={(e) => setNewPort({ ...newPort, category: e.target.value as PortClass })}>
              {Object.keys(CLASS_KEYS).map((c) => <option key={c} value={c}>{label(CLASS_KEYS, c)}</option>)}
            </select>
          </label>
          <button type="button" className="btn-quiet" onClick={addPort}>{t("lateral_add_port")}</button>
        </div>
        <label className="check">
          <input type="checkbox" name="include_pce_admin_services" checked={settings.include_pce_admin_services}
                 onChange={(e) => change({ ...settings, include_pce_admin_services: e.target.checked })} />
          {t("lateral_include_pce")}
        </label>
        {settings.include_pce_admin_services && view.skipped_pce_services.length > 0 && (
          <p className="hint" data-role="pce-skipped">
            {t("lateral_pce_skipped", {
              max: String(view.pce_admin_max_ports),
              services: view.skipped_pce_services.map((service) =>
                t("lateral_pce_skipped_service", { name: service.name, ports: String(service.ports) })).join(", "),
            })}
          </p>
        )}
        </div>

        <div className="block" data-role="anomaly-settings">
        <h3>{t("lateral_anomaly_title")}</h3>
        <p className="hint">{t("lateral_anomaly_hint")}</p>
        <label className="field-short">
          {t("lateral_peer_keys")}
          <input name="peer_group_keys" value={lists.peer_group_keys ?? ""} onChange={(e) => setList("peer_group_keys", e.target.value)} />
        </label>
        <p className="hint">{t("lateral_directory_hint")}</p>
        <LabelPicker name="directory_servers" choices={view.label_choices} selected={settings.directory_servers}
                     onChange={(next) => change({ ...settings, directory_servers: next })} />
        <label>
          {t("lateral_directory_ips")}
          <input name="directory_server_ips" value={lists.directory_server_ips ?? ""} onChange={(e) => setList("directory_server_ips", e.target.value)} />
        </label>
        <label className="block">
          {t("lateral_tools")}
          <textarea name="suspicious_tools" rows={3} value={lists.suspicious_tools ?? ""} onChange={(e) => setList("suspicious_tools", e.target.value)} />
          <span className="hint">{t("lateral_programs_split")}</span>
        </label>
        </div>

        <div className="block" data-role="thresholds">
        <h3>{t("lateral_detectors_settings_title")}</h3>
        {changed.length === 0 && !systemAccountsChanged ? <p className="hint">{t("lateral_thresholds_default")}</p> : (
          <div data-role="thresholds-changed">
            <p className="hint">{t("lateral_thresholds_changed", { n: String(changed.length + (systemAccountsChanged ? 1 : 0)) })}</p>
            <ul className="plain-list">
              {changed.map(({ key, labelKey }) => (
                <li key={key}>{t("lateral_threshold_changed", { name: t(labelKey), value: numbers[key] === null || numbers[key] === undefined ? "—" : String(numbers[key]),
                  standard: String(defaults[key] ?? "") })}</li>
              ))}
              {systemAccountsChanged && <li>{t("lateral_threshold_changed", { name: t("det_exclude_system"),
                value: t(settings.detectors.exclude_system_accounts ? "lateral_switch_on" : "lateral_switch_off"),
                standard: t(view.defaults.detectors.exclude_system_accounts ? "lateral_switch_on" : "lateral_switch_off") })}</li>}
            </ul>
          </div>
        )}
        {(numbers.observation_days ?? 0) > st.baseline_required && (
          <p className="hint" data-role="observation-capped">{t("lateral_observation_capped", { days: String(st.baseline_required) })}</p>
        )}
        <Disclosure role="thresholds-all" open={Boolean(refused)} summary={t("lateral_thresholds_all", { n: String(NUMBERS.length + 1) })}>
          {NUMBER_GROUPS.map((group) => (
            <fieldset key={group.id} data-group={group.id}>
              <legend>{t(group.titleKey)}</legend>
              <div className="form-grid">
                {group.numbers.map(({ key, labelKey }) => (
                  <label key={key}>
                    {t(labelKey)}
                    <NumberInput name={key} value={numbers[key] ?? null} whole={!FRACTIONS.has(key)} min={0} invalid={refused === key}
                                 describedBy={refused === key ? "lateral-settings-error" : undefined} onChange={(v) => setNumber(key, v)} />
                  </label>
                ))}
                {group.id === "fanout" && (
                  <label className="check">
                    <input type="checkbox" name="exclude_system_accounts" checked={settings.detectors.exclude_system_accounts}
                           onChange={(e) => change({ ...settings, detectors: { ...settings.detectors, exclude_system_accounts: e.target.checked } })} />
                    {t("det_exclude_system")}
                  </label>
                )}
              </div>
            </fieldset>
          ))}
        </Disclosure>
        </div>

        <h3>{t("lateral_expected_title")}</h3>
        <p className="hint">{t("lateral_expected_hint")}</p>
        <div className="form-grid">
          {settings.expected_initiators.map((e) => (
            <label key={portText(e)}>
              {portText(e)}
              <input name={`expected_${e.port}_${e.proto ?? "any"}`} value={processes[portText(e)] ?? ""}
                     onChange={(ev) => at.set((f) => ({ ...f, processes: { ...f.processes, [portText(e)]: ev.target.value } }))} />
            </label>
          ))}
        </div>

        <p className="hint">{t("lateral_programs_split")}</p>
        {error && <div className="form-error" role="alert" id="lateral-settings-error" data-field={error.field ?? ""}>
          {refusedLabel ? t("field_error", { field: refusedLabel, text: t(error.message_key, error.params) }) : t(error.message_key, error.params)}</div>}
        <ConflictNote at={at} labels={{ ...Object.fromEntries(NUMBERS.map(({ key, labelKey }) => [nk(key), t(labelKey)])),
          lists: t("lateral_anomaly_title"), processes: t("lateral_expected_title"), critical_assets: t("lateral_critical_title"),
          admin_groups: t("lateral_admin_title"), environment_label_key: t("lateral_env_key"), include_pce_admin_services: t("lateral_include_pce"),
          extra_admin_ports: t("lateral_ports_title"), removed_admin_ports: t("lateral_ports_title"), detectors: t("det_exclude_system"),
          directory_servers: t("lateral_directory_hint") } as Partial<Record<keyof Form & string, string>>}
          value={(key, theirs) => (typeof theirs[key] === "string" || typeof theirs[key] === "number" ? String(theirs[key]) : null)} />
        {at.saved && <p className="form-ok" role="status">{t("saved_ok")}</p>}
        <div className="actions">
          <button type="submit" className="btn-primary" disabled={at.busy} aria-busy={at.busy || undefined}>{t("btn_save")}</button>
        </div>
      </form>
      <KnownMarks />
    </section>
  );
}

registerNav({ section: "system", path: "/system/lateral", labelKey: "nav_system_lateral", order: 30, component: Lateral });
