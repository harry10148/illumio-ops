import { useCallback, useEffect, useState } from "react";

import { type ApiError, call } from "../../api/client";
import type { JobView } from "../../api/generated";
import { formatTimeSeconds } from "../../time";
import { Purpose } from "../../components/ui";
import { t } from "../../i18n";
import { registerNav } from "../../shell/nav";
import { useLatest } from "../../shell/requests";

const JOB_LABEL_KEYS: Record<string, string> = {
  pce_probe: "job_name_pce_probe",
  tls_renew_check: "job_name_tls_renew_check",
  certificates_check: "job_name_certificates_check",
  collect_traffic: "job_name_collect_traffic",
  collect_events: "job_name_collect_events",
  collect_inventory: "job_name_collect_inventory",
  collect_backfill: "job_name_collect_backfill",
  collect_backfill_manual: "job_name_collect_backfill_manual",
  collect_archive: "job_name_collect_archive",
  collect_retention: "job_name_collect_retention",
  flows_checkpoint: "job_name_flows_checkpoint",
  analysis_hourly: "job_name_analysis_hourly",
  alerts_system: "job_name_alerts_system",
  alerts_retention: "job_name_alerts_retention",
  alerts_dispatch: "job_name_alerts_dispatch",
  reports_run: "job_name_reports_run",
  reports_run_pce: "job_name_reports_run_pce",
  reports_retention: "job_name_reports_retention",
  siem_dispatch: "job_name_siem_dispatch",
  rule_schedules_tick: "job_name_rule_schedules_tick",
};

function every(seconds: number | null): string {
  if (!seconds) return "";
  if (seconds % 3600 === 0) return t("jobs_every_hours", { n: String(seconds / 3600) });
  if (seconds % 60 !== 0) return t("jobs_every_seconds", { n: String(seconds) });
  return t("jobs_every_minutes", { n: String(seconds / 60) });
}

function result(job: JobView): { tone: string; text: string } {
  const running = job.last_started_at && (!job.last_finished_at || job.last_started_at > job.last_finished_at);
  if (running) return { tone: "info", text: t("job_result_running") };
  if (job.last_ok === null) return { tone: "neutral", text: t("job_never_run") };
  return job.last_ok ? { tone: "ok", text: t("job_result_ok") } : { tone: "crit", text: t("job_result_failed") };
}

/** How often the page reads the jobs again by itself (review B32): a job running now is seen to finish. */
const REFRESH_MS = 30_000;

export function Jobs() {
  const [jobs, setJobs] = useState<JobView[] | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [readAt, setReadAt] = useState<string | null>(null);
  const latest = useLatest();

  const load = useCallback(() => {
    const mine = latest();
    void call("system.jobs.list").then((env) => {
      if (!mine()) return;
      if (env.ok && env.data) { setJobs(env.data.jobs); setError(null); setReadAt(new Date().toISOString()); }
      else setError(env.error);
    });
  }, [latest]);

  useEffect(() => {
    load();
    const timer = window.setInterval(() => { if (document.visibilityState === "visible") load(); }, REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [load]);

  return (
    <section className="page">
      <div className="page-title"><h1>{t("nav_system_jobs")}</h1><Purpose>{t("purpose_system_jobs")}</Purpose></div>
      {error && (
        <p className="form-error" role="alert" data-role="jobs-unread">
          {readAt ? t("jobs_unread_since", { why: t(error.message_key, error.params), at: formatTimeSeconds(readAt) }) : t(error.message_key, error.params)}{" "}
          <button type="button" className="btn-quiet inline-action" onClick={load}>{t("btn_try_again")}</button>
        </p>
      )}
      {!jobs && !error && <p className="muted">{t("loading")}</p>}
      {readAt && !error && (
        <p className="hint" data-role="jobs-read-at">
          {t("jobs_read_at", { at: formatTimeSeconds(readAt) })}{" "}
          <button type="button" className="btn-quiet inline-action" onClick={load}>{t("jobs_read_now")}</button>
        </p>
      )}
      {jobs && (
        <div className="card table-wrap">
          <table className="table" data-narrow="cards">
            <thead>
              <tr>
                <th>{t("jobs_col_job")}</th>
                <th>{t("jobs_col_schedule")}</th>
                <th>{t("jobs_col_last_run")}</th>
                <th>{t("jobs_col_result")}</th>
                <th>{t("jobs_col_failures")}</th>
              </tr>
            </thead>
            <tbody>
              {jobs.map((job) => {
                const r = result(job);
                const labelKey = JOB_LABEL_KEYS[job.job_id];
                return (
                  <tr key={job.job_id} data-job={job.job_id}>
                    <td data-label={t("jobs_col_job")}>{labelKey ? t(labelKey) : job.job_id}</td>
                    <td data-label={t("jobs_col_schedule")}>{every(job.interval_seconds)}</td>
                    <td data-label={t("jobs_col_last_run")}>{job.last_started_at ? formatTimeSeconds(job.last_started_at) : t("job_never_run")}</td>
                    <td data-label={t("jobs_col_result")}>
                      <span className="badge" data-tone={r.tone}>{r.text}</span>
                      {job.last_ok === false && job.last_error && <div className="hint wrap">{job.last_error}</div>}
                    </td>
                    <td data-role="job-failures" data-label={t("jobs_col_failures")}>
                      {job.runs === 0 ? "—" : job.failures === 0 ? t("jobs_never_failed") : job.last_failed_at ? formatTimeSeconds(job.last_failed_at) : t("jobs_failed_unknown")}
                      {job.last_ok !== false && job.last_failure && <div className="hint wrap">{job.last_failure}</div>}
                      {job.failures > 0 && <div className="hint">{t("jobs_failures_of_runs", { failures: String(job.failures), runs: String(job.runs) })}</div>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

registerNav({ section: "system", path: "/system/jobs", labelKey: "nav_system_jobs", order: 40, state: true, component: Jobs });
