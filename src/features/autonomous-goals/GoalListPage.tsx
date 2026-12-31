/**
 * 自主目标列表页
 *
 * 展示所有目标（GoalCard 列表）+ 状态过滤 + 创建按钮。
 * G23：新增「收件箱」视图（待验收 / 需注意 / 已恢复 / 最近完成 四桶 + 条目动作按钮）。
 * 点击卡片导航到目标详情页。
 */
import { Plus, Loader2 } from 'lucide-react';
import { useEffect, useState } from 'react';

import { useGoalStore } from '../../entities/autonomous-goals/goalStore';
import type {
  GoalInboxAction,
  GoalInboxItem,
  GoalStatus,
} from '../../entities/autonomous-goals/types';
import { PageHeader } from '../../shared/ui';
import { Button } from '../../shared/ui/Button';
import { GoalCard } from '../../widgets/autonomous-goals/GoalCard';

import { CreateGoalModal } from './CreateGoalModal';

const STATUS_OPTIONS: { value: GoalStatus | null; label: string }[] = [
  { value: null, label: '全部' },
  { value: 'pending', label: '等待中' },
  { value: 'running', label: '运行中' },
  { value: 'paused', label: '已暂停' },
  { value: 'waiting', label: '等待屏障' },
  { value: 'blocked', label: '受阻' },
  { value: 'awaiting_acceptance', label: '待验收' },
  { value: 'usage_limited', label: '配额受限' },
  { value: 'disarmed', label: '已解除续跑' },
  { value: 'completed', label: '已完成' },
  { value: 'failed', label: '失败' },
  { value: 'cancelled', label: '已取消' },
];

type GoalListView = 'list' | 'inbox';

type GoalInboxBucketKey =
  | 'awaiting_acceptance'
  | 'needs_attention'
  | 'recovered'
  | 'recent_completed';

const INBOX_BUCKETS: { key: GoalInboxBucketKey; label: string }[] = [
  { key: 'awaiting_acceptance', label: '待验收' },
  { key: 'needs_attention', label: '需注意' },
  { key: 'recovered', label: '已恢复' },
  { key: 'recent_completed', label: '最近完成' },
];

const INBOX_ACTION_LABELS: Record<GoalInboxAction, string> = {
  accept: '验收通过',
  reject: '驳回',
  resume: '恢复',
  cancel: '取消',
};

