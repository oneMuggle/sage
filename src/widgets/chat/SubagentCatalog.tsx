/**
 * 子智能体目录树组件（M1）。
 *
 * 会话头部右侧的 Popover 按钮，展示当前编排 run 中所有子智能体任务：
 * - 触发按钮显示 Network 图标 + 运行中数量角标
 * - 展开后显示树形列表：状态点（pulsing/绿/红/灰）+ agent 名 + 目标摘要 + token/耗时
 * - 运行中任务耗时每秒刷新（局部 tick state，不触发 chatStreamStore 全局 re-render）
 * - 无编排任务时不渲染
 */
import * as Popover from '@radix-ui/react-popover';
import { Network } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';

import { useChatStreamStore } from '../../features/send-message/chatStreamStore';
import { useStore } from '../../shared/lib/store';

import {
  buildCatalogEntries,
  flattenCatalogTree,
  formatDuration,
  type SubagentCatalogEntry,
} from './subagentCatalog';

function useCatalogEntries() {
  const sid = useStore((state) => state.currentSessionId);
  const taskBoard = useChatStreamStore((state) =>
    sid ? (state.sessions[sid]?.taskBoard ?? null) : null,
  );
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

export function SubagentCatalog() {
  const entries = useCatalogEntries();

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
