import { type FormEvent, useEffect, useId, useRef, useState } from "react";
import { Link, useLocation, useParams } from "react-router-dom";

import { type ApiError, call } from "../../api/client";
import type { AlertDetail as Detail, AlertEvidence, Caller, KnownView, PolicyExplanation, RuleRef } from "../../api/generated";
import { Confirm } from "../../components/Confirm";
import { formatTime } from "../../components/ProbeResults";
import { EventCaller } from "../../components/EventCaller";
import { HostLink } from "../../components/HostLink";
import { Purpose } from "../../components/ui";
import { t, useLang } from "../../i18n";
import { decisionWord, portWord } from "../../terms";
import { announce } from "../../shell/announce";
import { focusSoon } from "../../shell/focus";
import { registerNav } from "../../shell/nav";
import { useAct } from "../../shell/requests";
import { useUnsavedChanges } from "../../shell/unsaved";
import "./alerts.css";
import { AlertBody } from "./AlertBody";
import { DELIVERY_TONES, deliveryText } from "./common";

type Row = Record<string, unknown>;

const FLOW_COLUMNS = ["src_hostname", "dst_hostname", "port", "policy_decision", "num_connections", "last_detected"];
const EVENT_COLUMNS = ["timestamp", "event_type", "status", "severity", "created_by_name", "caller"];
const COLUMN_KEYS: Record<string, string> = {
  src_hostname: "evidence_col_src", dst_hostname: "evidence_col_dst", port: "evidence_col_port",
  policy_decision: "evidence_col_decision", num_connections: "evidence_col_connections",
  last_detected: "evidence_col_last", timestamp: "evidence_col_time", event_type: "evidence_col_event_type",
  status: "evidence_col_status", severity: "evidence_col_severity", created_by_name: "evidence_col_actor", caller: "evidence_col_caller",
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
    const answer: PolicyExplanation | ApiError = env.ok && env.data ? env.data : (env.error as ApiError);
    setExplained((now) => ({ ...now, [i]: answer }));  // with the others asked meanwhile
    announce("message_key" in answer ? t(answer.message_key, answer.params)
      : answer.allow.length + answer.deny.length + answer.override_deny.length === 0 ? t("explain_no_rule") : t("explain_done"));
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
          <table className="table" data-narrow="cards">
            <thead>
              <tr>
                {columns.map((c) => <th key={c}>{t(COLUMN_KEYS[c] ?? c)}</th>)}
                {ev.kind === "flow" && <th><span className="sr-only">{t("table_actions")}</span></th>}
              </tr>
            </thead>
            <tbody>
              {ev.rows.map((row, i) => {
                const result = explained[i];
                return [
                  <tr key={`r${i}`}>
                    {columns.map((c) => <td key={c} data-label={t(COLUMN_KEYS[c] ?? c)}>{c === "caller" ? <EventCaller caller={row.caller as Caller | undefined} />
                      : hostCell(row, c) ?? cell(row, c, lang)}</td>)}
                    {ev.kind === "flow" && (
                      <td><button type="button" className="btn-quiet" onClick={() => void explain(i, row)}>{t("explain_button")}</button></td>
                    )}
                  </tr>,
                  result && (
                    <tr key={`e${i}`}>
                      <td colSpan={columns.length + 1}>
                        {/* stays in sight in a table scrolled sideways (styles/access.css) */}
                        <div className="stay" data-role="explain-result">
                          {"message_key" in result
                            ? <p className="form-error" role="alert">{t(result.message_key, result.params)}</p>
                            : <Explanation e={result} />}
                        </div>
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

/** One mark that covers this alert's kind now: who set it, when, for what, and the way to take it back. */
function MarkNow({ m, onRemoved }: { m: KnownView; onRemoved: () => void }) {
  const lang = useLang();
  const [asking, setAsking] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const [running, act] = useAct();
  const remove = () => act(async () => {
    const env = await call("system.lateral.known_delete", undefined, { mark_id: String(m.id) });
    if (env.ok) { setAsking(false); announce(t("alert_known_removed")); onRemoved(); }
    else setError(env.error);
  });
  return (
    <li data-known={m.id}>
      <p>{t(m.fingerprint ? "alert_known_now_detection" : "alert_known_now_subject",
        { detector: m.detector_name, subject: m.subject_name, what: m.what ?? "" })}</p>
      <p className="hint">{t("alert_known_now_by", { reason: m.reason, who: m.created_by, at: formatTime(m.created_at, lang) })}</p>
      {error && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
      {asking ? <Confirm text={t("alert_known_remove_confirm")} action={t("lateral_known_remove")} busy={running}
                         role="known-remove-confirm" onConfirm={() => void remove()} onCancel={() => setAsking(false)} />
        : <button type="button" className="btn-quiet" data-role="known-remove" onClick={() => setAsking(true)}>{t("lateral_known_remove")}</button>}
    </li>
  );
}

/** Mark the detection behind a lateral alert known (spec §6.5.8): later alerts about it are recorded, not sent.
 * What covers it now is said above the form, and can be taken back from here. */
function MarkKnown({ d, onChanged }: { d: Detail; onChanged: () => Promise<void> }) {
  const [reason, setReason] = useState("");
  const [scope, setScope] = useState<"detection" | "subject">("detection");
  const [error, setError] = useState<ApiError | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [running, act] = useAct();  // a second press while the first is on its way sends nothing
  useUnsavedChanges(reason.trim() !== "");
  const describe = useId();
  const known = d.known;
  const said = known ? (scope === "detection" ? known.scope_detection : known.scope_subject) : "";
  const marks = known?.marks ?? [];
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const sent = reason;
    void act(async () => {
      const env = await call("alerts.mark_known", { scope, reason: sent }, { alert_id: String(d.id) });
      if (env.ok) {
        setError(null);
        setReason((now) => now === sent ? "" : now);
        setDone(said);
        announce(t("alert_known_marked_scope", { what: said }));
        await onChanged();
      } else { setError(env.error); setDone(null); }
    });
  };
  return (
    <form className="card stack" onSubmit={submit} data-role="mark-known" id="mark-known">
      <h2>{t("alert_known_title")}</h2>
      {marks.length > 0 && <div className="stack" data-role="known-now">
        <p><strong>{t("alert_known_now_title")}</strong></p>
        <ul className="stack">{marks.map((m) => <MarkNow key={m.id} m={m} onRemoved={() => void onChanged()} />)}</ul>
      </div>}
      {known && known.grouped_then && marks.length === 0 && <p className="notice" data-role="known-restored">{t("alert_known_restored")}</p>}
      <p className="hint">{t("alert_known_hint")}</p>
      <label className="block">
        {t("alert_known_reason_label")}
        <input name="known_reason" value={reason} maxLength={500} onChange={(e) => { setReason(e.target.value); setDone(null); }} />
      </label>
      <div role="radiogroup" aria-label={t("alert_known_scope_label")} aria-describedby={describe}>
        <label className="check">
          <input type="radio" name="known_scope" checked={scope === "detection"} onChange={() => { setScope("detection"); setDone(null); }} />
          {t("alert_known_scope_detection")}
        </label>
        <label className="check">
          <input type="radio" name="known_scope" checked={scope === "subject"} onChange={() => { setScope("subject"); setDone(null); }} />
          {t("alert_known_scope_subject")}
        </label>
      </div>
      {said && <p className="hint" id={describe} data-role="known-scope-said">{said}</p>}
      {error && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
      {done && <p className="form-ok" data-role="known-done">{t("alert_known_marked_scope", { what: done })}</p>}
      <div className="actions">
        <button type="submit" className="btn-primary" disabled={!reason.trim() || running} aria-busy={running || undefined}>{t("alert_known_mark")}</button>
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
  const [adding, act] = useAct();  // Add pressed twice adds once (and the server keeps one of the same words)
  useUnsavedChanges(note.trim() !== "");
  const location = useLocation();
  // the list this was opened from, with its filters, page and the alert picked: where "back" goes
  const from = (location.state as { from?: unknown } | null)?.from;
  const back = typeof from === "string" && from.startsWith("/") && !from.startsWith("//") ? from : "/";
  const followed = useRef(false);

  async function load() {
    const env = await call("alerts.get", undefined, { alert_id: id });
    if (env.ok && env.data) setD(env.data);
    else setError(env.error);
  }
  useEffect(() => { void load(); }, [id]);  // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {  // opened at the form (the side pane's "no more notifications"): it is drawn only now
    if (!d || followed.current || window.location.hash !== "#mark-known") return;
    followed.current = true;
    focusSoon("#mark-known input[name=known_reason]");
  }, [d]);

  function addNote(e: FormEvent) {
    e.preventDefault();
    const sent = note;
    void act(async () => {
      const env = await call("alerts.note_add", { body: sent }, { alert_id: id });
      if (env.ok && env.data) {
        setD(env.data);
        setNote((now) => now === sent ? "" : now);  // what was typed meanwhile is not the note just added
        setNoteError(null);
        announce(t("alert_note_added"));
      } else setNoteError(env.error);
    });
  }

  if (!d) {
    return (
      <section className="page">
        <div className="page-title"><h1>{t("alert_detail_title")}</h1><Purpose>{t("purpose_alert_detail")}</Purpose></div>
        {error ? <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>
          : <p className="muted" data-role="alert-loading">{t("loading")}</p>}
      </section>
    );
  }
  return (
    <section className="page stack" data-role="alert-detail">
      <p><Link to={back} data-role="alert-back">{t("alert_back")}</Link></p>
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
            <li key={`${x.about}|${x.channel}`} data-delivery={x.status} data-about={x.about}>
              <span className="badge" data-tone={DELIVERY_TONES[x.status]}>{deliveryText(x)}</span>
              {x.about === "recovery" && <span className="hint"> {t("alert_delivery_recovery")}</span>}
              {x.about === "pause" && <span className="hint"> {t("alert_delivery_pause")}</span>}
              {x.attempts > 0 && <span className="hint"> {t("delivery_attempts", { n: String(x.attempts) })}</span>}
              {x.last_error && <span className="hint" data-role="delivery-error"> {x.status === "sent" ? t("delivery_not_reached", { who: x.last_error }) : x.last_error}</span>}
            </li>
          ))}
        </ul>
      </div>
      {d.rule_type === "lateral" && !d.withdrawn && <MarkKnown d={d} onChanged={load} />}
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
          <button type="submit" className="btn-primary" disabled={!note.trim() || adding} aria-busy={adding || undefined}>{t("alert_note_add")}</button>
        </div>
      </form>
    </section>
  );
}

registerNav({ section: "watch", path: "/alerts/:id", labelKey: "alert_detail_title", order: 11, component: AlertDetail,
              hidden: true, under: "/" });
