/**
 * 子智能体目录树 — 纯函数 + 类型。
 *
 * 把 TaskBoardState 转为 UI 展示所需的树形条目：
 * - 每个任务一条 SubagentCatalogEntry
 * - 按 parent_task_id 建立父子关系
 * - 运行时耗时由调用方（组件）用 tick 刷新
 */
import type { TaskBoardState } from '../../features/send-message/chatStreamStore';
import type { TaskStatusEvent } from '../../shared/api';

export type CatalogEntryStatus = 'running' | 'done' | 'failed' | 'queued' | 'cancelled';

export interface SubagentCatalogEntry {
  taskId: string;
  agentId: string;
  agentName: string;
  goal: string;
  status: CatalogEntryStatus;
  usedTokens?: number;
  /** 固定耗时（任务结束时记录）。运行中任务应使用 runningSince + tick。 */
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
