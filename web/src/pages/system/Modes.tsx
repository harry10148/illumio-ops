// System › Modes and data sources, top half (UI redesign spec §4.10, sample 11): the two modes side by side with
// what each does and needs, the current one marked; then how far collection has read and what it takes on disk.
import { Fragment, useEffect, useState } from "react";

import { type ApiError, call } from "../../api/client";
import type { DataStatus } from "../../api/generated";
import { formatTime } from "../../components/ProbeResults";
import { Disclosure, Reason, Tag } from "../../components/ui";
import { t, useLang } from "../../i18n";

export const SOURCE_KEYS: Record<string, string> = {
  traffic: "source_traffic",
  events: "source_events",
  inventory: "source_inventory",
  ransomware: "source_ransomware",
  backfill: "source_backfill",
};

export const GAP_KIND_KEYS: Record<string, string> = { truncated: "gap_kind_truncated", failed: "gap_kind_failed" };

const DISK_KEYS: Record<string, string> = {
  flows: "modes_disk_flows", archive: "modes_disk_archive", app: "modes_disk_app", reports: "modes_disk_reports",
};

function size(bytes: number): string {
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
  if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
  return `${Math.round(bytes / 1024)} KB`;
}

function ModeCard({ mode, current }: { mode: "basic" | "advanced"; current: boolean }) {
  const basic = mode === "basic";
  return (
    <div className="mode-card" data-mode={mode} data-current={current || undefined}>
      <div className="row">
        <Tag tone={basic ? "muted" : "adv"}>{basic ? `● ${t("mode_basic")}` : `◆ ${t("mode_advanced")}`}</Tag>
        {current && <Tag tone="accum">{t("modes_current")}</Tag>}
      </div>
      <p>{t(basic ? "modes_basic_does" : "modes_advanced_does")}</p>
      <p className="hint">{t(basic ? "modes_basic_needs" : "modes_advanced_needs")}</p>
    </div>
  );
}

/** How far collection has read and what it takes on disk; read again when `stamp` changes (what the collection did). */
export function useDataStatus(stamp: string): { data: DataStatus | null; error: ApiError | null; reload: () => void } {
  const [data, setData] = useState<DataStatus | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [again, setAgain] = useState(0);
  useEffect(() => {
    let live = true;  // an answer to an earlier stamp that comes back last is not shown over the newer one
    void call("system.collection.data").then((env) => {
      if (!live) return;
      if (env.ok && env.data) { setData(env.data); setError(null); }
      else { setData(null); setError(env.error); }  // what was read before may be another PCE's: not shown as now
    });
    return () => { live = false; };
  }, [stamp, again]);
  return { data, error, reload: () => setAgain((n) => n + 1) };
}

export function ModeCards({ data }: { data: DataStatus }) {
  return (
    <div className="mode-cards" data-role="modes">
      <ModeCard mode="basic" current={data.mode === "basic"} />
      <ModeCard mode="advanced" current={data.mode === "advanced"} />
    </div>
  );
}

export function DataFacts({ data: d }: { data: DataStatus }) {
  const lang = useLang();
  const basicWhy = t("modes_basic_no_traffic");
  return (
    <dl className="kv-list">
      <dt>{t("modes_events_latest")}</dt>
      <dd className="num">{d.events_latest ? formatTime(d.events_latest, lang) : <Reason text={t("shell_collection_not_started")} />}</dd>
      <dt>{t("modes_flows_latest")}</dt>
      <dd className="num">{d.flows_latest ? formatTime(d.flows_latest, lang)
        : <Reason text={d.mode === "basic" ? basicWhy : t("shell_collection_not_started")} />}</dd>
      <dt>{t("modes_baseline")}</dt>
      <dd>{d.baseline_days === null ? <Reason text={basicWhy} />
        : t("modes_baseline_days", { have: String(d.baseline_days), want: String(d.baseline_target_days) })}</dd>
      <dt>{t("modes_live_hours")}</dt>
      <dd>{d.live_hours_days === null ? <Reason text={basicWhy} />
        : t("modes_live_hours_days", { n: String(d.live_hours_days) })}</dd>
    </dl>
  );
}

/** Every gap still kept, beside the last day's. */
export function AllGaps({ data: d }: { data: DataStatus }) {
  const lang = useLang();
  if (d.gaps.length === 0) return null;
  return (
    <Disclosure role="all-gaps" summary={t("modes_gaps_all", { n: String(d.gaps.length) })}>
      <ul className="plain-list">
        {d.gaps.map((g, i) => <li key={i}>{t("gap_line", { source: t(SOURCE_KEYS[g.source] ?? g.source), kind: t(GAP_KIND_KEYS[g.kind] ?? g.kind),
          start: formatTime(g.start, lang), end: formatTime(g.end, lang) })}</li>)}
      </ul>
    </Disclosure>
  );
}

export function DiskParts({ data: d }: { data: DataStatus }) {
  return (
    <>
      {d.disk.map((p) => (
        <Fragment key={p.name}><dt>{t(DISK_KEYS[p.name] ?? p.name)}</dt><dd className="num" data-disk={p.name}>{size(p.bytes)}</dd></Fragment>
      ))}
    </>
  );
}
