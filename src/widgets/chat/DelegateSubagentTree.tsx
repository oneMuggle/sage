// src/widgets/chat/DelegateSubagentTree.tsx
/**
 * 委派工具卡 → 子代理活动嵌套树（P2-2，2026-12-12）。
 *
 * ``dispatch_subagents`` 工具卡下挂的只读树：本次委派派出了哪些子任务、
 * 各任务当前相位与最近活动。数据来自会话任务板 live 态（按
 * ``parent_tool_call_id`` 关联），树构建/上限/环检测在
 * ``features/send-message/toolCallTree.ts``（纯函数）。
 *
 * 默认折叠（一行摘要）；verbose 档默认展开。展开显示任务行 + 缩进活动行
 * （result 档隐藏活动明细）。纯展示，无交互副作用。
 */
import { clsx } from 'clsx';
import { ChevronDown } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';

import { getDisplayContract } from '../../features/chat/displayMode/resolveDisplayMode';
import { useDisplayMode } from '../../features/chat/displayMode/useDisplayMode';
import type { AgentTurnPhase } from '../../features/send-message/activityProjection';
import {
  selectSessionSlots,
  useChatStreamStore,
} from '../../features/send-message/chatStreamStore';
import {
  buildSubagentToolTree,
  type SubagentTreeNode,
} from '../../features/send-message/toolCallTree';
import { agentColorHex } from '../../shared/lib/agentIdentity';

import { AgentActivityRow } from './AgentActivityRow';

const PHASE_LABEL: Record<AgentTurnPhase, string> = {
  idle: '空闲',
  acting: '执行中',
  observing: '观察中',
  waiting: '等待中',
  failed: '已失败',
};

const PHASE_CLASS: Record<AgentTurnPhase, string> = {
  idle: 'text-text-muted',
  acting: 'text-primary',
  observing: 'text-primary',
  waiting: 'text-warning',
  failed: 'text-error',
};

interface DelegateSubagentTreeProps {
  /** conductor 的 dispatch_subagents 工具调用 id。 */
  parentToolCallId: string;
  sessionId?: string | null;
}

function TaskNode({ node, showActivities }: { node: SubagentTreeNode; showActivities: boolean }) {
  return (
    <li data-testid={`delegate-tree-task-${node.taskId}`} className="space-y-0.5">
      <div className="flex items-center gap-1.5 min-w-0">
        <span
          data-testid={`delegate-tree-agent-dot-${node.taskId}`}
          className="w-2 h-2 rounded-full shrink-0"
          style={{ backgroundColor: agentColorHex(node.agentId) }}
          aria-hidden="true"
        />
        <span className="text-text-muted shrink-0">{node.taskId}</span>
        <span className="text-primary shrink-0">{node.agentId}</span>
        <span
          data-testid={`delegate-tree-phase-${node.taskId}`}
          className={clsx('shrink-0', PHASE_CLASS[node.phase])}
        >
          {PHASE_LABEL[node.phase]}
        </span>
        <span className="text-text-secondary truncate">{node.goal}</span>
      </div>
      {showActivities && node.activities.length > 0 && (
        <ul className="ml-4 space-y-0.5">
          {node.activities.map((activity) => (
            <AgentActivityRow
              key={activity.id}
              activity={activity}
              testIdPrefix="delegate-tree-activity"
            />
          ))}
        </ul>
      )}
      {showActivities && node.omittedActivities > 0 && (
        <div data-testid="delegate-tree-omitted-activities" className="ml-4 text-text-muted">
          另有 {node.omittedActivities} 条活动未展示
        </div>
      )}
    </li>
  );
}

export function DelegateSubagentTree({ parentToolCallId, sessionId }: DelegateSubagentTreeProps) {
  // 只订阅内存 live 板（canonical 兜底板不含实时细节）：reattach 且内存板
  // 缺位时树整块隐藏，属已知限制（实时活动本就只在内存板里）。
  // 每条 live 事件会重建 taskBoard 引用 → 本卡重算一次；数据量有界
  // （节点 ≤8 × 活动 ≤20），长会话下按卡线性放大但无失控风险。
  const board = useChatStreamStore((s) => selectSessionSlots(s, sessionId).taskBoard);
  // P2-3：按会话展示档位 —— verbose 默认展开、活动上限随档位。
  const { mode: displayMode } = useDisplayMode(sessionId ?? null, null);
  const displayContract = getDisplayContract(displayMode);
  const [collapsed, setCollapsed] = useState(!displayContract.delegateTreeExpanded);
  // 档位真正变化时同步默认展开/折叠（保留用户手动切换 —— 仅档位变化才重置）。
  const policyExpandedRef = useRef(displayContract.delegateTreeExpanded);
  useEffect(() => {
    if (policyExpandedRef.current === displayContract.delegateTreeExpanded) return;
    policyExpandedRef.current = displayContract.delegateTreeExpanded;
    setCollapsed(!displayContract.delegateTreeExpanded);
  }, [displayContract.delegateTreeExpanded]);

  const tree = useMemo(
    () =>
      buildSubagentToolTree({
        parentToolCallId,
        live: board?.live,
        plan: board?.plan,
        maxActivities: displayContract.activityLimit,
      }),
    [parentToolCallId, board?.live, board?.plan, displayContract.activityLimit],
  );

  if (tree.nodes.length === 0) return null;
  const liveCount = tree.nodes.filter((node) => node.live).length;

  return (
    <div
      data-testid="delegate-tree"
      className="mx-2 mb-1.5 rounded border border-border bg-bg-subtle text-ui-2xs leading-relaxed"
    >
      <button
        type="button"
        data-testid="delegate-tree-toggle"
        aria-expanded={!collapsed}
        aria-label={collapsed ? '展开子代理活动树' : '折叠子代理活动树'}
        onClick={() => setCollapsed((value) => !value)}
        className="w-full flex items-center gap-2 px-2 py-1 text-left text-text-muted hover:bg-bg-hover transition-colors"
      >
        <span>
          子代理 ×{tree.nodes.length}
          {tree.omittedNodes > 0 ? `（另有 ${tree.omittedNodes} 个未展示）` : ''}
        </span>
        <span className="text-text-secondary tabular-nums">{liveCount} 进行中</span>
        <ChevronDown
          className={clsx('w-3 h-3 ml-auto shrink-0 transition-transform', {
            'rotate-180': !collapsed,
          })}
          aria-hidden="true"
        />
      </button>
      {!collapsed && (
        <ul className="px-2 pb-1.5 space-y-1">
          {tree.nodes.map((node) => (
            <TaskNode
              key={node.taskId}
              node={node}
              showActivities={displayContract.activityDetail}
            />
          ))}
        </ul>
      )}
    </div>
  );
}
