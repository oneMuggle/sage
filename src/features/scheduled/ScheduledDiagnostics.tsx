import { Activity, ChevronDown, RefreshCw } from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';

import {
  scheduledClient,
  type ScheduledDoctorSnapshot,
  type ScheduledLeaderSnapshot,
  type ScheduledOccurrence,
  type ScheduledRunRecord,
} from '../../shared/api/scheduledClient';
import { tasksHealthApi, type TasksHealthSnapshot } from '../../shared/api/tasksHealthApi';
import { useI18n } from '../../shared/lib/i18n';

function formatTime(value: number | string | null | undefined, locale: string): string {
  if (value === null || value === undefined || value === '') return '—';
  const date = typeof value === 'number' ? new Date(value) : new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString(locale === 'en' ? 'en-US' : 'zh-CN');
}

export function ScheduledDiagnostics() {
  const { t, locale } = useI18n();
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [doctor, setDoctor] = useState<ScheduledDoctorSnapshot | null>(null);
  const [leader, setLeader] = useState<ScheduledLeaderSnapshot | null>(null);
  const [runs, setRuns] = useState<ScheduledRunRecord[]>([]);
  const [occurrences, setOccurrences] = useState<ScheduledOccurrence[]>([]);
  const [health, setHealth] = useState<TasksHealthSnapshot | null>(null);
  const loadedRef = useRef(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [snapshot, runResult, occurrenceResult, leaderSnapshot, healthSnapshot] =
        await Promise.all([
          scheduledClient.doctor(),
          scheduledClient.runs({ limit: 20, task_kind: 'scheduled' }),
          scheduledClient.occurrences({ limit: 20 }),
          scheduledClient.leader(),
          // 批次 2E X3: 聚合健康视图按域降级 —— 请求失败不拖垮整个诊断面板
          tasksHealthApi.get().catch(() => null),
        ]);
      setDoctor(snapshot);
      setLeader(leaderSnapshot);
      setRuns(Array.isArray(runResult?.runs) ? runResult.runs : []);
      setOccurrences(
        Array.isArray(occurrenceResult?.occurrences) ? occurrenceResult.occurrences : [],
      );
      setHealth(healthSnapshot);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (open && !loadedRef.current) {
      loadedRef.current = true;
      void load();
    }
  }, [open, load]);

  const handleRefresh = () => {
    void load();
  };

  const summaryChips: Array<{ label: string; value: string }> = [];
  if (doctor) {
    summaryChips.push(
      {
        label: t('scheduled.diagnostics.scheduler'),
        value: doctor.scheduler_started
          ? t('scheduled.diagnostics.started')
          : t('scheduled.diagnostics.stopped'),
      },
      {
        label: t('scheduled.diagnostics.executor'),
        value: doctor.executor_injected
          ? t('scheduled.diagnostics.injected')
          : t('scheduled.diagnostics.missing'),
      },
      {
        label: t('scheduled.diagnostics.tasks'),
        value: `${doctor.enabled_tasks}/${doctor.total_tasks}`,
      },
      {
        label: t('scheduled.diagnostics.jobs'),
        value: String(doctor.apscheduler_jobs ?? 0),
      },
      {
        label: t('scheduled.diagnostics.failures'),
        value: String(
          Object.values(doctor.consecutive_failures_snapshot ?? {}).reduce(
            (sum, count) => sum + (Number(count) || 0),
            0,
          ),
        ),
      },
      {
        label: 'Leader',
        value: leader?.lease
          ? `${leader.lease.is_holder ? 'this instance' : leader.lease.holder_id}${
              leader.lease.is_expired ? ' · expired' : ''
            }`
          : 'none',
      },
      {
        label: t('scheduled.diagnostics.claim_failures'),
        value: String((doctor.claim_failures ?? []).length),
      },
      {
        label: t('scheduled.diagnostics.outbox_pending'),
        value: String(doctor.outbox_pending ?? 0),
      },
      {
        label: t('scheduled.diagnostics.ledger_orphans'),
        value: String(doctor.ledger_orphan_running_count ?? 0),
      },
      {
        label: t('scheduled.diagnostics.incidents'),
        value: String((doctor.incidents ?? []).filter((item) => item.state !== 'resolved').length),
      },
    );
  }

  const occurrenceCounts = Object.entries(doctor?.occurrence_status_counts ?? {}).filter(
    ([, count]) => Number(count) > 0,
  );

  const healthChips: Array<{ label: string; value: string }> = [];
  if (health) {
    const jobs = health.jobs;
    healthChips.push({
      label: t('scheduled.health.jobs'),
      value: jobs.available
        ? `${jobs.running} ${t('scheduled.health.running')} · ${jobs.stalled} ${t(
            'scheduled.health.stalled',
          )} · ${jobs.lost} ${t('scheduled.health.lost')}`
        : t('scheduled.health.unavailable'),
    });
    const offPeak = health.off_peak;
    healthChips.push({
      label: t('scheduled.health.offPeak'),
      value: offPeak.available
        ? `${offPeak.running} ${t('scheduled.health.running')} · ${offPeak.queued} ${t(
            'scheduled.health.queued',
          )}`
        : t('scheduled.health.unavailable'),
    });
    const goals = health.goals;
    healthChips.push({
      label: t('scheduled.health.goals'),
      value: goals.available
        ? `${goals.active.length} ${t('scheduled.health.active')}`
        : t('scheduled.health.unavailable'),
    });
    const scheduled = health.scheduled;
    healthChips.push({
      label: t('scheduled.health.scheduled'),
      value: scheduled.available
        ? `${scheduled.missed} ${t('scheduled.health.missed')} · ${scheduled.expired} ${t(
            'scheduled.health.expired',
          )}${scheduled.leader?.is_holder ? ` · ${t('scheduled.health.leader')}` : ''}`
        : t('scheduled.health.unavailable'),
    });
    healthChips.push({
      label: t('scheduled.health.notifications'),
      value: health.notifications.available
        ? String(health.notifications.pending_total)
        : t('scheduled.health.unavailable'),
    });
  }

  const misfires = (doctor?.misfire_log ?? []).slice(0, 5);
  const nextFires = (doctor?.next_fires ?? []).slice(0, 5);
  const incidents = (doctor?.incidents ?? [])
    .filter((item) => item.state !== 'resolved')
    .slice(0, 5);

  return (
    <section
      className="border border-border rounded-radius-md bg-surface"
      data-testid="scheduled-diagnostics"
    >
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
        data-testid="scheduled-diagnostics-toggle"
        className="w-full flex items-center justify-between gap-2 px-3 py-2 text-ui-sm text-text"
      >
        <span className="flex items-center gap-1.5">
          <Activity className="w-3.5 h-3.5 text-text-secondary" />
          <span>{t('scheduled.diagnostics.title')}</span>
        </span>
        <span className="flex items-center gap-2 text-ui-xs text-text-secondary">
          <span>
            {open ? t('scheduled.diagnostics.collapse') : t('scheduled.diagnostics.expand')}
          </span>
          <ChevronDown className={`w-3.5 h-3.5 transition-transform ${open ? 'rotate-180' : ''}`} />
        </span>
      </button>

      {open && (
        <div
          className="border-t border-border px-3 py-3 flex flex-col gap-3"
          data-testid="scheduled-diagnostics-panel"
        >
          <div className="flex items-center justify-between">
            <span className="text-ui-xs text-text-secondary">
              /api/v1/scheduled/doctor · runs · occurrences
            </span>
            <button
              type="button"
              onClick={handleRefresh}
              disabled={loading}
              data-testid="scheduled-diagnostics-refresh"
              className="flex items-center gap-1 text-ui-xs text-text-secondary hover:text-text disabled:opacity-50"
            >
              <RefreshCw className={`w-3 h-3 ${loading ? 'animate-spin' : ''}`} />
              <span>{t('scheduled.diagnostics.refresh')}</span>
            </button>
          </div>

          {loading && !doctor ? (
            <p className="text-ui-xs text-text-secondary" role="status">
              {t('scheduled.diagnostics.loading')}
            </p>
          ) : error ? (
            <p className="text-ui-xs text-error" role="alert">
              {t('scheduled.diagnostics.error')}: {error}
            </p>
          ) : doctor ? (
            <>
              <div className="flex flex-wrap gap-1.5">
                {summaryChips.map((chip) => (
                  <span
                    key={chip.label}
                    className="text-ui-xs px-2 py-1 rounded bg-muted/15 text-text-secondary"
                  >
                    {chip.label}: <span className="text-text">{chip.value}</span>
                  </span>
                ))}
                {occurrenceCounts.map(([status, count]) => (
                  <span
                    key={`occ-${status}`}
                    className="text-ui-xs px-2 py-1 rounded bg-primary/10 text-primary"
                  >
                    {status}: {count}
                  </span>
                ))}
              </div>

              {health && (
                <div className="flex flex-col gap-2" data-testid="tasks-health-section">
                  <div className="flex items-center justify-between">
                    <h4 className="text-ui-xs font-medium text-text-secondary">
                      {t('scheduled.health.title')}
                    </h4>
                    <span className="text-ui-xs text-text-secondary">
                      {t('scheduled.health.generatedAt')}: {formatTime(health.generated_at, locale)}
                    </span>
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {healthChips.map((chip) => (
                      <span
                        key={chip.label}
                        className="text-ui-xs px-2 py-1 rounded bg-muted/15 text-text-secondary"
                      >
                        {chip.label}: <span className="text-text">{chip.value}</span>
                      </span>
                    ))}
                  </div>
                  {health.jobs.available && health.jobs.stalled_jobs.length > 0 && (
                    <DiagnosticsTable
                      title={t('scheduled.health.stalledJobs')}
                      headers={[
                        t('scheduled.health.job'),
                        t('scheduled.health.progressAge'),
                        t('scheduled.health.reason'),
                      ]}
                      rows={health.jobs.stalled_jobs.map((job) => [
                        job.label,
                        job.progress_age_s != null ? `${job.progress_age_s}s` : '',
                        job.stall_reason ?? '',
                      ])}
                      empty={t('scheduled.diagnostics.empty')}
                    />
                  )}
                  {health.goals.available && health.goals.active.length > 0 && (
                    <DiagnosticsTable
                      title={t('scheduled.health.activeGoals')}
                      headers={[
                        t('scheduled.health.goal'),
                        t('scheduled.diagnostics.status'),
                        t('scheduled.health.round'),
                      ]}
                      rows={health.goals.active.map((goal) => [
                        goal.name,
                        goal.status,
                        String(goal.current_round),
                      ])}
                      empty={t('scheduled.diagnostics.empty')}
                    />
                  )}
                </div>
              )}

              <div className="grid gap-3 md:grid-cols-2">
                <div>
                  <h4 className="text-ui-xs font-medium text-text-secondary mb-1">
                    {t('scheduled.diagnostics.next_fires')}
                  </h4>
                  {nextFires.length === 0 ? (
                    <p className="text-ui-xs text-muted">{t('scheduled.diagnostics.empty')}</p>
                  ) : (
                    <ul className="flex flex-col gap-0.5">
                      {nextFires.map((fire) => (
                        <li key={fire.task_id} className="text-ui-xs text-text-secondary truncate">
                          {fire.task_name} · {formatTime(fire.next_run, locale)}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
                <div>
                  <h4 className="text-ui-xs font-medium text-text-secondary mb-1">
                    {t('scheduled.diagnostics.misfires')}
                  </h4>
                  {misfires.length === 0 ? (
                    <p className="text-ui-xs text-muted">{t('scheduled.diagnostics.empty')}</p>
                  ) : (
                    <ul className="flex flex-col gap-0.5">
                      {misfires.map((entry, index) => (
                        <li
                          key={`${entry.task_id}-${index}`}
                          className="text-ui-xs text-text-secondary truncate"
                        >
                          {entry.task_name ?? entry.task_id} · {entry.action} · {entry.overdue_ms}ms
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              </div>

              <DiagnosticsTable
                title={t('scheduled.diagnostics.incidents')}
                headers={[t('scheduled.diagnostics.status'), 'count', 'last_seen_at', 'signature']}
                rows={incidents.map((incident) => [
                  incident.state,
                  String(incident.count),
                  formatTime(incident.last_seen_at, locale),
                  incident.signature,
                ])}
                empty={t('scheduled.diagnostics.empty')}
              />

              <DiagnosticsTable
                title={t('scheduled.diagnostics.occurrences')}
                headers={[
                  t('scheduled.diagnostics.status'),
                  t('scheduled.diagnostics.attempt'),
                  t('scheduled.diagnostics.scheduled_at'),
                  t('scheduled.diagnostics.finished_at'),
                  t('scheduled.diagnostics.error_detail'),
                ]}
                rows={occurrences
                  .slice(0, 10)
                  .map((occurrence) => [
                    occurrence.status,
                    String(occurrence.attempt),
                    formatTime(occurrence.scheduled_at, locale),
                    formatTime(occurrence.finished_at, locale),
                    occurrence.error ?? '',
                  ])}
                empty={t('scheduled.diagnostics.empty')}
              />

              <DiagnosticsTable
                title={t('scheduled.diagnostics.runs')}
                headers={[
                  'kind',
                  t('scheduled.diagnostics.status'),
                  'started_at',
                  t('scheduled.diagnostics.duration'),
                  t('scheduled.diagnostics.error_detail'),
                ]}
                rows={runs
                  .slice(0, 10)
                  .map((run) => [
                    `${run.task_kind}/${run.task_name}`,
                    run.state,
                    formatTime(run.started_at, locale),
                    run.seconds_used != null ? `${run.seconds_used}s` : '',
                    run.error ?? '',
                  ])}
                empty={t('scheduled.diagnostics.empty')}
              />
            </>
          ) : (
            <p className="text-ui-xs text-muted">{t('scheduled.diagnostics.empty')}</p>
          )}
        </div>
      )}
    </section>
  );
}

function DiagnosticsTable({
  title,
  headers,
  rows,
  empty,
}: {
  title: string;
  headers: string[];
  rows: string[][];
  empty: string;
}) {
  return (
    <div>
      <h4 className="text-ui-xs font-medium text-text-secondary mb-1">{title}</h4>
      {rows.length === 0 ? (
        <p className="text-ui-xs text-muted">{empty}</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-ui-xs">
            <thead>
              <tr className="text-left text-text-secondary">
                {headers.map((header) => (
                  <th key={header} className="py-0.5 pr-3 font-normal">
                    {header}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, index) => (
                <tr key={index} className="text-text">
                  {row.map((cell, cellIndex) => (
                    <td key={cellIndex} className="py-0.5 pr-3 truncate max-w-[16rem]">
                      {cell}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