export function GoalListPage() {
  const goals = useGoalStore((s) => s.goals);
  const total = useGoalStore((s) => s.total);
  const loading = useGoalStore((s) => s.loading);
  const error = useGoalStore((s) => s.error);
  const load = useGoalStore((s) => s.load);
  const statusFilter = useGoalStore((s) => s.statusFilter);
  const setStatusFilter = useGoalStore((s) => s.setStatusFilter);
  const clearError = useGoalStore((s) => s.clearError);
  const inbox = useGoalStore((s) => s.inbox);
  const inboxLoading = useGoalStore((s) => s.inboxLoading);
  const loadInbox = useGoalStore((s) => s.loadInbox);
  const inboxAct = useGoalStore((s) => s.inboxAct);

  const [showCreate, setShowCreate] = useState(false);
  const [view, setView] = useState<GoalListView>('list');
  const [rejectingId, setRejectingId] = useState<string | null>(null);
  const [rejectFeedback, setRejectFeedback] = useState('');

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (view === 'inbox') {
      void loadInbox();
    }
  }, [view, loadInbox]);

  const handleFilterChange = (status: GoalStatus | null) => {
    setStatusFilter(status);
    void load(status ?? undefined);
  };

  const handleInboxAction = (item: GoalInboxItem, action: GoalInboxAction) => {
    if (action === 'reject') {
      // 驳回必须带反馈：展开内联输入框，确认后才真正提交（Electron 无 window.prompt）。
      setRejectingId(item.goal_id);
      setRejectFeedback('');
      return;
    }
    void inboxAct(item.goal_id, action);
  };

  const handleRejectConfirm = async (goalId: string) => {
    const feedback = rejectFeedback.trim();
    if (!feedback) return;
    try {
      await inboxAct(goalId, 'reject', feedback);
      setRejectingId(null);
      setRejectFeedback('');
    } catch {
      // store 已记录错误并 toast；保留输入框以便修改后重试
    }
  };

  const tabClass = (active: boolean) =>
    [
      'px-3 py-1.5 text-sm rounded-full transition-colors',
      active ? 'bg-primary text-text-inverse' : 'text-text-muted hover:bg-bg-hover',
    ].join(' ');

  return (
    <div className="flex-1 flex flex-col overflow-hidden">
      <PageHeader
        title="自主目标"
        actions={
          <Button variant="primary" size="sm" onClick={() => setShowCreate(true)}>
            <Plus className="w-4 h-4 mr-1" />
            新建目标
          </Button>
        }
      />

      <div className="flex-1 overflow-y-auto p-6 max-w-4xl mx-auto w-full">
        {/* G23：列表 / 收件箱 视图切换 */}
        <div className="flex items-center gap-1 mb-4" role="tablist" aria-label="目标视图">
          <button
            role="tab"
            aria-selected={view === 'list'}
            onClick={() => setView('list')}
            className={tabClass(view === 'list')}
          >
            列表
          </button>
          <button
            role="tab"
            aria-selected={view === 'inbox'}
            onClick={() => setView('inbox')}
            className={tabClass(view === 'inbox')}
          >
            收件箱{inbox ? ` (${inbox.counts.total})` : ''}
          </button>
        </div>

        {/* Error */}
        {error && (
          <div
            className="mb-4 px-3 py-2 bg-destructive/10 text-destructive text-sm rounded flex items-center justify-between"
            role="alert"
          >
            <span>{error}</span>
            <button onClick={clearError} className="text-ui-xs underline hover:no-underline">
              关闭
            </button>
          </div>
        )}

        {view === 'list' && (
          <>
            {/* Status filter tabs */}
            <div className="flex items-center gap-1 mb-4 overflow-x-auto">
              {STATUS_OPTIONS.map((opt) => (
                <button
                  key={opt.label}
                  onClick={() => handleFilterChange(opt.value)}
                  className={[
                    'px-3 py-1.5 text-sm rounded-full whitespace-nowrap transition-colors',
                    statusFilter === opt.value
                      ? 'bg-primary text-text-inverse'
                      : 'text-text-muted hover:bg-bg-hover',
                  ].join(' ')}
                >
                  {opt.label}
                </button>
              ))}
              <span className="ml-auto text-ui-xs text-text-muted">共 {total} 个目标</span>
            </div>

            {/* Loading */}
            {loading && (
              <div
                className="flex items-center gap-2 text-text-muted text-sm py-8 justify-center"
                role="status"
              >
                <Loader2 className="w-4 h-4 animate-spin" />
                加载中...
              </div>
            )}

            {/* Empty state */}
            {!loading && goals.length === 0 && (
              <div className="text-center py-16">
                <p className="text-text-muted mb-4">
                  {statusFilter ? '没有匹配的目标' : '还没有创建自主目标'}
                </p>
                <Button variant="primary" onClick={() => setShowCreate(true)}>
                  <Plus className="w-4 h-4 mr-1" />
                  创建第一个目标
                </Button>
              </div>
            )}

            {/* Goal list */}
            {!loading && goals.length > 0 && (
              <div className="grid gap-3">
                {goals.map((goal) => (
                  <GoalCard key={goal.id} goal={goal} />
                ))}
              </div>
            )}
          </>
        )}

        {view === 'inbox' && (
          <>
            {inboxLoading && !inbox && (
              <div
                className="flex items-center gap-2 text-text-muted text-sm py-8 justify-center"
                role="status"
              >
                <Loader2 className="w-4 h-4 animate-spin" />
                加载收件箱...
              </div>
            )}
            {inbox && inbox.counts.total === 0 && (
              <div className="text-center py-16">
                <p className="text-text-muted">收件箱为空——没有待处理或最近完成的目标</p>
              </div>
            )}
            {inbox && inbox.recovery && inbox.recovery.goals.length > 0 && (
              <div className="mb-4 px-3 py-2 bg-bg-subtle border border-border text-text-secondary text-sm rounded">
                {`启动时已恢复 ${inbox.recovery.goals.length} 个被中断的目标（最近一次恢复：${inbox.recovery.recovered_at}）`}
              </div>
            )}
            {inbox &&
              INBOX_BUCKETS.map((bucket) => {
                const items = inbox[bucket.key];
                if (items.length === 0) return null;
                return (
                  <section
                    key={bucket.key}
                    className="mb-6"
                    data-testid={`inbox-bucket-${bucket.key}`}
                  >
                    <h2 className="text-sm font-medium text-text-secondary mb-2">
                      {bucket.label} ({inbox.counts[bucket.key]})
                    </h2>
                    <div className="grid gap-3">
                      {items.map((item) => (
                        <div
                          key={item.goal_id}
                          data-testid={`inbox-item-${item.goal_id}`}
                          className="px-4 py-3 rounded-lg border border-border bg-bg-subtle"
                        >
                          <div className="flex items-center gap-2 mb-1">
                            <span className="font-medium">{item.name}</span>
                            <span className="text-ui-xs text-text-muted">{item.status}</span>
                          </div>
                          {item.reason_detail && (
                            <p className="text-sm text-text-secondary">{item.reason_detail}</p>
                          )}
                          {item.summary && (
                            <p className="text-sm text-text-muted mt-1">{item.summary}</p>
                          )}
                          {item.actions.length > 0 && (
                            <div className="flex items-center gap-2 mt-2">
                              {item.actions.map((action) => (
                                <Button
                                  key={action}
                                  variant={
                                    action === 'accept' || action === 'resume'
                                      ? 'primary'
                                      : 'secondary'
                                  }
                                  size="sm"
                                  onClick={() => handleInboxAction(item, action)}
                                >
                                  {INBOX_ACTION_LABELS[action]}
                                </Button>
                              ))}
                            </div>
                          )}
                          {rejectingId === item.goal_id && (
                            <div className="flex items-center gap-2 mt-2">
                              <input
                                aria-label="驳回反馈"
                                value={rejectFeedback}
                                onChange={(e) => setRejectFeedback(e.target.value)}
                                placeholder="告诉目标需要怎么修改（必填）"
                                className="flex-1 px-2 py-1 text-sm rounded border border-border bg-surface focus:outline-none focus:border-primary"
                              />
                              <Button
                                variant="primary"
                                size="sm"
                                disabled={rejectFeedback.trim().length === 0}
                                onClick={() => void handleRejectConfirm(item.goal_id)}
                              >
                                确认驳回
                              </Button>
                              <Button
                                variant="ghost"
                                size="sm"
                                onClick={() => {
                                  setRejectingId(null);
                                  setRejectFeedback('');
                                }}
                              >
                                取消输入
                              </Button>
                            </div>
                          )}
                        </div>
                      ))}
                    </div>
                  </section>
                );
              })}
          </>
        )}
      </div>

      {/* Create modal */}
      <CreateGoalModal isOpen={showCreate} onClose={() => setShowCreate(false)} />
    </div>
  );
}
// eslint-disable-next-line react-refresh/only-export-components
export function formatGoalListFilterSummary(
  statusFilter: GoalStatus | null,
  goalCount = 0,
): string {
  const filterKey = statusFilter ?? 'all';
  const safeGoals = Math.max(0, Math.trunc(goalCount));
  return `filter=${filterKey} · goals=${safeGoals} · options=${STATUS_OPTIONS.length}`;
}

