/**
 * 子智能体目录树组件（M1）。
 *
 * 会话头部右侧的 Popover 按钮，展示当前编排 run 中所有子智能体任务：
 * - 触发按钮显示 Network 图标 + 运行中数量角标
 * - 展开后显示树形列表：状态点（pulsing/绿/红/灰）+ agent 名 + 目标摘要 + token/耗时
 * - 运行中任务耗时每秒刷新（局部 tick state，不触发 chatStreamStore 全局 re-render）
 * - 无编排任务时不渲染
 *
 * 注意：纯函数/类型与 React 组件同文件，避免与 Windows 大小写不敏感文件系统
 * 冲突（原 `subagentCatalog.ts` + `SubagentCatalog.tsx` 同目录会 Windows 编译失败）。
 */
import * as Popover from '@radix-ui/react-popover';
import { Network } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';

import { useChatStreamStore } from '../../features/send-message/chatStreamStore';
import type { TaskBoardState } from '../../features/send-message/chatStreamStore';
import type { TaskStatusEvent } from '../../shared/api';
import { useStore } from '../../shared/lib/store';

// ---------------------------------------------------------------------------
// 纯函数 + 类型（与 React 组件同文件，避免大小写冲突）
// ---------------------------------------------------------------------------

export type CatalogEntryStatus = 'running' | 'done' | 'failed' | 'queued' | 'cancelled';

export interface SubagentCatalogEntry {
  taskId: string;
  agentId: string;
  agentName: string;
  goal: string;
  status: CatalogEntryStatus;
  usedTokens?: number;
  /** 固定耗时（任务结束时记录）。运行中任务使用 runningSince + tick。 */
  durationMs?: number;
  /** 任务开始时间戳，运行中时用于实时计算耗时。 */
  runningSince?: number;
  liveStep?: string | null;
  depth: number;
  parentTaskId?: string;
  error?: string | null;
  children: SubagentCatalogEntry[];
}

export const AGENT_LABEL: Record<string, string> = {
  primary: '主助手',
  researcher: '研究助手',
  coder: '编码助手',
  memory_manager: '记忆管理',
};

function resolveStatus(statusEvent: TaskStatusEvent | undefined): CatalogEntryStatus {
  switch (statusEvent?.status) {
    case 'running':
      return 'running';
    case 'done':
      return 'done';
    case 'failed':
      return 'failed';
    case 'cancelled':
      return 'cancelled';
    case 'queued':
    case 'paused':
    case 'skipped':
      return 'queued';
    default:
      return 'queued';
  }
}

/** 从 TaskBoardState 构建目录树。board 为 null/无 plan 时返回空数组。 */
export function buildCatalogEntries(board: TaskBoardState | null): SubagentCatalogEntry[] {
  if (!board?.plan?.length) return [];

  const entries = new Map<string, SubagentCatalogEntry>();

  for (const item of board.plan) {
    const statusEvent = board.statuses?.[item.task_id];
    const live = board.live?.[item.task_id];

    entries.set(item.task_id, {
      taskId: item.task_id,
      agentId: item.agent_id,
      agentName: AGENT_LABEL[item.agent_id] ?? item.agent_id,
      goal: item.goal,
      status: resolveStatus(statusEvent),
      usedTokens: statusEvent?.used_tokens,
      durationMs: statusEvent?.duration_ms,
      runningSince: statusEvent?.status === 'running' ? statusEvent.runningSince : undefined,
      liveStep: live?.liveStep ?? null,
      depth: item.depth ?? 0,
      parentTaskId: item.parent_task_id ?? undefined,
      error: statusEvent?.error ?? null,
      children: [],
    });
  }

  const roots: SubagentCatalogEntry[] = [];
  for (const entry of entries.values()) {
    if (entry.parentTaskId && entries.has(entry.parentTaskId)) {
      entries.get(entry.parentTaskId)!.children.push(entry);
    } else {
      roots.push(entry);
    }
  }

  return roots;
}

const STATUS_ORDER: Record<CatalogEntryStatus, number> = {
  running: 0,
  queued: 1,
  done: 2,
  failed: 3,
  cancelled: 4,
};

/** 把树扁平化为显示列表（DFS，运行中优先）。 */
export function flattenCatalogTree(roots: SubagentCatalogEntry[]): SubagentCatalogEntry[] {
  const result: SubagentCatalogEntry[] = [];
  const walk = (nodes: SubagentCatalogEntry[]) => {
    const sorted = [...nodes].sort((a, b) => STATUS_ORDER[a.status] - STATUS_ORDER[b.status]);
    for (const node of sorted) {
      result.push(node);
      if (node.children.length) walk(node.children);
    }
  };
  walk(roots);
  return result;
}

/** 格式化毫秒数为可读字符串。 */
export function formatDuration(ms: number | undefined | null): string {
  if (!ms || ms <= 0) return '';
  if (ms < 1000) return '<1s';
  const sec = Math.floor(ms / 1000);
  if (sec < 60) return `${sec}s`;
  const min = Math.floor(sec / 60);
  const rem = sec % 60;
  return `${min}m${rem > 0 ? ` ${rem}s` : ''}`;
}

