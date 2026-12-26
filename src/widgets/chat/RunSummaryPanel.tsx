// src/widgets/chat/RunSummaryPanel.tsx
import { clsx } from 'clsx';
import { AlertTriangle, CheckCircle2, ChevronDown, FileCode2 } from 'lucide-react';
import { useEffect, useState } from 'react';

import { useRunDirectoryStore } from '../../entities/orchestration/runDirectoryStore';
import { useChangesListStore } from '../../features/changes/changesListStore';
import {
  selectSessionSlots,
  useChatStreamStore,
  type TaskBoardState,
} from '../../features/send-message/chatStreamStore';
import { useTerminalPanelStore } from '../../features/terminal-panel/terminalPanelStore';
import { agentColorHex, getStatusLampClass } from '../../shared/lib/agentIdentity';

import { normalizeVerification, verificationReasonText } from './verificationNarrative';

interface RunSummaryPanelProps {
  sessionId: string | null | undefined;
  /** 重跑失败任务 —— 复用既有 rerun-failed 通路（Chat.tsx 的 handleRerunFailed） */
  onRerunFailed?: () => void;
  /** 2026-12-08：Chat 传入的 effectiveTaskBoard（canonical 兜底板）。 */
  board?: TaskBoardState | null;
}

/** C5（2026-12-05）：验证三态 → 徽章配色。 */
const VERIFICATION_COLORS: Record<string, string> = {
  PASS: 'bg-success/15 text-success',
  PARTIAL: 'bg-warning/15 text-warning',
  FAIL: 'bg-error/15 text-error',
};

/** P1-2（2026-12-09）：恢复方案徽章的展示文案（尝试状态 + 升级提示）。 */
interface RecoveryPlanView {
  state: 'not_attempted' | 'attempted' | 'exhausted';
  escalation: 'human' | 'abort' | 'continue';
  attempt_count: number;
  auto_attempts_allowed: number | null;
  max_attempts: number | null;
}

function recoveryStateLabel(plan: RecoveryPlanView): string {
  const human = plan.escalation === 'human' ? ' · 建议人工介入' : '';
  if (plan.state === 'exhausted') {
    return `重试已耗尽${human}`;
  }
  if (plan.state === 'attempted') {
    // auto_attempts_allowed=0（不可重试场景）不显示配额分母，避免误读为有重试预算。
    const total =
      plan.auto_attempts_allowed === 0
        ? ''
        : plan.max_attempts != null
          ? `/${plan.max_attempts}`
          : '';
    return `已尝试 ${plan.attempt_count}${total} 次${human}`;
  }
  return plan.escalation === 'human' ? '未自动尝试 · 建议人工介入' : '未自动尝试';
}

