// src/widgets/orchestration/PlanRevisionPanel.tsx
/**
 * Plan revision history panel (2026-12-06, half-wiring M3).
 *
 * 计划修订历史全链路（后端路由 + Electron IPC + orchRunClient）早已就绪，
 * 但此前无 UI 消费。本面板在 LaneDetailDrawer 中懒加载 run 的修订列表，
 * 展开每条修订时用 `diffPlanRevisions` 展示与上一版的任务增/删/改。
 *
 * 降级：加载失败只影响本段落（显示错误 + 重试），不阻塞 Drawer 其余内容。
 */
import { useEffect, useState } from 'react';

import { diffPlanRevisions, extractPlanTasks } from '../../entities/orchestration/planRevisionDiff';
import { orchRunClient, type PlanRevision } from '../../shared/api/orchRunClient';
import { useI18n } from '../../shared/lib/i18n';

interface PlanRevisionPanelProps {
  /** Lane 所属 run；为空（API 直建/旧数据）时整段隐藏。 */
  runId?: string | null;
}

type LoadState =
  | { status: 'idle' }
  | { status: 'loading' }
  | { status: 'error' }
  | { status: 'ready'; revisions: PlanRevision[] };

export function PlanRevisionPanel({ runId }: PlanRevisionPanelProps) {
  const { t } = useI18n();
  const [state, setState] = useState<LoadState>({ status: 'idle' });
  const [retryToken, setRetryToken] = useState(0);

  useEffect(() => {
    if (!runId) {
      setState({ status: 'idle' });
      return;
    }
    let cancelled = false;
    setState({ status: 'loading' });
    orchRunClient
      .getPlanRevisions(runId)
      .then((resp) => {
        if (!cancelled) {
          setState({ status: 'ready', revisions: resp.revisions ?? [] });
        }
      })
      .catch(() => {
        if (!cancelled) setState({ status: 'error' });
      });
    return () => {
      cancelled = true;
    };
  }, [runId, retryToken]);

  if (!runId) return null;

  return (
    <div className="px-4 py-3 border-b border-border" data-testid="plan-revision-panel">
      <div className="text-xs text-text-muted mb-2">{t('orchestration.planRevision.title')}</div>
      {state.status === 'loading' && (
        <div className="text-xs text-text-muted" data-testid="plan-revision-loading">
          {t('orchestration.loading')}
        </div>
      )}
      {state.status === 'error' && (
        <div className="text-xs text-error" data-testid="plan-revision-error">
          {t('orchestration.planRevision.error')}
          <button
            type="button"
            onClick={() => setRetryToken((n) => n + 1)}
            className="ml-2 underline hover:text-text"
            data-testid="plan-revision-retry"
          >
            {t('orchestration.planRevision.retry')}
          </button>
        </div>
      )}
      {state.status === 'ready' && state.revisions.length === 0 && (
        <div className="text-xs text-text-muted" data-testid="plan-revision-empty">
          {t('orchestration.planRevision.empty')}
        </div>
      )}
      {state.status === 'ready' && state.revisions.length > 0 && (
        <ol className="space-y-1">
          {state.revisions.map((revision, idx) => (
            <PlanRevisionItem
              key={revision.revision_id}
              revision={revision}
              previous={idx > 0 ? state.revisions[idx - 1] : undefined}
            />
          ))}
        </ol>
      )}
    </div>
  );
}

interface PlanRevisionItemProps {
  revision: PlanRevision;
  /** 上一版修订；第一版为空（其任务全部按“新增”展示）。 */
  previous?: PlanRevision;
}

function PlanRevisionItem({ revision, previous }: PlanRevisionItemProps) {
  const { t } = useI18n();
  // 首版语义：2026-12-08 起 init_orch_run 会把初始计划落为 revision 1
  // （reason="initial"），因此第一条记录就是「原始计划」。历史数据可能没有
  // initial 记录 —— 此时第一版仍按「从零开始」展示：不做 +/- 推断，只展示
  // 快照规模，避免把增量修改误标成整份新增。
  const isInitial = previous === undefined;
  const diff = isInitial ? null : diffPlanRevisions(previous.plan, revision.plan);
  const taskCount = extractPlanTasks(revision.plan)?.length ?? 0;
  const time = new Date(revision.created_at).toLocaleString();
  const hasChanges =
    diff !== null && diff.added.length + diff.removed.length + diff.changed.length > 0;

  return (
    <li className="text-xs">
      <details data-testid={`plan-revision-${revision.revision}`}>
        <summary className="cursor-pointer flex items-center gap-2">
          <span className="px-1.5 py-0.5 rounded bg-bg-hover shrink-0">
            rev {revision.revision}
          </span>
          {revision.reason && (
            <span className="text-text-secondary truncate" title={revision.reason}>
              {revision.reason}
            </span>
          )}
          <span className="text-text-muted ml-auto shrink-0">{time}</span>
        </summary>
        <div className="mt-1" data-testid="plan-revision-diff">
          {diff === null ? (
            <div className="text-text-muted" data-testid="plan-revision-initial">
              {t('orchestration.planRevision.initial').replace('{n}', String(taskCount))}
            </div>
          ) : diff.unparseable ? (
            <div className="text-text-muted">{t('orchestration.planRevision.unparseable')}</div>
          ) : !hasChanges ? (
            <div className="text-text-muted">{t('orchestration.planRevision.noChanges')}</div>
          ) : (
            <ul className="space-y-0.5 font-mono">
              {diff.added.map((key) => (
                <li
                  key={`added-${key}`}
                  className="text-success"
                  title={t('orchestration.planRevision.added')}
                >
                  + {key}
                </li>
              ))}
              {diff.removed.map((key) => (
                <li
                  key={`removed-${key}`}
                  className="text-error"
                  title={t('orchestration.planRevision.removed')}
                >
                  − {key}
                </li>
              ))}
              {diff.changed.map((key) => (
                <li
                  key={`changed-${key}`}
                  className="text-warning"
                  title={t('orchestration.planRevision.changed')}
                >
                  ~ {key}
                </li>
              ))}
            </ul>
          )}
        </div>
      </details>
    </li>
  );
}
