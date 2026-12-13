// src/widgets/task-center/JobOutputDrawer.tsx
//
// 批次 2E: 后台作业输出抽屉。
// 初始不传 offset 拉内存环尾部（lines=300）；若返回 next_offset > 0 说明
// 后端有输出文件游标 → 转入 offset 增量追加模式；next_offset = 0 说明是
// 纯内存作业 → 保持 tail 模式（每轮替换内容，避免重复追加）。
// 轮询按作业状态终态停止 —— 注意 no-offset 响应的 eof:true 只是"尾部模式"
// 标志，不代表作业结束。

import { X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';

import { useTaskCenterStore } from '../../features/task-center/taskCenterStore';
import { useUnifiedTaskStore } from '../../features/task-center/unifiedTaskStore';
import { jobsApi, type JobStatus } from '../../shared/api/jobsApi';
import { useI18n } from '../../shared/lib/i18n';

const POLL_INTERVAL_MS = 2000;
const INITIAL_LINES = 300;

const TERMINAL_JOB_STATUSES: ReadonlySet<JobStatus> = new Set([
  'completed',
  'failed',
  'killed',
  'lost',
]);

interface JobOutputDrawerProps {
  jobId: string;
}

interface OutputCursor {
  mode: 'offset' | 'tail';
  nextOffset: number;
}

export function JobOutputDrawer({ jobId }: JobOutputDrawerProps) {
  const { t } = useI18n();
  const closeJobOutput = useTaskCenterStore((s) => s.closeJobOutput);
  const job = useUnifiedTaskStore((s) => s.jobs.find((item) => item.job_id === jobId));
  const refreshJobs = useUnifiedTaskStore((s) => s.refreshJobs);

  const [lines, setLines] = useState<string[]>([]);
  const [status, setStatus] = useState<JobStatus | null>(job?.status ?? null);
  const [lossy, setLossy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [cancelling, setCancelling] = useState(false);
  const cursorRef = useRef<OutputCursor>({ mode: 'tail', nextOffset: 0 });

  useEffect(() => {
    let disposed = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const tick = async (): Promise<void> => {
      const cursor = cursorRef.current;
      try {
        const chunk =
          cursor.mode === 'offset'
            ? await jobsApi.output(jobId, { offset: cursor.nextOffset })
            : await jobsApi.output(jobId, { lines: INITIAL_LINES });
        if (disposed) return;
        setStatus(chunk.status);
        setError(null);
        if (cursor.mode === 'offset') {
          if (chunk.lines.length > 0) {
            setLines((prev) => [...prev, ...chunk.lines]);
          }
          cursorRef.current = { mode: 'offset', nextOffset: chunk.next_offset };
        } else {
          setLines(chunk.lines);
          if (chunk.next_offset > 0) {
            // 有输出文件游标 → 后续走增量追加
            cursorRef.current = { mode: 'offset', nextOffset: chunk.next_offset };
          }
        }
        if (chunk.lossy) setLossy(true);
        setLoading(false);
        if (TERMINAL_JOB_STATUSES.has(chunk.status)) return;
      } catch (err: unknown) {
        if (disposed) return;
        // 瞬时失败不清空已展示内容，下一轮重试
        setError(err instanceof Error ? err.message : String(err));
        setLoading(false);
      }
      timer = setTimeout(() => void tick(), POLL_INTERVAL_MS);
    };

    void tick();
    return () => {
      disposed = true;
      if (timer) clearTimeout(timer);
    };
  }, [jobId]);

  const cancellable = status === 'pending' || status === 'running';

  const handleTerminate = async (): Promise<void> => {
    if (cancelling) return;
    setCancelling(true);
    try {
      await jobsApi.cancel(jobId);
      void refreshJobs();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setCancelling(false);
    }
  };

  const title = job?.label ?? jobId;

  return (
    <div className="fixed inset-0 z-50 flex justify-end" data-testid="job-output-drawer">
      <button
        type="button"
        aria-label={t('taskCenter.jobDrawer.close')}
        className="absolute inset-0 bg-overlay"
        onClick={closeJobOutput}
      />
      <section className="relative flex h-full w-[520px] max-w-[90vw] flex-col border-l border-border bg-surface shadow-xl">
        <header className="flex items-center gap-2 border-b border-border px-3 py-2">
          <span className="flex-1 truncate text-xs font-medium" title={title}>
            {t('taskCenter.jobDrawer.title')} · {title}
          </span>
          <button
            type="button"
            onClick={closeJobOutput}
            data-testid="job-output-close"
            className="rounded p-1 hover:bg-bg-hover"
            aria-label={t('taskCenter.jobDrawer.close')}
          >
            <X className="h-4 w-4" aria-hidden />
          </button>
        </header>
        <div className="min-h-0 flex-1 overflow-y-auto p-3">
          {loading && lines.length === 0 ? (
            <p className="text-xs text-text-secondary" role="status">
              {t('scheduled.diagnostics.loading')}
            </p>
          ) : lines.length === 0 ? (
            <p className="text-xs text-text-secondary">{t('taskCenter.jobDrawer.empty')}</p>
          ) : (
            <pre
              className="whitespace-pre-wrap break-all font-mono text-xs text-text"
              data-testid="job-output-body"
            >
              {lines.join('\n')}
            </pre>
          )}
          {lossy && (
            <p className="mt-2 text-xs text-warning" data-testid="job-output-lossy">
              {t('taskCenter.jobDrawer.lossy')}
            </p>
          )}
          {error && (
            <p className="mt-2 text-xs text-error" role="alert">
              {error}
            </p>
          )}
        </div>
        {cancellable && (
          <footer className="border-t border-border px-3 py-2">
            <button
              type="button"
              disabled={cancelling}
              onClick={() => void handleTerminate()}
              data-testid="job-output-terminate"
              className="rounded bg-error/10 px-2 py-1 text-xs text-error disabled:opacity-50"
            >
              {cancelling
                ? t('taskCenter.jobDrawer.terminating')
                : t('taskCenter.jobDrawer.terminate')}
            </button>
          </footer>
        )}
      </section>
    </div>
  );
}
