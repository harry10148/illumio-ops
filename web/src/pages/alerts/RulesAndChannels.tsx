// Alert rules and notifications on one page (UI redesign spec §4.9, sample 10): the rules with their week's
// triggers, a rule test against a recent detection or event, and the notification channels.
import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";

import { type ApiError, call } from "../../api/client";
import type { Candidate, RuleTestResult } from "../../api/generated";
import { DataTable, PageHead, Panel, TabPanel, Tabs, Tag, shortTime } from "../../components/ui";
import { t } from "../../i18n";
import { announce } from "../../shell/announce";
import { registerNav } from "../../shell/nav";
import { useLatest } from "../../shell/requests";
import { confirmLeave } from "../../shell/unsaved";
import { Channels } from "../system/Channels";
import { CHANNEL_KEYS, word } from "./common";
import { Pauses } from "./Pauses";
import { RulesPage } from "./rules/RulesPage";

type Tab = "rules" | "channels";

function RuleTest() {
  const [cands, setCands] = useState<Candidate[] | null>(null);
  const [picked, setPicked] = useState("");
  const [result, setResult] = useState<RuleTestResult | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const begin = useLatest();

  useEffect(() => {
    void call("alert_rules.test_candidates").then((env) => {
      if (env.ok && env.data) setCands(env.data.items);
      else setError(env.error);
    });
  }, []);

  async function run(value: string) {
    const latest = begin();  // a record picked after this one: its answer, not this one's, goes under it
    setPicked(value);
    setResult(null);
    setError(null);
    if (!value) return;
    const [source, id] = value.split(":");
    const env = await call("alert_rules.test", { source: source as "detection" | "event", id: Number(id) });
    if (!latest()) return;
    if (env.ok && env.data) {
      setResult(env.data);
      setError(null);
      announce(t("rule_test_done", { n: String(env.data.items.filter((m) => m.would_alert).length), total: String(env.data.items.length) }));
    } else setError(env.error);
  }

  return (
    <Panel title={t("rule_test_title")} role="rule-test" meta={t("rule_test_meta")}>
      {cands && cands.length === 0 ? <p className="muted">{t("rule_test_no_candidates")}</p> : (
        <label className="block">
          {t("rule_test_pick")}
          <select name="rule_test_record" value={picked} onChange={(e) => void run(e.target.value)}>
            <option value="">{t("rule_test_choose")}</option>
            {(cands ?? []).map((c) => (
              <option key={`${c.source}:${c.record_id}`} value={`${c.source}:${c.record_id}`}>
                {shortTime(c.at)} · {c.source === "detection" ? t("rule_test_detection") : t("rule_test_event")} · {c.title}
              </option>
            ))}
          </select>
        </label>
      )}
      {error && <p className="form-error" role="alert">{t(error.message_key, error.params)}</p>}
      {result && (
        <DataTable
          rows={result.items}
          rowKey={(m) => m.rule_id}
          empty={t("rule_test_no_rules")}
          columns={[
            { key: "rule", label: t("rules_col_name"), render: (m) => m.rule_name },
            { key: "verdict", label: t("rule_test_col_verdict"), render: (m) => (
              <span data-role="verdict" data-alert={m.would_alert}>
                <Tag tone={m.would_alert ? "high" : "muted"}>{m.would_alert ? t("rule_test_alerts") : t("rule_test_no_alert")}</Tag>
                {m.reason_key && <span className="hint"> {t(m.reason_key, m.params)}</span>}
              </span>
            ) },
            { key: "channels", label: t("rule_test_col_channels"), render: (m) => (
              m.channels.length ? m.channels.map((c) => word(CHANNEL_KEYS, c)).join("、") : "—"
            ) },
          ]}
        />
      )}
    </Panel>
  );
}

export function RulesAndChannels() {
  const [params, setParams] = useSearchParams();
  const tab: Tab = params.get("tab") === "channels" ? "channels" : "rules";
  const pick = (next: Tab) => {
    if (next === tab || !confirmLeave()) return;
    setParams(next === "rules" ? {} : { tab: next }, { replace: true });
  };
  return (
    <section className="page" data-role="rules-and-channels">
      <PageHead title={t("nav_alert_rules")} purpose={t("purpose_alert_rules")} />
      <Tabs id="alert-rules" value={tab} label={t("nav_alert_rules")} onChange={pick}
            items={[{ value: "rules", label: t("rules_tab_rules"), attrs: { "data-tab": "rules" } },
                    { value: "channels", label: t("rules_tab_channels"), attrs: { "data-tab": "channels" } }]} />
      <TabPanel id="alert-rules" value={tab}>
        {tab === "rules" ? (
          <div className="stack">
            <RulesPage embedded />
            <RuleTest />
          </div>
        ) : <div className="stack"><Pauses /><Channels embedded /></div>}
      </TabPanel>
    </section>
  );
}

registerNav({ section: "watch", path: "/alert-rules", labelKey: "nav_alert_rules", order: 20, component: RulesAndChannels });
