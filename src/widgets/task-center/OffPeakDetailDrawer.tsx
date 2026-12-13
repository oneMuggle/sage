// src/widgets/task-center/OffPeakDetailDrawer.tsx
//
// 批次 2E: 闲时任务详情抽屉。
// 数据源为 unifiedTaskStore.offPeakTasks（全量列表缓存，含列表端点会截断的
// prompt 等字段）；任务从刷新列表消失时按"不存在或已过期"兜底展示。

import { X } from 'lucide-react';
import { useState } from 'react';

import { useTaskCenterStore } from '../../features/task-center/taskCenterStore';
import { useUnifiedTaskStore } from '../../features/task-center/unifiedTaskStore';
import { offPeakApi } from '../../shared/api/offPeakApi';
import { useI18n } from '../../shared/lib/i18n';

interface OffPeakDetailDrawerProps {
  taskId: string;
}

function formatTime(value: string | null | undefined, locale: string): string {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString(locale === 'en' ? 'en-US' : 'zh-CN');
}

export function OffPeakDetailDrawer({ taskId }: OffPeakDetailDrawerProps) {
  const { t, locale } = useI18n();
  const closeOffPeakDetail = useTaskCenterStore((s) => s.closeOffPeakDetail);
  const task = useUnifiedTaskStore((s) => s.offPeakTasks.find((item) => item.task_id === taskId));
  const refreshOffPeak = useUnifiedTaskStore((s) => s.refreshOffPeak);
  const [cancelling, setCancelling] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const cancellable = task?.status === 'queued' || task?.status === 'running';

  const handleCancel = async (): Promise<void> => {
    if (cancelling) return;
    setCancelling(true);
    setError(null);
    try {
      await offPeakApi.cancel(taskId);
      void refreshOffPeak();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setCancelling(false);
    }
  };

  const rows: Array<{ label: string; value: string }> = task
    ? [
        { label: t('taskCenter.offPeakDrawer.status'), value: task.status },
        { label: t('taskCenter.offPeakDrawer.session'), value: task.session_id },
        { label: t('taskCenter.offPeakDrawer.idleLevel'), value: task.idle_level_required },
        {
          label: t('taskCenter.offPeakDrawer.retry'),
          value: `${task.retry_count}/${task.max_retries}`,
        },
        {
          label: t('taskCenter.offPeakDrawer.createdAt'),
          value: formatTime(task.created_at, locale),
        },
        {
          label: t('taskCenter.offPeakDrawer.startedAt'),
          value: formatTime(task.started_at, locale),
        },
        {
          label: t('taskCenter.offPeakDrawer.completedAt'),
          value: formatTime(task.completed_at, locale),
        },
      ]
    : [];

  if (task?.wait_reason) {
    rows.splice(4, 0, { label: t('taskCenter.offPeakDrawer.waitReason'), value: task.wait_reason });
  }
  if (task?.queue_position != null) {
    rows.splice(5, 0, {
      label: t('taskCenter.offPeakDrawer.queuePosition'),
      value: String(task.queue_position),
    });
  }
  if (task?.next_eligible_at) {
    rows.push({
      label: t('taskCenter.offPeakDrawer.nextEligibleAt'),
      value: formatTime(task.next_eligible_at, locale),
    });
  }
  if (task?.next_retry_at) {
    rows.push({
      label: t('taskCenter.offPeakDrawer.nextRetryAt'),
      value: formatTime(task.next_retry_at, locale),
    });
  }

  return (
    <div className="fixed inset-0 z-50 flex justify-end" data-testid="off-peak-detail-drawer">
      <button
        type="button"
        aria-label={t('taskCenter.offPeakDrawer.close')}
        className="absolute inset-0 bg-overlay"
        onClick={closeOffPeakDetail}
      />
      <section className="relative flex h-full w-[520px] max-w-[90vw] flex-col border-l border-border bg-surface shadow-xl">
        <header className="flex items-center gap-2 border-b border-border px-3 py-2">
          <span className="flex-1 truncate text-xs font-medium" title={task?.title ?? taskId}>
            {t('taskCenter.offPeakDrawer.title')} · {task?.title ?? taskId}
          </span>
          <button
            type="button"
            onClick={closeOffPeakDetail}
            data-testid="off-peak-detail-close"
            className="rounded p-1 hover:bg-bg-hover"
            aria-label={t('taskCenter.offPeakDrawer.close')}
          >
            <X className="h-4 w-4" aria-hidden />
          </button>
        </header>
        <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-3">
          {!task ? (
            <p className="text-xs text-text-secondary" data-testid="off-peak-detail-missing">
              {t('taskCenter.offPeakDrawer.notFound')}
            </p>
          ) : (
            <>
              <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
                {rows.map((row) => (
                  <div key={row.label} className="contents">
                    <dt className="text-text-secondary">{row.label}</dt>
                    <dd className="truncate text-text" title={row.value}>
                      {row.value}
                    </dd>
                  </div>
                ))}
              </dl>
              <div>
                <h4 className="mb-1 text-xs font-medium text-text-secondary">
                  {t('taskCenter.offPeakDrawer.prompt')}
                </h4>
                <pre className="whitespace-pre-wrap break-all rounded bg-muted/10 p-2 font-mono text-xs text-text">
                  {task.prompt || '—'}
                </pre>
              </div>
              {task.error && (
                <div>
                  <h4 className="mb-1 text-xs font-medium text-text-secondary">
                    {t('taskCenter.offPeakDrawer.error')}
                  </h4>
                  <p className="text-xs text-error" role="alert">
                    {task.error}
                  </p>
                </div>
              )}
              {task.failure_kind && (
                <div>
                  <h4 className="mb-1 text-xs font-medium text-text-secondary">
                    {t('taskCenter.offPeakDrawer.failureKind')}
                  </h4>
                  <p className="text-xs text-warning" data-testid="off-peak-failure-kind">
                    {t(`taskCenter.offPeakDrawer.failureKind.${task.failure_kind}`)}
                  </p>
                </div>
              )}
            </>
          )}
          {error && (
            <p className="text-xs text-error" role="alert">
              {error}
            </p>
          )}
        </div>
        {cancellable && (
          <footer className="border-t border-border px-3 py-2">
            <button
              type="button"
              disabled={cancelling}
              onClick={() => void handleCancel()}
              data-testid="off-peak-detail-cancel"
              className="rounded bg-error/10 px-2 py-1 text-xs text-error disabled:opacity-50"
            >
              {cancelling
                ? t('taskCenter.offPeakDrawer.cancelling')
                : t('taskCenter.offPeakDrawer.cancel')}
            </button>
          </footer>
        )}
      </section>
    </div>
  );
}
