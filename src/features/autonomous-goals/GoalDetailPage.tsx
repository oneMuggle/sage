/**
 * 自主目标详情页
 *
 * 展示单个目标的完整信息：
 * - 基本信息 + 执行控制
 * - 进度 + 检查点列表
 * - 执行报告（轮次、任务成功/失败、token 消耗）
 */
import {
  ArrowLeft,
  Play,
  Pause,
  XCircle,
  Loader2,
  RefreshCw,
  RotateCcw,
  ChevronDown,
} from 'lucide-react';
import { useEffect, useState, useCallback, useRef } from 'react';
import { useNavigate, useParams } from 'react-router-dom';

import * as goalApi from '../../entities/autonomous-goals/goalApi';
import { useGoalStore } from '../../entities/autonomous-goals/goalStore';
import type {
  Checkpoint,
  ContinuationPhase,
  ContinuationStatus,
  Goal,
  GoalPlanRevision,
  GoalStatus,
} from '../../entities/autonomous-goals/types';
import { formatDateTime } from '../../shared/lib/timeFormatter';
import { PageHeader } from '../../shared/ui';
import { Badge } from '../../shared/ui/Badge';
import { Button } from '../../shared/ui/Button';
import { Card, CardContent, CardHeader, CardTitle } from '../../shared/ui/Card';
import { GoalProgress } from '../../widgets/autonomous-goals/GoalProgress';

import {
  GoalAcceptanceFeedbackBanner,
  GoalAcceptancePanel,
  GoalConditionsCard,
  GoalContractCard,
  GoalGatesCard,
} from './GoalLifecyclePanels';

const STATUS_LABEL: Record<GoalStatus, string> = {
  pending: '等待中',
  running: '运行中',
  paused: '已暂停',
  waiting: '等待屏障',
  blocked: '受阻',
  disarmed: '已解除续跑',
  awaiting_acceptance: '待验收',
  completed: '已完成',
  failed: '失败',
  cancelled: '已取消',
  usage_limited: '配额受限',
};

const STATUS_VARIANT: Record<GoalStatus, 'default' | 'secondary' | 'outline' | 'destructive'> = {
  pending: 'secondary',
  running: 'default',
  paused: 'outline',
  waiting: 'outline',
  blocked: 'destructive',
  disarmed: 'outline',
  awaiting_acceptance: 'default',
  completed: 'default',
  failed: 'destructive',
  cancelled: 'outline',
  usage_limited: 'secondary',
};

const PHASE_LABEL: Record<ContinuationPhase, string> = {
  active: '续跑中',
  paused: '已暂停',
  blocked: '受阻',
  complete: '已完成',
};

