import { type FormEvent, useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";

import { type ApiError, call } from "../../api/client";
import type { AlertDetail as Detail, AlertEvidence, PolicyExplanation, RuleRef } from "../../api/generated";
import { formatTime } from "../../components/ProbeResults";
import { HostLink } from "../../components/HostLink";
import { Purpose } from "../../components/ui";
import { t, useLang } from "../../i18n";
import { decisionWord, portWord } from "../../terms";
import { registerNav } from "../../shell/nav";
import { AlertBody } from "./AlertBody";
import { DELIVERY_TONES, deliveryText } from "./common";

type Row = Record<string, unknown>;

const FLOW_COLUMNS = ["src_hostname", "dst_hostname", "port", "policy_decision", "num_connections", "last_detected"];
const EVENT_COLUMNS = ["timestamp", "event_type", "status", "severity", "created_by_name"];
const COLUMN_KEYS: Record<string, string> = {
  src_hostname: "evidence_col_src", dst_hostname: "evidence_col_dst", port: "evidence_col_port",
  policy_decision: "evidence_col_decision", num_connections: "evidence_col_connections",
  last_detected: "evidence_col_last", timestamp: "evidence_col_time", event_type: "evidence_col_event_type",
  status: "evidence_col_status", severity: "evidence_col_severity", created_by_name: "evidence_col_actor",
};

const NOTE_KEYS: Record<NonNullable<AlertEvidence["note"]>, string> = {
  reply: "evidence_reply", nearby: "evidence_nearby", expired: "evidence_expired", missing: "evidence_missing",
};

function cell(row: Row, column: string, lang: string): string {
  const v = row[column];
  if (v === null || v === undefined) {
    if (column === "src_hostname") return String(row.src_ip ?? "");
    if (column === "dst_hostname") return String(row.dst_ip ?? "");
    if (column === "port") return portWord(null, typeof row.proto === "number" ? row.proto : null);
    return "";
  }
  if (column === "last_detected" || column === "timestamp") return formatTime(String(v), lang);
  if (column === "port") return portWord(typeof v === "number" ? v : null,
    typeof row.proto === "number" ? row.proto : null);
  if (column === "policy_decision") return decisionWord(String(v));
  return String(v);
}

/** A flow row's source or destination as a link to that host (its workload, else its address). */
function hostCell(row: Row, column: string) {
  const side = column === "src_hostname" ? "src" : column === "dst_hostname" ? "dst" : null;
  if (!side) return null;
  const href = row[`${side}_href`], ip = row[`${side}_ip`];
  const key = typeof href === "string" && href ? href : typeof ip === "string" && ip ? `ip:${ip}` : null;
  const name = String(row[column] ?? ip ?? "");
  return key && name ? <HostLink hostKey={key} name={name} section="connections" /> : null;
}

function Rules({ titleKey, rules }: { titleKey: string; rules: RuleRef[] }) {
  if (rules.length === 0) return null;
  return (
    <p>
      <strong>{t(titleKey)}</strong>{" "}
      {rules.map((r) => r.ruleset_name).join(", ")}
    </p>
  );
}

function Explanation({ e }: { e: PolicyExplanation }) {
  if (e.pce_error) return <p className="form-error" role="alert">{t("explain_failed", { error: e.pce_error })}</p>;
  if (e.source === "none") return <p className="hint">{t("explain_unplaced")}</p>;
  const none = e.allow.length + e.deny.length + e.override_deny.length === 0;
  return (
    <div className="hint" data-role="explanation">
      {none && <p>{t("explain_no_rule")}</p>}
      <Rules titleKey="explain_allow" rules={e.allow} />
      <Rules titleKey="explain_deny" rules={e.deny} />
      <Rules titleKey="explain_override_deny" rules={e.override_deny} />
      {e.partial && <p>{t("explain_partial", { ends: e.unresolved.join(", ") })}</p>}
    </div>
  );
}

function Evidence({ alertId, kind }: { alertId: string; kind: string | null }) {
  const lang = useLang();
  const [ev, setEv] = useState<AlertEvidence | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [explained, setExplained] = useState<Record<number, PolicyExplanation | ApiError>>({});

  useEffect(() => {
    void call("alerts.evidence", undefined, { alert_id: alertId }).then((env) => {
      if (env.ok && env.data) setEv(env.data);
      else setError(env.error);
    });
  }, [alertId]);

  async function explain(i: number, row: Row) {
    const env = await call("alerts.explain", {
      src_href: (row.src_href as string | null) ?? null, src_ip: String(row.src_ip ?? ""),
      dst_href: (row.dst_href as string | null) ?? null, dst_ip: String(row.dst_ip ?? ""),
      port: Number(row.port ?? 0), proto: Number(row.proto ?? 6),
    }, { alert_id: alertId });
    setExplained({ ...explained, [i]: env.ok && env.data ? env.data : (env.error as ApiError) });
  }

  if (!kind) return <p className="muted">{t("evidence_none")}</p>;
  if (error) return <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>;
  if (!ev) return <p className="muted">{t("loading")}</p>;
  const columns = ev.kind === "flow" ? FLOW_COLUMNS : EVENT_COLUMNS;
  const gaps = ev.coverage?.gaps ?? [];
  return (
    <div data-role="evidence">
      {gaps.length > 0 && <p className="notice">{t("evidence_gaps", { n: String(gaps.length) })}</p>}
      {ev.limit_hit && <p className="hint">{t("evidence_limit", { n: String(ev.rows.length) })}</p>}
      {ev.note && ev.rows.length > 0 && <p className="notice" data-role="evidence-note">{t(NOTE_KEYS[ev.note])}</p>}
      {ev.rows.length === 0 ? <p className="muted">{t(ev.note ? NOTE_KEYS[ev.note] : "evidence_empty")}</p> : (
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                {columns.map((c) => <th key={c}>{t(COLUMN_KEYS[c] ?? c)}</th>)}
                {ev.kind === "flow" && <th />}
              </tr>
            </thead>
            <tbody>
              {ev.rows.map((row, i) => {
                const result = explained[i];
                return [
                  <tr key={`r${i}`}>
                    {columns.map((c) => <td key={c}>{hostCell(row, c) ?? cell(row, c, lang)}</td>)}
                    {ev.kind === "flow" && (
                      <td><button type="button" className="btn-quiet" onClick={() => void explain(i, row)}>{t("explain_button")}</button></td>
                    )}
                  </tr>,
                  result && (
                    <tr key={`e${i}`}>
                      <td colSpan={columns.length + 1}>
                        {"message_key" in result
                          ? <p className="form-error" role="alert">{t(result.message_key, result.params)}</p>
                          : <Explanation e={result} />}
                      </td>
                    </tr>
                  ),
                ];
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/** Mark the detection behind a lateral alert known (spec §6.5.8): later alerts about it are recorded, not sent. */
function MarkKnown({ alertId }: { alertId: string }) {
  const [reason, setReason] = useState("");
  const [scope, setScope] = useState<"detection" | "subject">("detection");
  const [error, setError] = useState<ApiError | null>(null);
  const [done, setDone] = useState(false);
  async function submit(e: FormEvent) {
    e.preventDefault();
    const env = await call("alerts.mark_known", { scope, reason }, { alert_id: alertId });
    if (env.ok) {
      setDone(true);
      setError(null);
    } else setError(env.error);
  }
  return (
    <form className="card stack" onSubmit={submit} data-role="mark-known" id="mark-known">
      <h2>{t("alert_known_title")}</h2>
      <p className="hint">{t("alert_known_hint")}</p>
      <label className="block">
        {t("alert_known_reason_label")}
        <input name="known_reason" value={reason} maxLength={500} onChange={(e) => { setReason(e.target.value); setDone(false); }} />
      </label>
      <label className="check">
        <input type="radio" name="known_scope" checked={scope === "detection"} onChange={() => setScope("detection")} />
        {t("alert_known_scope_detection")}
      </label>
      <label className="check">
        <input type="radio" name="known_scope" checked={scope === "subject"} onChange={() => setScope("subject")} />
        {t("alert_known_scope_subject")}
      </label>
      {error && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
      {done && <p className="form-ok" role="status">{t("alert_known_marked")}</p>}
      <div className="actions">
        <button type="submit" className="btn-primary" disabled={!reason.trim()}>{t("alert_known_mark")}</button>
      </div>
    </form>
  );
}

export function AlertDetail() {
  const lang = useLang();
  const { id = "" } = useParams();
  const [d, setD] = useState<Detail | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [note, setNote] = useState("");
  const [noteError, setNoteError] = useState<ApiError | null>(null);

  useEffect(() => {
    void call("alerts.get", undefined, { alert_id: id }).then((env) => {
      if (env.ok && env.data) setD(env.data);
      else setError(env.error);
    });
  }, [id]);

  async function addNote(e: FormEvent) {
    e.preventDefault();
    const env = await call("alerts.note_add", { body: note }, { alert_id: id });
    if (env.ok && env.data) {
      setD(env.data);
      setNote("");
      setNoteError(null);
    } else setNoteError(env.error);
  }

  if (!d) {
    return (
      <section className="page">
        <div className="page-title"><h1>{t("alert_detail_title")}</h1><Purpose>{t("purpose_alert_detail")}</Purpose></div>
        {error && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
      </section>
    );
  }
  return (
    <section className="page stack" data-role="alert-detail">
      <p><Link to="/">{t("alert_back")}</Link></p>
      <div className="page-head">
        <div className="page-title"><h1>{d.rule_name}</h1><Purpose>{t("purpose_alert_detail")}</Purpose></div>
      </div>
      <div className="card"><AlertBody d={d} full /></div>
      <div className="card stack">
        <h2>{t("alert_evidence_title")}</h2>
        <p className="hint">{t("alert_evidence_hint")}</p>
        <Evidence alertId={id} kind={d.evidence_kind} />
      </div>
      <div className="card stack" data-role="deliveries">
        <h2>{t("alert_delivery_title")}</h2>
        <ul className="status-list">
          {d.deliveries.map((x) => (
            <li key={x.channel} data-delivery={x.status}>
              <span className="badge" data-tone={DELIVERY_TONES[x.status]}>{deliveryText(x)}</span>
              {x.attempts > 0 && <span className="hint"> {t("delivery_attempts", { n: String(x.attempts) })}</span>}
              {x.last_error && <span className="hint" data-role="delivery-error"> {x.status === "sent" ? t("delivery_not_reached", { who: x.last_error }) : x.last_error}</span>}
            </li>
          ))}
        </ul>
      </div>
      {d.rule_type === "lateral" && !d.withdrawn && <MarkKnown alertId={id} />}
      <form className="card stack" onSubmit={addNote} data-role="notes">
        <h2>{t("alert_notes_title")}</h2>
        {d.notes.length === 0 ? <p className="muted">{t("alert_notes_none")}</p> : (
          <ul className="stack">
            {d.notes.map((n) => (
              <li key={n.id}>
                <p>{n.body}</p>
                <p className="hint">{t("alert_note_by", { who: n.created_by, at: formatTime(n.created_at, lang) })}</p>
              </li>
            ))}
          </ul>
        )}
        <label className="block">
          {t("alert_note_add_label")}
          <textarea name="note" rows={3} value={note} onChange={(e) => setNote(e.target.value)} maxLength={4000} />
        </label>
        {noteError && <p className="form-error" role="alert">{t(noteError.message_key, noteError.params)}</p>}
        <div className="actions">
          <button type="submit" className="btn-primary" disabled={!note.trim()}>{t("alert_note_add")}</button>
        </div>
      </form>
    </section>
  );
}

registerNav({ section: "watch", path: "/alerts/:id", labelKey: "alert_detail_title", order: 11, component: AlertDetail,
              hidden: true });
