// src/widgets/chat/SubagentLivePanel.tsx
import { clsx } from 'clsx';
import { ChevronDown } from 'lucide-react';
import { useEffect, useState } from 'react';

import {
  projectLiveActivity,
  type AgentActivityItem,
  type AgentActivityStatus,
} from '../../features/send-message/activityProjection';
import {
  selectSessionSlots,
  useChatStreamStore,
  type TaskBoardState,
} from '../../features/send-message/chatStreamStore';
import { useTerminalPanelStore } from '../../features/terminal-panel/terminalPanelStore';
import { agentColorHex, getStatusLampClass } from '../../shared/lib/agentIdentity';

import { formatDuration } from './progress/progressFormat';

/** P2-1：活动状态 → 行内 glyph / 主题色。 */
const ACTIVITY_STATUS_GLYPH: Record<AgentActivityStatus, string> = {
  running: '●',
  completed: '✓',
  error: '✗',
  waiting: '⏳',
  info: 'ℹ',
};

const ACTIVITY_STATUS_CLASS: Record<AgentActivityStatus, string> = {
  running: 'text-primary',
  completed: 'text-success',
  error: 'text-error',
  waiting: 'text-warning',
  info: 'text-text-muted',
};

function ActivityRow({ activity }: { activity: AgentActivityItem }) {
  return (
    <li data-testid="subagent-activity-item" className="flex items-center gap-1.5 min-w-0">
      <span
        data-testid={`subagent-activity-${activity.status}`}
        className={clsx('shrink-0', ACTIVITY_STATUS_CLASS[activity.status])}
        aria-hidden="true"
      >
        {ACTIVITY_STATUS_GLYPH[activity.status]}
      </span>
      <span className="text-text-secondary truncate shrink-0 max-w-[40%]">{activity.title}</span>
      {activity.detail && (
        <span className="text-text-muted truncate min-w-0">· {activity.detail}</span>
      )}
      {typeof activity.durationMs === 'number' && activity.durationMs > 0 && (
        <span className="text-text-muted tabular-nums shrink-0">
          {formatDuration(activity.durationMs)}
        </span>
      )}
    </li>
  );
}

interface SubagentLivePanelProps {
  sessionId: string | null | undefined;
  /** 2026-12-08：Chat 传入的 effectiveTaskBoard（canonical 兜底板）；
   *  缺省时回落本会话内存板。 */
  board?: TaskBoardState | null;
}

