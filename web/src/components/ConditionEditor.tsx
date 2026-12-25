// A flow condition (FlowCondition) as a form: source and destination (or either end) by label, label group, address
// or IP list, and what each must not be; ports and named services, the reported decision, processes, users, Windows
// service names and transmission. Labels and the PCE objects come from what the inventory last read
// (alert_rules.condition_choices); one named that the PCE no longer has is shown as such, never dropped.
import { useState } from "react";

import type { ConditionChoices, EndpointFilter, FlowCondition, PolicyDecision, PortProto } from "../api/generated";
import { t } from "../i18n";
import { decisionWord } from "../terms";

export const NO_CHOICES: ConditionChoices = { labels: [], ip_lists: [], label_groups: [], services: [], environment_key: "env" };

const DECISIONS: PolicyDecision[] = ["allowed", "potentially_blocked", "blocked", "unknown"];
type Transmission = NonNullable<FlowCondition["transmissions"]>[number];
const TRANSMISSIONS: Transmission[] = ["unicast", "broadcast", "multicast"];
const TX_KEYS: Record<string, string> = { unicast: "cond_tx_unicast", broadcast: "cond_tx_broadcast", multicast: "cond_tx_multicast" };
const ADVANCED_LIST_KEYS = {
  initiator_processes: "cond_initiator_processes", initiator_users: "cond_initiator_users",
  service_processes: "cond_service_processes", service_users: "cond_service_users",
} as const;

const SIDE_KEYS: Record<string, string> = {
  src: "cond_src", dst: "cond_dst", src_exclude: "cond_src_exclude", dst_exclude: "cond_dst_exclude", exclude: "rule_exclude",
  either: "cond_either", either_exclude: "cond_either_exclude",
};
const HINT_KEYS: Record<string, string> = {
  src: "cond_side_hint", dst: "cond_side_hint", exclude: "rule_exclude_hint", either: "cond_either_hint",
};

/** What is wrong with one address or network as written, in words (null: it is one). A range is not taken here:
 * the PCE matches an address or a network, and an IP List holds ranges. */
export function addressProblem(token: string): string | null {
  if (/^[^/]+-[^/]+$/.test(token)) return t("cond_ip_range", { value: token });
  const [address = "", prefix, ...more] = token.split("/");
  if (more.length) return t("cond_ip_bad", { value: token });
  const v4 = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(address);
  let max: number;
  if (v4) {
    if (v4.slice(1).some((octet) => Number(octet) > 255)) return t("cond_ip_bad", { value: token });
    max = 32;
  } else if (address.includes(":")) {
    try { new URL(`http://[${address}]/`); } catch { return t("cond_ip_bad", { value: token }); }
    max = 128;
  } else return t("cond_ip_bad", { value: token });
  if (prefix !== undefined && !(/^\d{1,3}$/.test(prefix) && Number(prefix) <= max)) {
    return t("cond_ip_prefix", { value: token, max: String(max) });
  }
  return null;
}

const list = (text: string) => text.split(/[\s,]+/).map((s) => s.trim()).filter(Boolean);
const names = (text: string) => text.split(",").map((s) => s.trim()).filter(Boolean);

function portsText(ports: PortProto[] | undefined): string {
  return (ports ?? []).map((p) => {
    const port = p.port == null ? "" : `${p.port}${p.to_port != null ? `-${p.to_port}` : ""}`;
    const proto = p.proto == null ? "any" : p.proto === 6 ? "tcp" : p.proto === 17 ? "udp" : `proto:${p.proto}`;
    return port ? `${port}/${proto}` : proto === "any" ? "" : `proto:${p.proto}`;
  }).join(", ");
}

function parsePorts(text: string): PortProto[] | null {
  const out: PortProto[] = [];
  for (const token of list(text)) {
    const onlyProto = /^proto:(\d+)$/i.exec(token);
    if (onlyProto) {
      const proto = Number(onlyProto[1]);
      if (proto > 255) return null;
      out.push({ port: null, to_port: null, proto });
      continue;
    }
    const m = /^(-?\d+)(?:-(\d+))?(?:\/(any|tcp|udp|proto:\d+))?$/i.exec(token);
    if (!m) return null;
    const port = Number(m[1]);
    const toPort = m[2] ? Number(m[2]) : null;
    const rawProto = m[3]?.toLowerCase();
    const proto = rawProto === undefined ? 6 : rawProto === "any" ? null : rawProto === "tcp" ? 6
      : rawProto === "udp" ? 17 : Number(rawProto.slice("proto:".length));
    if (port < -1 || port > 65535 || (toPort !== null && (port < 0 || toPort > 65535 || toPort < port))
        || (typeof proto === "number" && proto > 255)) return null;
    out.push({ port, to_port: toPort, proto });
  }
  return out;
}