// ---------------------------------------------------------------------------
// React 组件
// ---------------------------------------------------------------------------

function useCatalogEntries(board?: TaskBoardState | null) {
  const sid = useStore((state) => state.currentSessionId);
  const storeBoard = useChatStreamStore((state) =>
    sid ? (state.sessions[sid]?.taskBoard ?? null) : null,
  );
  // 2026-12-08：优先消费调用方传入的 effectiveTaskBoard（canonical 兜底板）。
  const taskBoard = board !== undefined ? board : storeBoard;
  return useMemo(() => buildCatalogEntries(taskBoard), [taskBoard]);
}

const STATUS_DOT: Record<SubagentCatalogEntry['status'], string> = {
  running: 'bg-accent animate-pulse',
  done: 'bg-green-500',
  failed: 'bg-red-500',
  queued: 'bg-gray-400',
  cancelled: 'bg-gray-400 opacity-50',
};

function CatalogRow({ entry }: { entry: SubagentCatalogEntry }) {
  const isRunning = entry.status === 'running';
  const elapsed =
    isRunning && entry.runningSince ? Date.now() - entry.runningSince : (entry.durationMs ?? 0);

  return (
    <div
      data-testid="catalog-row"
      data-status={entry.status}
      className="flex items-start gap-2 px-3 py-2 text-xs"
      style={{ paddingLeft: `${12 + entry.depth * 16}px` }}
    >
      <span className={`mt-1 w-1.5 h-1.5 rounded-full flex-shrink-0 ${STATUS_DOT[entry.status]}`} />

      <div className="flex-1 min-w-0">
        <div className="flex items-center gap-1.5">
          <span className="font-medium text-text truncate">{entry.agentName}</span>
          {entry.status === 'failed' && (
            <span className="text-red-500 text-ui-2xs shrink-0">失败</span>
          )}
        </div>
        <div className="truncate text-ui-2xs text-text-muted" title={entry.goal}>
          {entry.goal}
        </div>
        <div className="flex items-center gap-2 mt-0.5 text-ui-2xs text-text-muted">
          {entry.usedTokens != null && entry.usedTokens > 0 && (
            <span>{(entry.usedTokens / 1000).toFixed(1)}k tok</span>
          )}
          {elapsed > 0 && <span>{formatDuration(elapsed)}</span>}
          {isRunning && entry.liveStep && (
            <span className="text-primary truncate max-w-32" title={entry.liveStep}>
              {entry.liveStep}
            </span>
          )}
          {entry.status === 'failed' && entry.error && (
            <span className="text-red-400 truncate max-w-40" title={entry.error}>
              {entry.error}
            </span>
          )}
        </div>
      </div>
    </div>
  );
}

export interface SubagentCatalogProps {
  /** 2026-12-08：effectiveTaskBoard（canonical 兜底板）；缺省回落 store。 */
  board?: TaskBoardState | null;
}

export function SubagentCatalog({ board }: SubagentCatalogProps = {}) {
  const entries = useCatalogEntries(board);

  const hasRunning = useMemo(
    () => flattenCatalogTree(entries).some((e) => e.status === 'running'),
    [entries],
  );

  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!hasRunning) return;
    const id = setInterval(() => setTick((t) => t + 1), 1000);
    return () => clearInterval(id);
  }, [hasRunning]);

  if (!entries.length) return null;

  const flat = flattenCatalogTree(entries);
  const runningCount = flat.filter((e) => e.status === 'running').length;
  const doneCount = flat.filter((e) => e.status === 'done').length;
  void tick;

  return (
    <Popover.Root>
      <Popover.Trigger asChild>
        <button
          type="button"
          data-testid="subagent-catalog-trigger"
          className="relative inline-flex items-center gap-1 px-2 py-1 text-ui-xs border rounded-radius-sm border-border text-text-secondary hover:bg-bg-hover transition-colors"
          title="子智能体目录"
        >
          <Network className="w-3.5 h-3.5" />
          <span>智能体</span>
          {runningCount > 0 && (
            <span className="absolute -top-1.5 -right-1.5 min-w-4 h-4 px-0.5 rounded-full bg-accent text-white text-ui-2xs font-bold flex items-center justify-center leading-none">
              {runningCount}
            </span>
          )}
        </button>
      </Popover.Trigger>

      <Popover.Portal>
        <Popover.Content
          side="bottom"
          align="end"
          sideOffset={6}
          className="w-96 max-h-80 overflow-y-auto rounded-radius-md border border-border bg-surface shadow-lg z-50"
          data-testid="subagent-catalog-popover"
          onCloseAutoFocus={(e) => e.preventDefault()}
        >
          <div className="sticky top-0 px-3 py-2 border-b border-border bg-surface flex items-center justify-between text-xs">
            <span className="font-medium text-text">子智能体</span>
            <span className="text-text-muted">
              {doneCount}/{flat.length} 完成
              {runningCount > 0 && (
                <span className="text-accent ml-1">· {runningCount} 运行中</span>
              )}
            </span>
          </div>

          <div className="py-1">
            {flat.map((entry) => (
              <CatalogRow key={entry.taskId} entry={entry} />
            ))}
          </div>
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}