export function RunSummaryPanel({ sessionId, onRerunFailed, board }: RunSummaryPanelProps) {
  const storeBoard = useChatStreamStore((s) => selectSessionSlots(s, sessionId).taskBoard);
  const taskBoard = board !== undefined ? board : storeBoard;
  const isRunning = useChatStreamStore((s) => {
    const slots = selectSessionSlots(s, sessionId);
    return slots.streaming !== null && slots.streaming.state !== 'done';
  });

  const changes = useChangesListStore((s) => (sessionId ? s.bySession[sessionId] : undefined));
  // 2026-12-26：运行总结（final_summary）—— canonical run 目录（DB 真相层）
  // 按 runId 匹配（TaskCenterRuntimeHost 每 3s 轮询刷新）。
  const finalSummary = useRunDirectoryStore((s) => {
    const runId = taskBoard?.runId;
    if (!runId) return null;
    return s.runs.find((r) => r.run_id === runId)?.final_summary ?? null;
  });
  const changesError = useChangesListStore((s) => (sessionId ? s.errors[sessionId] : undefined));
  const fetchChanges = useChangesListStore((s) => s.fetch);
  const terminalOpen = useTerminalPanelStore((s) => s.open);
  const [collapsed, setCollapsed] = useState(false);

  useEffect(() => {
    if (terminalOpen) setCollapsed(true);
  }, [terminalOpen]);

  useEffect(() => {
    // 终态才拉：跑的过程中逐条 refetch 会和写工具的 workspace_changed 事件打架。
    if (sessionId && !isRunning) void fetchChanges(sessionId);
  }, [sessionId, isRunning, fetchChanges]);

  // 只在「编排 run 已结束」时出现；普通对话没有 taskBoard，不受影响。
  if (isRunning || !taskBoard) return null;

  // 2026-12-06：新语义 + 旧记录归一化（旧 PARTIAL/FAIL 按 verdict+断言数重建）。
  const verification = taskBoard.verification
    ? normalizeVerification(taskBoard.verification)
    : null;
  const progress = taskBoard.progress;
  const failedTasks = Object.values(taskBoard.statuses ?? {}).filter(
    (s) => s.status === 'failed' || s.status === 'cancelled',
  );
  const fileCount = changes?.changes.length ?? 0;

  const roster = taskBoard.plan.map((item) => ({
    item,
    status: taskBoard.statuses[item.task_id]?.status ?? 'queued',
  }));

  // 四个维度全空 → 没有可汇报的内容，不渲染空壳。
  if (
    !progress &&
    failedTasks.length === 0 &&
    fileCount === 0 &&
    !changesError &&
    roster.length === 0 &&
    !taskBoard.verification &&
    !finalSummary
  )
    return null;

  /* v8 ignore start */

  /* v8 ignore stop */

  return (
    <section
      data-testid="run-summary-panel"
      aria-label="运行摘要"
      className="mx-auto mb-1.5 max-w-3xl rounded-radius-sm border border-border bg-bg-subtle px-3 py-2 text-ui-2xs leading-relaxed"
    >
      <div className="flex items-center gap-2 text-ui-xs font-medium text-text">
        {failedTasks.length > 0 ? (
          <AlertTriangle className="h-3.5 w-3.5 text-warning shrink-0" aria-hidden="true" />
        ) : (
          <CheckCircle2 className="h-3.5 w-3.5 text-success shrink-0" aria-hidden="true" />
        )}
        <span>本次运行</span>
        {progress ? (
          <span className="font-normal text-text-secondary" data-testid="run-summary-progress">
            共 {progress.total} 个子任务 · 完成 {progress.done}
            {progress.failed > 0 ? ` · 失败 ${progress.failed}` : ''}
            {progress.cancelled > 0 ? ` · 取消 ${progress.cancelled}` : ''}
            {(progress.skipped ?? 0) > 0 ? ` · 跳过 ${progress.skipped}` : ''}
          </span>
        ) : null}
        {verification ? (
          <span
            data-testid="run-summary-verification"
            className={`px-2 py-0.5 rounded-full font-normal whitespace-nowrap ${
              VERIFICATION_COLORS[verification.status] ?? 'bg-bg-subtle text-text-secondary'
            }`}
            title={verification.evidence.join('；') || undefined}
          >
            验证 {verification.status}
          </span>
        ) : null}
        <div className="ml-auto flex items-center gap-1">
          <button
            type="button"
            data-testid="run-summary-toggle"
            aria-expanded={!collapsed}
            aria-label={collapsed ? '展开运行摘要' : '收起运行摘要'}
            onClick={() => setCollapsed((v) => !v)}
            className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded text-ui-2xs font-normal text-text-muted hover:text-text hover:bg-bg-hover transition-colors"
          >
            <span>{collapsed ? '展开' : '收起'}</span>
            <ChevronDown
              className={`w-3 h-3 transition-transform ${collapsed ? '' : 'rotate-180'}`}
            />
          </button>
        </div>
      </div>

      {!collapsed && (
        <div className="mt-1.5 max-h-40 overflow-y-auto space-y-1.5">
          {finalSummary ? (
            <div data-testid="run-summary-final">
              <div className="mb-0.5 text-text-muted">运行总结</div>
              <div className="whitespace-pre-wrap text-text-secondary">{finalSummary}</div>
            </div>
          ) : null}
          {failedTasks.length > 0 ? (
            <div data-testid="run-summary-failures">
              <div className="mb-0.5 text-text-muted">未完成的任务</div>
              <ul className="space-y-0.5">
                {failedTasks.map((task) => (
                  <li key={task.task_id} className="flex flex-wrap items-baseline gap-1.5">
                    <span className="text-text-secondary">
                      [{task.agent_id}] {task.goal}
                    </span>
                    {task.retry_count && task.retry_count > 0 ? (
                      <span className="text-text-muted">已重试 {task.retry_count} 次</span>
                    ) : null}
                    {task.recovery_plan ? (
                      <span
                        data-testid="run-summary-recovery-state"
                        data-state={task.recovery_plan.state}
                        className={`rounded px-1 text-ui-2xs ${
                          task.recovery_plan.state === 'exhausted'
                            ? 'bg-warning/15 text-warning'
                            : 'bg-bg-subtle text-text-muted'
                        }`}
                      >
                        {recoveryStateLabel(task.recovery_plan)}
                      </span>
                    ) : null}
                    {task.error ? (
                      <span className="text-error" data-testid="run-summary-error">
                        {task.error}
                      </span>
                    ) : null}
                    {task.recovery_actions?.length ? (
                      <span
                        className="flex w-full flex-wrap gap-1"
                        data-testid="run-summary-recovery"
                      >
                        {task.recovery_actions.map((action) => {
                          const clickable =
                            action.action === 'retry' || action.action === 'retry_upstream';
                          return clickable && onRerunFailed ? (
                            <button
                              key={action.action}
                              type="button"
                              onClick={onRerunFailed}
                              className="rounded border border-border px-1 text-ui-2xs text-text-secondary hover:bg-bg-hover"
                            >
                              {action.label}
                            </button>
                          ) : (
                            <span
                              key={action.action}
                              className="rounded bg-bg-subtle px-1 text-ui-2xs text-text-muted"
                            >
                              {action.label}
                            </span>
                          );
                        })}
                      </span>
                    ) : null}
                  </li>
                ))}
              </ul>
              {onRerunFailed ? (
                <button
                  type="button"
                  data-testid="run-summary-rerun"
                  onClick={onRerunFailed}
                  className="mt-1 rounded border border-border px-1.5 py-0.5 text-text-secondary hover:bg-bg-hover hover:text-text"
                >
                  重跑失败任务
                </button>
              ) : null}
            </div>
          ) : null}

          {changesError ? (
            <p className="text-text-muted" data-testid="run-summary-changes-error">
              无法读取文件变更：{changesError}
            </p>
          ) : fileCount > 0 ? (
            <div data-testid="run-summary-files">
              <div className="mb-0.5 flex items-center gap-1 text-text-muted">
                <FileCode2 className="h-3 w-3" aria-hidden="true" />
                <span>本次会话工作区变更 {fileCount} 个文件</span>
              </div>
              <ul className="space-y-0.5">
                {changes?.changes.slice(0, 8).map((change) => (
                  <li
                    key={change.path}
                    className="flex items-baseline gap-1.5 font-mono text-text-secondary"
                  >
                    <span className="truncate">{change.path}</span>
                    {typeof change.insertions === 'number' && change.insertions > 0 ? (
                      <span className="text-success">+{change.insertions}</span>
                    ) : null}
                    {typeof change.deletions === 'number' && change.deletions > 0 ? (
                      <span className="text-error">−{change.deletions}</span>
                    ) : null}
                  </li>
                ))}
                {fileCount > 8 ? (
                  <li className="text-text-muted">其余 {fileCount - 8} 个见右侧变更面板</li>
                ) : null}
              </ul>
            </div>
          ) : null}

          {verification ? (
            <div data-testid="run-summary-verification-detail">
              <div className="mb-0.5 text-text-muted">计划验证</div>
              <div className="text-text-secondary">{verificationReasonText(verification)}</div>
              {verification.evidence.length ? (
                <ul className="mt-0.5 space-y-0.5 font-mono text-text-muted">
                  {verification.evidence.map((item, index) => (
                    <li key={`${index}-${item}`} className="truncate" title={item}>
                      · {item}
                    </li>
                  ))}
                </ul>
              ) : null}
            </div>
          ) : null}

          {roster.length > 0 ? (
            <div data-testid="run-summary-roster">
              <div className="mb-0.5 text-text-muted">任务清单</div>
              <ul className="space-y-0.5">
                {roster.map(({ item, status }) => (
                  <li key={item.task_id} className="flex items-center gap-1.5">
                    <span
                      data-testid="agent-dot"
                      className="w-2 h-2 rounded-full shrink-0"
                      style={{ backgroundColor: agentColorHex(item.agent_id) }}
                      aria-hidden="true"
                    />
                    <span
                      className={clsx(
                        'w-1.5 h-1.5 rounded-full shrink-0',
                        getStatusLampClass(status),
                      )}
                      aria-hidden="true"
                    />
                    <span className="text-text-muted shrink-0">{item.agent_id}</span>
                    <span className="text-text-secondary truncate">{item.goal}</span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      )}
    </section>
  );
}

export default RunSummaryPanel;