function endpointHasAdvanced(value: EndpointFilter | null | undefined): boolean {
  return Boolean(value?.hrefs?.length || (value?.hasOwnProperty("match") && value.match === "all"));
}

function EndpointAdvanced({ name, value, onChange }: {
  name: string; value: EndpointFilter | null | undefined; onChange: (next: EndpointFilter | null) => void;
}) {
  const endpoint = value ?? {};
  const labels = Boolean(endpoint.labels?.length || endpoint.label_groups?.length);
  const hosts = Boolean(endpoint.ips?.length || endpoint.hrefs?.length || endpoint.ip_lists?.length || endpoint.public);
  const set = (next: EndpointFilter) => onChange((next.labels?.length || next.label_groups?.length || next.ips?.length
    || next.hrefs?.length || next.ip_lists?.length || next.public) ? next : null);
  return (
    <div className="stack" data-role={`${name}-advanced`}>
      {endpoint.hrefs?.length ? (
        <div className="stack">
          <span>{t("cond_workload_hrefs")}</span>
          <ul className="chips">
            {endpoint.hrefs.map((href) => (
              <li className="chip" key={href} data-href={href}>
                {href}
                <button type="button" className="btn-quiet" aria-label={t("lateral_remove_label")}
                        onClick={() => set({ ...endpoint, hrefs: endpoint.hrefs?.filter((item) => item !== href) })}>×</button>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {labels && hosts && (
        <label>
          {t("cond_match")}
          <select name={`${name}_match`} value={endpoint.match ?? "any"}
                  onChange={(event) => set({ ...endpoint, match: event.target.value as EndpointFilter["match"] })}>
            <option value="any">{t("cond_match_any")}</option>
            <option value="all">{t("cond_match_all")}</option>
          </select>
        </label>
      )}
    </div>
  );
}

/** PCE objects named by href: chips (a name the PCE no longer has says so) and a picker of the known ones. */
function HrefPicker({ name, kind, title, hint, picked, options, gone, addKey, onChange }: {
  name: string; kind: "ip-list" | "label-group" | "service"; title: string; hint?: string; picked: string[];
  options: { href: string; name: string }[]; gone: string; addKey: string; onChange: (next: string[]) => void;
}) {
  const [pick, setPick] = useState("");
  if (options.length === 0 && picked.length === 0) return null;
  const label = (href: string) => options.find((o) => o.href === href)?.name ?? gone;
  return (
    <div className="stack" data-role={name}>
      <span>{title}</span>
      {picked.length > 0 && (
        <ul className="chips">
          {picked.map((href) => (
            <li key={href} className="chip" {...{ [`data-${kind}`]: href }}>
              {label(href)}
              <button type="button" className="btn-quiet" aria-label={t("lateral_remove_label")}
                      onClick={() => onChange(picked.filter((x) => x !== href))}>×</button>
            </li>
          ))}
        </ul>
      )}
      {options.length > 0 && (
        <div className="row">
          <select name={name} aria-label={title} value={pick || options[0]?.href || ""} onChange={(e) => setPick(e.target.value)}>
            {options.map((o) => <option key={o.href} value={o.href}>{o.name}</option>)}
          </select>
          <button type="button" className="btn-quiet"
                  onClick={() => {
                    const href = pick || options[0]?.href;
                    if (href && !picked.includes(href)) onChange([...picked, href]);
                  }}>{t(addKey)}</button>
        </div>
      )}
      {hint && <p className="hint">{hint}</p>}
    </div>
  );
}

// One endpoint condition; the lateral alert rule's exclusion uses it alone (name "exclude").
export function Side({ name, value, choices, onChange, onInvalid }: {
  name: string; value: EndpointFilter | null | undefined; choices: ConditionChoices;
  onChange: (next: EndpointFilter | null) => void;
  /** what is wrong with the addresses typed (null: nothing) */
  onInvalid?: (problem: string | null) => void;
}) {
  const v = value ?? {};
  const [ipProblem, setIpProblem] = useState<string | null>(null);
  const ipError = `cond-ips-error-${name}`;
  const labelChoices = choices.labels;
  // the choices may come after the editor is drawn: a key picked before them (none) is their first
  const [picked, setKey] = useState(labelChoices[0]?.key ?? "");
  const key = labelChoices.some((c) => c.key === picked) ? picked : labelChoices[0]?.key ?? "";
  const choice = labelChoices.find((c) => c.key === key);
  const [val, setVal] = useState("");
  const labels = v.labels ?? [];
  const set = (next: EndpointFilter) =>
    onChange((next.labels?.length || next.label_groups?.length || next.ips?.length || next.hrefs?.length
      || next.ip_lists?.length || next.public) ? next : null);
  const add = () => {
    const chosen = val || choice?.values[0] || "";
    if (!key || !chosen) return;
    const others = labels.filter((l) => l.key !== key);
    const same = labels.find((l) => l.key === key);
    const values = same ? [...new Set([...same.values, chosen])] : [chosen];
    set({ ...v, labels: [...others, { key, values: values as [string, ...string[]] }] });
  };
  const groups = choices.label_groups.map((g) => ({ href: g.href, name: `${g.name} (${g.key})` }));
  return (
    <fieldset className="stack" data-side={name}>
      <legend>{t(SIDE_KEYS[name] ?? name)}</legend>
      {labels.length > 0 && (
        <ul className="chips">
          {labels.map((l) => (
            <li key={l.key} className="chip">
              {`${l.key}=${l.values.join("|")}`}
              <button type="button" className="btn-quiet" aria-label={t("lateral_remove_label")}
                      onClick={() => set({ ...v, labels: labels.filter((x) => x !== l) })}>×</button>
            </li>
          ))}
        </ul>
      )}
      {labelChoices.length > 0 && (
        <div className="row">
          <select name={`${name}_label_key`} aria-label={t("lateral_label_key")} value={key} onChange={(e) => { setKey(e.target.value); setVal(""); }}>
            {labelChoices.map((c) => <option key={c.key} value={c.key}>{c.key}</option>)}
          </select>
          <select name={`${name}_label_value`} aria-label={t("lateral_label_value")} value={val || choice?.values[0] || ""} onChange={(e) => setVal(e.target.value)}>
            {(choice?.values ?? []).map((x) => <option key={x} value={x}>{x}</option>)}
          </select>
          <button type="button" className="btn-quiet" onClick={add}>{t("cond_add_label")}</button>
        </div>
      )}
      {choice?.truncated && <p className="hint">{t("lateral_labels_truncated", { n: "500" })}</p>}
      <HrefPicker name={`${name}_label_group`} kind="label-group" title={t("cond_label_groups")} hint={t("cond_label_group_hint")}
                  picked={v.label_groups ?? []} options={groups} gone={t("cond_label_group_gone")}
                  addKey="cond_add_label_group" onChange={(label_groups) => set({ ...v, label_groups })} />
      <label>
        {t("cond_ips")}
        <input name={`${name}_ips`} defaultValue={(v.ips ?? []).join(", ")} placeholder="10.0.0.5, 10.1.0.0/16"
               aria-invalid={ipProblem ? true : undefined} aria-describedby={ipProblem ? ipError : undefined}
               onBlur={(e) => {
                 const ips = list(e.target.value);
                 const wrong = ips.map(addressProblem).filter(Boolean);
                 // said at the box, with what is wrong; the rule keeps the last addresses that were right
                 const problem = wrong.length ? `${t(SIDE_KEYS[name] ?? name)} ${t("cond_ips")}：${wrong.join(" ")}` : null;
                 setIpProblem(problem);
                 onInvalid?.(problem);
                 if (!problem) set({ ...v, ips });
               }} />
        {ipProblem && <span className="field-error" id={ipError} role="alert" data-role="ips-error">{ipProblem}</span>}
      </label>
      <HrefPicker name={`${name}_ip_list`} kind="ip-list" title={t("cond_ip_lists")} picked={v.ip_lists ?? []} options={choices.ip_lists}
                  gone={t("cond_ip_list_gone")} addKey="cond_add_ip_list" onChange={(ip_lists) => set({ ...v, ip_lists })} />
      <label className="check">
        <input type="checkbox" name={`${name}_public`} checked={v.public ?? false}
               onChange={(e) => set({ ...v, public: e.target.checked })} />
        <span>{t("cond_public")} <span className="hint">{t("cond_public_hint")}</span></span>
      </label>
      <p className="hint">{t(HINT_KEYS[name] ?? "cond_exclude_hint")}</p>
    </fieldset>
  );
}

function Transmissions({ name, legendKey, value, onChange }: {
  name: string; legendKey: string; value: Transmission[]; onChange: (next: Transmission[]) => void;
}) {
  return (
    <fieldset>
      <legend>{t(legendKey)}</legend>
      <div className="row">
        {TRANSMISSIONS.map((x) => (
          <label key={x} className="check">
            <input type="checkbox" name={`${name}_${x}`} checked={value.includes(x)}
                   onChange={(e) => onChange(e.target.checked ? [...value, x] : value.filter((y) => y !== x))} />
            {t(TX_KEYS[x] ?? x)}
          </label>
        ))}
      </div>
    </fieldset>
  );
}

export function ConditionEditor({ value, choices, onChange, onInvalid, full = false, forceAdvancedOpen = false, forceExclusionsOpen = false, section = "all" }: {
  value: FlowCondition; choices: ConditionChoices; onChange: (next: FlowCondition) => void;
  onInvalid: (field: string | null) => void; full?: boolean; forceAdvancedOpen?: boolean; forceExclusionsOpen?: boolean;
  section?: "all" | "common" | "rest";
}) {
  const decisions = value.decisions ?? [];
  const services = choices.services;
  const excluding = Boolean(value.src_exclude || value.dst_exclude || value.either_exclude || value.exclude_ports?.length
    || value.exclude_services?.length || value.exclude_processes?.length || value.exclude_windows_services?.length
    || value.exclude_transmissions?.length);
  const advancedSides = ["src", "dst", "either", "src_exclude", "dst_exclude", "either_exclude"] as const;
  const advancedFields = Boolean(value.service_process || value.service_user || value.text || value.initiator_processes?.length
    || value.initiator_users?.length || value.service_processes?.length || value.service_users?.length
    || advancedSides.some((side) => endpointHasAdvanced(value[side])));
  // each port box is right or wrong on its own: putting one right does not take back what is said about the other
  const [bad, setBad] = useState<Record<string, boolean>>({});
  const mark = (field: string, wrong: boolean) => {
    const next = { ...bad, [field]: wrong };
    setBad(next);
    const first = Object.keys(next).find((f) => next[f]);
    onInvalid(first ? `condition.${first}` : null);
  };
  const ports = (field: "ports" | "exclude_ports", text: string) => {
    const parsed = parsePorts(text);
    mark(field, parsed === null);
    if (parsed !== null) onChange({ ...value, [field]: parsed });
  };
  const sideProps = (side: "src" | "dst" | "either" | "src_exclude" | "dst_exclude" | "either_exclude") => ({
    name: side, value: value[side], choices, onInvalid: (problem: string | null) => mark(`${side}.ips`, problem !== null),
    onChange: (next: EndpointFilter | null) => onChange({ ...value, [side]: next }),
  });
  const portsError = (field: "ports" | "exclude_ports") => bad[field]
    ? <span className="field-error" id={`cond-${field}-error`} role="alert" data-role={`${field}-error`}>{t("rule_ports_invalid")}</span> : null;
  const common = section !== "rest";
  const rest = section !== "common";
  return (
    <div className="stack" data-role="condition">
      {common && <div className="form-grid">
        <Side {...sideProps("src")} />
        <Side {...sideProps("dst")} />
      </div>}
      {rest && <details open={Boolean(value.either)}>
        <summary>{t("cond_either")}</summary>
        <Side {...sideProps("either")} />
      </details>}
      {common && <><label>
        {t("cond_ports")}
        <input name="ports" defaultValue={portsText(value.ports)} placeholder={t("cond_ports_placeholder")} aria-invalid={bad.ports || undefined}
               aria-describedby={bad.ports ? "cond-ports-error" : undefined}
               onBlur={(e) => ports("ports", e.target.value)} />
        {portsError("ports")}
      </label>
      <p className="hint">{t("cond_ports_hint")}</p></>}
      {rest && <HrefPicker name="service" kind="service" title={t("cond_services")} hint={t("cond_services_hint")} picked={value.services ?? []}
                  options={services} gone={t("cond_service_gone")} addKey="cond_add_service"
                  onChange={(next) => onChange({ ...value, services: next })} />}
      {common && <fieldset>
        <legend>{t("cond_decisions")}</legend>
        <div className="row">
          {DECISIONS.map((d) => (
            <label key={d} className="check">
              <input type="checkbox" name={`decision_${d}`} checked={decisions.includes(d)}
                     onChange={(e) => onChange({ ...value, decisions: e.target.checked ? [...decisions, d] : decisions.filter((x) => x !== d) })} />
              {decisionWord(d)}
            </label>
          ))}
        </div>
        <p className="hint">{t("cond_decisions_hint")}</p>
      </fieldset>}
      {rest && <>
      <div className="form-grid">
        <label>
          {t("cond_initiator_process")}
          <input name="initiator_process" value={value.initiator_process ?? ""}
                 onChange={(e) => onChange({ ...value, initiator_process: e.target.value || null })} />
        </label>
        <label>
          {t("cond_initiator_user")}
          <input name="initiator_user" value={value.initiator_user ?? ""}
                 onChange={(e) => onChange({ ...value, initiator_user: e.target.value || null })} />
        </label>
        <label>
          {t("cond_windows_services")}
          <input name="windows_services" defaultValue={(value.windows_services ?? []).join(", ")} placeholder="wuauserv, Spooler"
                 onBlur={(e) => onChange({ ...value, windows_services: names(e.target.value) })} />
        </label>
      </div>
      <Transmissions name="transmission" legendKey="cond_transmissions" value={value.transmissions ?? []}
                     onChange={(transmissions) => onChange({ ...value, transmissions })} />
      <p className="hint">{t("cond_transmissions_hint")}</p>
      <label className="check">
        <input type="checkbox" name="exclude_system_accounts" checked={value.exclude_system_accounts ?? false}
               onChange={(e) => onChange({ ...value, exclude_system_accounts: e.target.checked })} />
        {t("cond_exclude_system")}
      </label>
      {full && (
        <details open={advancedFields || forceAdvancedOpen}>
          <summary>{t("cond_advanced")}</summary>
          <div className="stack">
            {advancedSides.map((side) => (
              <EndpointAdvanced key={side} name={side} value={value[side]}
                                onChange={(next) => onChange({ ...value, [side]: next })} />
            ))}
            <div className="form-grid">
              <label>
                {t("cond_service_process")}
                <input name="service_process" value={value.service_process ?? ""}
                       onChange={(event) => onChange({ ...value, service_process: event.target.value || null })} />
              </label>
              <label>
                {t("cond_service_user")}
                <input name="service_user" value={value.service_user ?? ""}
                       onChange={(event) => onChange({ ...value, service_user: event.target.value || null })} />
              </label>
              <label>
                {t("cond_text")}
                <input name="text" value={value.text ?? ""}
                       onChange={(event) => onChange({ ...value, text: event.target.value || null })} />
              </label>
            </div>
            <div className="form-grid">
              {(["initiator_processes", "initiator_users", "service_processes", "service_users"] as const).map((field) => (
                <label key={field}>
                  {t(ADVANCED_LIST_KEYS[field])}
                  {/* parsed when the box is left: parsing each keystroke would swallow the new line being typed */}
                  <textarea name={field} rows={3} defaultValue={(value[field] ?? []).join("\n")}
                            onBlur={(event) => onChange({ ...value, [field]: event.target.value.split("\n").map((x) => x.trim()).filter(Boolean) })} />
                </label>
              ))}
            </div>
          </div>
        </details>
      )}
      <details open={excluding || forceExclusionsOpen}>
        <summary>{t("cond_exclusions")}</summary>
        <div className="stack">
          <div className="form-grid">
            <Side {...sideProps("src_exclude")} />
            <Side {...sideProps("dst_exclude")} />
          </div>
          <Side {...sideProps("either_exclude")} />
          <label>
            {t("cond_exclude_ports")}
            <input name="exclude_ports" defaultValue={portsText(value.exclude_ports)} aria-invalid={bad.exclude_ports || undefined}
                   aria-describedby={bad.exclude_ports ? "cond-exclude_ports-error" : undefined}
                   placeholder={t("cond_ports_placeholder")}
                   onBlur={(e) => ports("exclude_ports", e.target.value)} />
            {portsError("exclude_ports")}
          </label>
          <HrefPicker name="exclude_service" kind="service" title={t("cond_exclude_services")} picked={value.exclude_services ?? []}
                      options={services} gone={t("cond_service_gone")} addKey="cond_add_service"
                      onChange={(next) => onChange({ ...value, exclude_services: next })} />
          <div className="form-grid">
            <label>
              {t("cond_exclude_processes")}
              <input name="exclude_processes" defaultValue={(value.exclude_processes ?? []).join(", ")}
                     placeholder="svchost.exe, backup-agent"
                     onBlur={(e) => onChange({ ...value, exclude_processes: names(e.target.value) })} />
            </label>
            <label>
              {t("cond_exclude_windows_services")}
              <input name="exclude_windows_services" defaultValue={(value.exclude_windows_services ?? []).join(", ")}
                     onBlur={(e) => onChange({ ...value, exclude_windows_services: names(e.target.value) })} />
            </label>
          </div>
          <Transmissions name="exclude_transmission" legendKey="cond_exclude_transmissions"
                         value={value.exclude_transmissions ?? []}
                         onChange={(exclude_transmissions) => onChange({ ...value, exclude_transmissions })} />
          <p className="hint">{t("cond_exclude_hint")}</p>
        </div>
      </details>
      </>}
    </div>
  );
}