// eslint-disable-next-line react-refresh/only-export-components
export function formatGoalListFilterJson(statusFilter: GoalStatus | null, goalCount = 0): string {
  return JSON.stringify({
    filter: statusFilter ?? 'all',
    goalCount: Math.max(0, Math.trunc(goalCount)),
    optionCount: STATUS_OPTIONS.length,
  });
}

// eslint-disable-next-line react-refresh/only-export-components
export function auditGoalListPageGovernance(
  state: {
    goalCount?: number;
    statusFilter?: string;
  } = {},
): {
  module: 'src/features/autonomous-goals/GoalListPage.tsx';
  phase: 'P158';
  goalCount: number;
  statusFilter: string;
  healthy: boolean;
} {
  const goalCount =
    typeof state.goalCount === 'number' && Number.isFinite(state.goalCount)
      ? Math.max(0, Math.trunc(state.goalCount))
      : 0;
  const statusFilter =
    typeof state.statusFilter === 'string' && state.statusFilter.trim().length > 0
      ? state.statusFilter.trim()
      : 'all';
  return {
    module: 'src/features/autonomous-goals/GoalListPage.tsx',
    phase: 'P158',
    goalCount,
    statusFilter,
    healthy: goalCount <= 1000 && statusFilter.length > 0,
  };
}