export function GoalDetailPage() {
  const { goalId } = useParams<{ goalId: string }>();
  const navigate = useNavigate();
  const refreshOne = useGoalStore((s) => s.refreshOne);

  const [goal, setGoal] = useState<Goal | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [continuation, setContinuation] = useState<ContinuationStatus | null>(null);
  // v56：验收驳回反馈输入
  const [rejectFeedback, setRejectFeedback] = useState('');
  const [busyAction, setBusyAction] = useState<'accept' | 'reject' | 'checkpoints' | 'append' | null>(null);
  // v57：追加检查点（每行一条 custom 检查点）
  const [newCheckpointsText, setNewCheckpointsText] = useState('');
  // v56：AI 生成检查点的覆盖确认（避免原生 dialog —— 项目禁令）
  const [overwritePending, setOverwritePending] = useState(false);

  // Execution report state (loaded separately)
  const [report, setReport] = useState<{
    total_rounds: number;
    duration_hours: number;
    total_tasks: number;
    tasks_succeeded: number;
    tasks_failed: number;
    total_tokens_used: number;
  } | null>(null);

  // 计划演进（G10）—— 懒加载：展开卡片时才拉，失败静默（不阻塞详情页）
  const [planOpen, setPlanOpen] = useState(false);
  const [planRevisions, setPlanRevisions] = useState<GoalPlanRevision[] | null>(null);
  const [planFailed, setPlanFailed] = useState(false);
  const planLoadedRef = useRef(false);

  const loadPlanRevisions = useCallback(async () => {
    if (!goalId || planLoadedRef.current) return;
    try {
      const result = await goalApi.listGoalPlanRevisions(goalId);
      setPlanRevisions(result.revisions ?? []);
      setPlanFailed(false);
      planLoadedRef.current = true;
    } catch {
      // 计划版本是补充信息，拉取失败不打断详情页 —— 不置 loaded，允许下次展开重试。
      setPlanFailed(true);
    }
  }, [goalId]);

  useEffect(() => {
    if (!planOpen) return;
    void loadPlanRevisions();
  }, [planOpen, loadPlanRevisions]);

  const loadData = useCallback(async () => {
    if (!goalId) return;
    setLoading(true);
    setError(null);
    try {
      const [g, r] = await Promise.all([
        goalApi.getGoal(goalId),
        goalApi.getExecutionReport(goalId).catch(() => null),
      ]);
      setGoal(g);
      setReport(r);
      if (g.session_id) {
        const cont = await goalApi.getContinuation(goalId).catch(() => null);
        setContinuation(cont);
      } else {
        setContinuation(null);
      }
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [goalId]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  // Auto-refresh for running goals or active continuation (every 5s)
  useEffect(() => {
    if (goal?.status !== 'running' && !continuation?.armed) return;
    const interval = setInterval(() => {
      if (goal?.id) void refreshOne(goal.id);
      void loadData();
    }, 5000);
    return () => clearInterval(interval);
  }, [goal?.status, goal?.id, continuation?.armed, refreshOne, loadData]);

  if (loading) {
    return (
      <div className="flex-1 flex flex-col overflow-hidden">
        <PageHeader title="目标详情" />
        <div className="flex-1 flex items-center justify-center">
          <Loader2 className="w-6 h-6 animate-spin text-text-muted" />
        </div>
      </div>
    );
  }

  if (error || !goal) {
    return (
      <div className="flex-1 flex flex-col overflow-hidden">
        <PageHeader title="目标详情" />
        <div className="flex-1 flex items-center justify-center">
          <div className="text-center">
            <p className="text-destructive mb-4">{error || '目标不存在'}</p>
            <Button variant="primary" onClick={() => navigate('/goals')}>
              返回列表
            </Button>
          </div>
        </div>
      </div>
    );
  }

  const canResume =
    goal.status !== 'completed' && goal.status !== 'cancelled' && goal.status !== 'failed';

  return (
    <div className="flex-1 flex flex-col overflow-hidden">
      <PageHeader
        title={goal.name}
        actions={
          <Button variant="ghost" size="sm" onClick={() => navigate('/goals')}>
            <ArrowLeft className="w-4 h-4 mr-1" />
            返回
          </Button>
        }
      />

      <div className="flex-1 overflow-y-auto p-6 max-w-3xl mx-auto w-full space-y-4">
        {/* Status + Actions */}
        <Card>
          <CardContent className="pt-4">
            <div className="flex items-center justify-between mb-3">
              <div className="flex items-center gap-2">
                <Badge variant={STATUS_VARIANT[goal.status]}>{STATUS_LABEL[goal.status]}</Badge>
                {goal.status_reason?.code && (
                  <Badge variant="outline">{goal.status_reason.code}</Badge>
                )}
                {goal.degradation_level !== 'none' && (
                  <Badge variant="destructive">{goal.degradation_level}</Badge>
                )}
              </div>
              <div className="flex items-center gap-1.5">
                {goal.status === 'pending' && (
                  <Button size="sm" variant="primary" onClick={() => void handleStart()}>
                    <Play className="w-3.5 h-3.5 mr-1" />
                    启动
                  </Button>
                )}
                {goal.status === 'running' && (
                  <Button size="sm" variant="secondary" onClick={() => void handlePause()}>
                    <Pause className="w-3.5 h-3.5 mr-1" />
                    暂停
                  </Button>
                )}
                {(goal.status === 'paused' ||
                  goal.status === 'blocked' ||
                  goal.status === 'disarmed') && (
                  <Button size="sm" variant="primary" onClick={() => void handleReactivate()}>
                    <RotateCcw className="w-3.5 h-3.5 mr-1" />
                    恢复
                  </Button>
                )}
                {(goal.status === 'running' || goal.status === 'paused') && (
                  <Button size="sm" variant="ghost" onClick={() => void handleCancel()}>
                    <XCircle className="w-3.5 h-3.5 mr-1" />
                    取消
                  </Button>
                )}
                <Button size="sm" variant="ghost" onClick={() => void loadData()}>
                  <RefreshCw className="w-3.5 h-3.5" />
                </Button>
              </div>
            </div>
            <p className="text-sm text-text-muted">{goal.description}</p>
          </CardContent>
        </Card>

        {/* v56：待验收面板 —— 交付摘要 + 通过 / 驳回（反馈注入下一轮） */}
        {goal.status === 'awaiting_acceptance' && (
          <GoalAcceptancePanel
            deliverySummary={goal.delivery_summary}
            feedback={rejectFeedback}
            busy={busyAction !== null}
            onFeedbackChange={setRejectFeedback}
            onAccept={() => void handleAccept()}
            onReject={() => void handleReject()}
          />
        )}

        {/* 验收驳回反馈（待处理时注入下一轮） */}
        {goal.acceptance_feedback && goal.status !== 'awaiting_acceptance' && (
          <GoalAcceptanceFeedbackBanner feedback={goal.acceptance_feedback} />
        )}

        {/* 会话续跑（TEC M1） */}
        {goal.session_id && (
          <Card>
            <CardHeader>
              <CardTitle>会话续跑</CardTitle>
            </CardHeader>
            <CardContent>
              <div className="flex items-center justify-between gap-3">
                <div className="text-sm space-y-1">
                  <div className="flex items-center gap-2">
                    <span className="text-text-muted">状态</span>
                    <Badge variant={continuation?.armed ? 'default' : 'outline'}>
                      {continuation?.phase ? PHASE_LABEL[continuation.phase] : '未开启'}
                    </Badge>
                    {continuation?.armed && <Badge variant="secondary">已授权</Badge>}
                    {continuation?.inflight && <Badge variant="secondary">执行一轮中</Badge>}
                  </div>
                  {continuation?.halted && (
                    <p className="text-ui-xs text-text-muted">用户回合进行中，续跑暂时让路</p>
                  )}
                  {continuation && continuation.consecutive_blocked > 0 && (
                    <p className="text-ui-xs text-text-muted">
                      连续无推进: {continuation.consecutive_blocked} /{' '}
                      {continuation.blocked_threshold} 轮
                    </p>
                  )}
                  {continuation?.phase === 'blocked' && (
                    <p className="text-ui-xs text-destructive">
                      连续多轮无推进，续跑已停止。调整目标后重新开启续跑。
                    </p>
                  )}
                  {continuation?.last_continued_at && (
                    <p className="text-ui-xs text-text-muted">
                      上次续跑: {formatDateTime(new Date(continuation.last_continued_at).getTime())}
                    </p>
                  )}
                </div>
                <div className="flex items-center gap-1.5">
                  {!continuation?.armed && canResume && (
                    <Button size="sm" variant="primary" onClick={() => void handleResume()}>
                      <RotateCcw className="w-3.5 h-3.5 mr-1" />
                      开启续跑
                    </Button>
                  )}
                  {continuation?.armed && (
                    <Button size="sm" variant="ghost" onClick={() => void handleDisarm()}>
                      <XCircle className="w-3.5 h-3.5 mr-1" />
                      停止续跑
                    </Button>
                  )}
                </div>
              </div>
            </CardContent>
          </Card>
        )}

        {/* Progress */}
        {goal.status !== 'pending' && (
          <Card>
            <CardHeader>
              <CardTitle>执行进度</CardTitle>
            </CardHeader>
            <CardContent>
              <GoalProgress goal={goal} />
            </CardContent>
          </Card>
        )}

        {/* Error */}
        {goal.last_error && (
          <Card>
            <CardContent className="pt-4">
              <div className="text-sm text-destructive bg-destructive/10 rounded-md px-3 py-2">
                {goal.last_error}
              </div>
            </CardContent>
          </Card>
        )}

        {/* Time window & budget */}
        <Card>
          <CardHeader>
            <CardTitle>配置</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="grid grid-cols-2 gap-4 text-sm">
              <div>
                <span className="text-text-muted">闲时窗口</span>
                <p>
                  {goal.time_window.off_peak_start} – {goal.time_window.off_peak_end}
                </p>
              </div>
              <div>
                <span className="text-text-muted">时区</span>
                <p>{goal.time_window.timezone}</p>
              </div>
              <div>
                <span className="text-text-muted">最大轮次</span>
                <p>{goal.budget.max_rounds}</p>
              </div>
              <div>
                <span className="text-text-muted">最大时长</span>
                <p>{goal.budget.max_hours} 小时</p>
              </div>
              <div>
                <span className="text-text-muted">最大 tokens</span>
                <p>{goal.budget.max_tokens.toLocaleString()}</p>
              </div>
              <div>
                <span className="text-text-muted">失败停止</span>
                <p>{goal.budget.stop_on_failure ? '是' : '否'}</p>
              </div>
            </div>
          </CardContent>
        </Card>

        {/* v56：完成契约 / 执行条件 / 质量门禁 */}
        {goal.contract && <GoalContractCard contract={goal.contract} />}
        {goal.execution_conditions && goal.execution_conditions.length > 0 && (
          <GoalConditionsCard conditions={goal.execution_conditions} />
        )}
        {goal.quality_gates && goal.quality_gates.length > 0 && (
          <GoalGatesCard gates={goal.quality_gates} />
        )}

        {/* Checkpoints（v56：无检查点也可 AI 生成 —— 无检查点目标此前永不完成） */}
        <Card>
          <CardHeader>
            <div className="flex items-center justify-between gap-2">
              <CardTitle>
                检查点 ({goal.checkpoints.filter((c) => c.verified).length}/
                {goal.checkpoints.length})
              </CardTitle>
              <Button
                size="sm"
                variant="ghost"
                disabled={busyAction !== null || goal.status === 'running'}
                onClick={() => void handleGenerateCheckpoints()}
              >
                {busyAction === 'checkpoints'
                  ? '生成中...'
                  : goal.checkpoints.length > 0
                    ? 'AI 重新生成'
                    : 'AI 生成检查点'}
              </Button>
            </div>
          </CardHeader>
          <CardContent>
            {overwritePending && (
              <div className="flex items-center gap-2 mb-2 px-3 py-2 bg-warning/10 text-warning text-ui-xs rounded">
                <span>将覆盖已有检查点（已确认的验收标准会被替换）。</span>
                <Button
                  size="sm"
                  variant="primary"
                  disabled={busyAction !== null}
                  onClick={() => void handleGenerateCheckpoints(true)}
                >
                  确认覆盖
                </Button>
                <Button size="sm" variant="ghost" onClick={() => setOverwritePending(false)}>
                  取消
                </Button>
              </div>
            )}
            {goal.checkpoints.length === 0 ? (
              <p className="text-ui-xs text-text-muted">
                尚未配置检查点：完成判定将只由 verifier 依据目标描述判定（建议生成/补充检查点）。
              </p>
            ) : (
              <ul className="space-y-2">
                {goal.checkpoints.map((cp) => (
                  <CheckpointItem key={cp.id} checkpoint={cp} />
                ))}
              </ul>
            )}
            {/* v57：追加检查点（验收标准可增补，不重置轮次） */}
            {goal.status !== 'completed' && goal.status !== 'failed' && goal.status !== 'cancelled' && (
              <div className="mt-3 pt-3 border-t border-border space-y-1.5">
                <textarea
                  value={newCheckpointsText}
                  onChange={(e) => setNewCheckpointsText(e.target.value)}
                  placeholder="追加检查点（每行一条验收标准，完工判定将包含它们）"
                  rows={2}
                  className="w-full border border-border rounded-md px-3 py-2 text-sm bg-surface focus:outline-none focus:border-primary resize-none"
                />
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={busyAction !== null || !newCheckpointsText.trim()}
                  onClick={() => void handleAppendCheckpoints()}
                >
                  {busyAction === 'append' ? '追加中...' : '追加检查点'}
                </Button>
              </div>
            )}
          </CardContent>
        </Card>

        {/* Execution report */}
        {report && (
          <Card>
            <CardHeader>
              <CardTitle>执行报告</CardTitle>
            </CardHeader>
            <CardContent>
              <div className="grid grid-cols-2 gap-4 text-sm">
                <div>
                  <span className="text-text-muted">总轮次</span>
                  <p>{report.total_rounds}</p>
                </div>
                <div>
                  <span className="text-text-muted">执行时长</span>
                  <p>{report.duration_hours.toFixed(1)} 小时</p>
                </div>
                <div>
                  <span className="text-text-muted">任务总数</span>
                  <p>{report.total_tasks}</p>
                </div>
                <div>
                  <span className="text-text-muted">成功 / 失败</span>
                  <p>
                    <span className="text-green-600">{report.tasks_succeeded}</span>
                    {' / '}
                    <span className="text-destructive">{report.tasks_failed}</span>
                  </p>
                </div>
                <div>
                  <span className="text-text-muted">总 token 消耗</span>
                  <p>{report.total_tokens_used.toLocaleString()}</p>
                </div>
              </div>
            </CardContent>
          </Card>
        )}

        {/* 计划演进（G10）—— 每轮执行留一个版本快照 */}
        <Card>
          <CardHeader>
            <div className="flex items-center justify-between gap-2">
              <CardTitle>计划演进{planRevisions ? ` (${planRevisions.length})` : ''}</CardTitle>
              <Button size="sm" variant="ghost" onClick={() => setPlanOpen((value) => !value)}>
                <ChevronDown
                  className={`w-3.5 h-3.5 transition-transform ${planOpen ? 'rotate-180' : ''}`}
                />
                {planOpen ? '收起' : '展开'}
              </Button>
            </div>
          </CardHeader>
          {planOpen && (
            <CardContent>
              {planFailed ? (
                <p className="text-ui-xs text-text-muted">计划版本加载失败，展开可重试</p>
              ) : planRevisions === null ? (
                <p className="text-ui-xs text-text-muted">加载中…</p>
              ) : planRevisions.length === 0 ? (
                <p className="text-ui-xs text-text-muted">暂无计划版本记录</p>
              ) : (
                <ul className="space-y-2">
                  {planRevisions.map((revision) => (
                    <li key={revision.revision} className="text-ui-xs">
                      <div className="flex items-center gap-2">
                        <Badge variant="secondary">r{revision.revision}</Badge>
                        <span className="text-text-muted">{revision.reason ?? '—'}</span>
                        <span className="text-text-muted">
                          {formatDateTime(new Date(revision.created_at).getTime())}
                        </span>
                      </div>
                      {(revision.plan ?? []).length > 0 && (
                        <ul className="mt-1 ml-2 flex flex-col gap-0.5">
                          {(revision.plan ?? []).map((step, index) => (
                            <li
                              key={`${revision.revision}-${index}`}
                              className="text-text-secondary truncate"
                            >
                              {step.description || step.task_id || '—'}
                            </li>
                          ))}
                        </ul>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </CardContent>
          )}
        </Card>

        {/* Timestamps */}
        <div className="text-ui-xs text-text-muted space-y-1">
          <p>创建时间: {formatDateTime(new Date(goal.created_at).getTime())}</p>
          {goal.started_at && (
            <p>启动时间: {formatDateTime(new Date(goal.started_at).getTime())}</p>
          )}
          {goal.completed_at && (
            <p>完成时间: {formatDateTime(new Date(goal.completed_at).getTime())}</p>
          )}
        </div>
      </div>
    </div>
  );

  async function handleStart() {
    if (!goalId) return;
    try {
      const updated = await goalApi.startGoal(goalId);
      setGoal(updated);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function handlePause() {
    if (!goalId) return;
    try {
      const updated = await goalApi.pauseGoal(goalId);
      setGoal(updated);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function handleCancel() {
    if (!goalId) return;
    try {
      const updated = await goalApi.cancelGoal(goalId);
      setGoal(updated);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function handleResume() {
    if (!goalId) return;
    try {
      const status = await goalApi.continueGoal(goalId);
      setContinuation(status);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function handleReactivate() {
    if (!goalId) return;
    try {
      const updated = await goalApi.resumeGoal(goalId);
      setGoal(updated);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function handleDisarm() {
    if (!goalId) return;
    try {
      const status = await goalApi.disarmGoal(goalId);
      setContinuation(status);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function handleAccept() {
    if (!goalId || busyAction !== null) return;
    setBusyAction('accept');
    setError(null);
    try {
      const updated = await goalApi.acceptGoal(goalId);
      setGoal(updated);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(null);
    }
  }

  async function handleReject() {
    if (!goalId || busyAction !== null) return;
    const feedback = rejectFeedback.trim();
    if (!feedback) return;
    setBusyAction('reject');
    setError(null);
    try {
      const updated = await goalApi.rejectGoal(goalId, feedback);
      setGoal(updated);
      setRejectFeedback('');
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(null);
    }
  }

  async function handleGenerateCheckpoints(confirmedOverwrite = false) {
    if (!goalId || busyAction !== null) return;
    const hasExisting = (goal?.checkpoints.length ?? 0) > 0;
    if (hasExisting && !confirmedOverwrite) {
      // 两步确认：先展示内联告警条，再点「确认覆盖」（不用原生 confirm）
      setOverwritePending(true);
      return;
    }
    setOverwritePending(false);
    setBusyAction('checkpoints');
    setError(null);
    try {
      await goalApi.generateCheckpoints(goalId, hasExisting);
      await loadData();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(null);
    }
  }

  async function handleAppendCheckpoints() {
    if (!goalId || busyAction !== null) return;
    const descriptions = newCheckpointsText
      .split('\n')
      .map((line) => line.trim())
      .filter((line) => line.length > 0);
    if (descriptions.length === 0) return;
    setBusyAction('append');
    setError(null);
    try {
      await goalApi.appendCheckpoints(
        goalId,
        descriptions.map((description) => ({ type: 'custom', description })),
      );
      setNewCheckpointsText('');
      await loadData();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(null);
    }
  }
}

function CheckpointItem({ checkpoint }: { checkpoint: Checkpoint }) {
  return (
    <li className="flex items-start gap-2 text-sm">
      <span
        className={[
          'mt-0.5 w-4 h-4 rounded-full border flex items-center justify-center shrink-0',
          checkpoint.verified
            ? 'border-green-500 bg-green-500/20 text-green-600'
            : 'border-border text-text-muted',
        ].join(' ')}
      >
        {checkpoint.verified ? '✓' : ''}
      </span>
      <div className="min-w-0">
        <p className="text-text">{checkpoint.description}</p>
        <p className="text-ui-xs text-text-muted mt-0.5">
          {checkpoint.type === 'file' && checkpoint.file_path && `文件: ${checkpoint.file_path}`}
          {checkpoint.type === 'command' &&
            checkpoint.verification_command &&
            `命令: ${checkpoint.verification_command}`}
        </p>
      </div>
    </li>
  );
}

// formatDate 已统一到 src/shared/lib/timeFormatter#formatDateTime

// eslint-disable-next-line react-refresh/only-export-components
export function formatGoalDetailSummary(status: GoalStatus | null, checkpointCount = 0): string {
  const statusKey = status ?? 'none';
  const label = status ? STATUS_LABEL[status] : 'none';
  const safeCount = Math.max(0, Math.trunc(checkpointCount));
  return `status=${statusKey} · label=${label} · checkpoints=${safeCount}`;
}

// eslint-disable-next-line react-refresh/only-export-components
export function formatGoalDetailJson(status: GoalStatus | null, checkpointCount = 0): string {
  return JSON.stringify({
    status: status ?? null,
    label: status ? STATUS_LABEL[status] : null,
    checkpointCount: Math.max(0, Math.trunc(checkpointCount)),
  });
}

// eslint-disable-next-line react-refresh/only-export-components
export function auditGoalDetailPageGovernance(
  state: {
    goalId?: string;
    iterationCount?: number;
  } = {},
): {
  module: 'src/features/autonomous-goals/GoalDetailPage.tsx';
  phase: 'P158';
  goalId: string;
  iterationCount: number;
  healthy: boolean;
} {
  const goalId =
    typeof state.goalId === 'string' && state.goalId.trim().length > 0
      ? state.goalId.trim()
      : 'goal-default';
  const iterationCount =
    typeof state.iterationCount === 'number' && Number.isFinite(state.iterationCount)
      ? Math.max(0, Math.trunc(state.iterationCount))
      : 0;
  return {
    module: 'src/features/autonomous-goals/GoalDetailPage.tsx',
    phase: 'P158',
    goalId,
    iterationCount,
    healthy: goalId.length > 0 && iterationCount <= 200,
  };
}