export function SubagentLivePanel({ sessionId, board }: SubagentLivePanelProps) {
  const storeBoard = useChatStreamStore((s) => selectSessionSlots(s, sessionId).taskBoard);
  const taskBoard = board !== undefined ? board : storeBoard;
  const isLoading = useChatStreamStore((s) => {
    const slots = selectSessionSlots(s, sessionId);
    return slots.streaming !== null && slots.streaming.state !== 'done';
  });
  const terminalOpen = useTerminalPanelStore((s) => s.open);
  const [collapsed, setCollapsed] = useState(false);

  useEffect(() => {
    if (terminalOpen) setCollapsed(true);
  }, [terminalOpen]);

  // 评审 M4：canonical 兜底板（Chat 传入 board）没有 streaming 槽位与 live
  // 细节 —— 门禁只用 isLoading 管内存板，兜底场景按 statuses 展示运行中任务。
  const canonicalFallback = board !== undefined;
  if ((!isLoading && !canonicalFallback) || !taskBoard) return null;

  const rows = taskBoard.plan
    .map((item) => ({ item, live: taskBoard.live?.[item.task_id] }))
    .filter(
      ({ item, live }) =>
        taskBoard.statuses[item.task_id]?.status === 'running' &&
        (canonicalFallback || Boolean(live?.liveStep)),
    );

  if (rows.length === 0) return null;

  const latestStepLabel = (live: { liveStep?: string | null } | undefined): string =>
    live?.liveStep ?? '执行中';

  // D2（2026-12-05）：按 agent 聚合 —— 委派 fan-out 摘要（计数 + 最新步骤），
  // 组内保留逐任务明细，避免多任务 agent 在紧凑面板里刷屏。
  const groups = new Map<string, typeof rows>();
  for (const row of rows) {
    const list = groups.get(row.item.agent_id) ?? [];
    list.push(row);
    groups.set(row.item.agent_id, list);
  }

  return (
    <div
      data-testid="subagent-live-panel"
      className="mx-auto max-w-3xl mb-1.5 px-3 py-1.5 rounded-radius-sm border border-border bg-bg-subtle text-ui-2xs leading-relaxed"
    >
      <div className="flex items-center justify-between gap-2">
        <span className="text-muted">
          子代理实时执行（{rows.length} 个运行中 · {groups.size} 个 agent · 详情点右侧任务树展开）
        </span>
        <button
          type="button"
          data-testid="subagent-live-toggle"
          aria-expanded={!collapsed}
          aria-label={collapsed ? '展开子代理实时进度' : '折叠子代理实时进度'}
          onClick={() => setCollapsed((v) => !v)}
          className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded text-text-muted hover:text-text hover:bg-bg-hover transition-colors"
        >
          <span>{collapsed ? '展开' : '收起'}</span>
          <ChevronDown
            className={`w-3 h-3 transition-transform ${collapsed ? '' : 'rotate-180'}`}
          />
        </button>
      </div>
      {!collapsed && (
        <ul className="mt-1 space-y-1 max-h-32 overflow-y-auto">
          {Array.from(groups.entries()).map(([agentId, group]) => {
            const latest = latestStepLabel(group[group.length - 1]?.live);
            const first = group[0];
            // P2-1：中央投影 —— 该 agent 组最近 3 条活动（工具配对/审批/失败）。
            // 组内多任务按事件时间排序后再取尾部（plan 顺序不等于时间顺序）。
            const activities = group
              .flatMap(({ live }) => projectLiveActivity(live).items)
              .sort((a, b) => a.ts - b.ts)
              .slice(-3);
            return (
              <li key={agentId} data-testid="subagent-live-agent-group" className="space-y-0.5">
                <div className="flex items-center gap-2 min-w-0">
                  <span
                    data-testid="agent-dot"
                    className="w-2 h-2 rounded-full shrink-0"
                    style={{ backgroundColor: agentColorHex(agentId) }}
                    aria-hidden="true"
                  />
                  <span
                    className={clsx(
                      'w-1.5 h-1.5 rounded-full shrink-0',
                      getStatusLampClass(
                        taskBoard.statuses[first!.item.task_id]?.status ?? 'queued',
                      ),
                    )}
                    aria-hidden="true"
                  />
                  <span className="text-text-muted shrink-0">{agentId}</span>
                  {group.length > 1 && (
                    <span
                      data-testid="subagent-live-agent-count"
                      className="px-1 py-0.5 rounded bg-bg-subtle text-text-secondary tabular-nums shrink-0"
                    >
                      ×{group.length}
                    </span>
                  )}
                  <span className="text-text-secondary truncate">{latest}</span>
                </div>
                {activities.length > 0 && (
                  <ul className="ml-4 space-y-0.5" data-testid="subagent-live-activities">
                    {activities.map((activity) => (
                      <ActivityRow key={activity.id} activity={activity} />
                    ))}
                  </ul>
                )}
                {group.length > 1 && (
                  <ul className="ml-4 space-y-0.5">
                    {group.map(({ item, live }) => (
                      <li
                        key={item.task_id}
                        data-testid="subagent-live-agent-task"
                        className="flex items-center gap-2 min-w-0"
                      >
                        <span className="text-text-muted shrink-0">{item.task_id}</span>
                        <span className="text-text-secondary truncate">
                          {latestStepLabel(live)}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

export interface SubagentLivePanelAuditInput {
  activeSubagentCount: number;
  completedSubagentCount: number;
  failedSubagentCount: number;
  streamConnected: boolean;
}

export interface SubagentLivePanelAuditReport {
  activeSubagentCount: number;
  completedSubagentCount: number;
  failedSubagentCount: number;
  streamConnected: boolean;
  healthy: boolean;
  issueCodes: string[];
}

// eslint-disable-next-line react-refresh/only-export-components
export function evaluateSubagentLivePanelAudit(
  input: SubagentLivePanelAuditInput,
): SubagentLivePanelAuditReport {
  const activeSubagentCount = Math.max(0, Math.trunc(input.activeSubagentCount));
  const completedSubagentCount = Math.max(0, Math.trunc(input.completedSubagentCount));
  const failedSubagentCount = Math.max(0, Math.trunc(input.failedSubagentCount));
  const streamConnected = Boolean(input.streamConnected);
  const issueCodes: string[] = [];

  if (activeSubagentCount > 0 && !streamConnected) {
    issueCodes.push('subagent_stream_disconnected');
  }
  if (failedSubagentCount > 0) {
    issueCodes.push('subagent_failures_detected');
  }

  return {
    activeSubagentCount,
    completedSubagentCount,
    failedSubagentCount,
    streamConnected,
    healthy: issueCodes.length === 0,
    issueCodes,
  };
}

// eslint-disable-next-line react-refresh/only-export-components
export function exportSubagentLivePanelAuditJson(input: SubagentLivePanelAuditInput): string {
  return JSON.stringify(evaluateSubagentLivePanelAudit(input));
}
