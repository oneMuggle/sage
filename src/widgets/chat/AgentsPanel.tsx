/**
 * AgentsPanel — RightPanel "智能体" Tab 内容。
 * 展示当前编排 run 的所有子智能体任务状态、耗时、token 用量和实时步骤。
 * 复用 SubagentCatalog 的树构建逻辑，但渲染为持久面板（非 Popover）。
 */
import { Network } from 'lucide-react';
import { useEffect, useState } from 'react';

import {
  useChatStreamStore,
  type TaskBoardState,
} from '../../features/send-message/chatStreamStore';
import { useStore } from '../../shared/lib/store';

import {
  buildCatalogEntries,
  flattenCatalogTree,
  type SubagentCatalogEntry,
} from './SubagentCatalog';

function formatTokens(tokens: number | undefined): string {
  if (!tokens) return '';
  if (tokens < 1000) return `${tokens}`;
  return `${(tokens / 1000).toFixed(1)}k`;
}

function formatElapsed(ms: number | undefined, runningSince?: number): string {
  if (runningSince) {
    const elapsed = Date.now() - runningSince;
    return formatMs(elapsed);
  }
  if (ms && ms > 0) return formatMs(ms);
  return '';
}

function formatMs(ms: number): string {
  if (ms < 1000) return '<1s';
  if (ms < 60_000) return `${(ms / 1000).toFixed(0)}s`;
  const min = Math.floor(ms / 60_000);
  const sec = Math.round((ms % 60_000) / 1000);
  return `${min}m ${sec}s`;
}

const STATUS_DOT_CLASS: Record<string, string> = {
  running: 'bg-info animate-pulse',
  done: 'bg-success',
  failed: 'bg-error',
  queued: 'bg-text-muted',
  cancelled: 'bg-text-muted',
};

function EntryRow({ entry }: { entry: SubagentCatalogEntry }) {
  const dotClass = STATUS_DOT_CLASS[entry.status] ?? 'bg-text-muted';
  const elapsed = formatElapsed(entry.durationMs, entry.runningSince);
  const tokens = formatTokens(entry.usedTokens);

  return (
    <div
      className="flex flex-col gap-0.5 py-1.5 px-2 hover:bg-bg-hover rounded transition-colors"
      style={{ paddingLeft: `${8 + entry.depth * 14}px` }}
      data-testid="agents-panel-entry"
    >
      <div className="flex items-center gap-1.5">
        <span className={`inline-block w-2 h-2 rounded-full shrink-0 ${dotClass}`} />
        <span className="text-ui-sm font-medium truncate">{entry.agentName}</span>
        {elapsed && (
          <span className="text-ui-2xs text-text-muted tabular-nums shrink-0">{elapsed}</span>
        )}
        {tokens && (
          <span className="text-ui-2xs text-text-muted tabular-nums shrink-0">{tokens} tok</span>
        )}
      </div>
      {entry.goal && <p className="text-ui-xs text-text-secondary truncate pl-3.5">{entry.goal}</p>}
      {entry.liveStep && entry.status === 'running' && (
        <p className="text-ui-2xs text-info truncate pl-3.5 italic">{entry.liveStep}</p>
      )}
      {entry.error && entry.status === 'failed' && (
        <p className="text-ui-2xs text-error truncate pl-3.5">{entry.error}</p>
      )}
    </div>
  );
}

export interface AgentsPanelProps {
  /** 2026-12-08：RightPanel 传入的 effectiveTaskBoard（canonical 兜底板）。 */
  board?: TaskBoardState | null;
}

export function AgentsPanel({ board }: AgentsPanelProps = {}) {
  const sessionId = useStore((s) => s.currentSessionId);
  const storeBoard = useChatStreamStore((s) => {
    if (!sessionId) return null;
    return s.sessions[sessionId]?.taskBoard ?? null;
  });
  const taskBoard = board !== undefined ? board : storeBoard;

  const [tick, setTick] = useState(0);
  useEffect(() => {
    const hasRunning = taskBoard?.plan?.some(
      (p) => taskBoard.statuses?.[p.task_id]?.status === 'running',
    );
    if (!hasRunning) return;
    const id = setInterval(() => setTick((t) => t + 1), 1000);
    return () => clearInterval(id);
  }, [taskBoard]);

  const roots = buildCatalogEntries(taskBoard);
  const flat = flattenCatalogTree(roots);

  const total = flat.length;
  const done = flat.filter((e) => e.status === 'done').length;
  const running = flat.filter((e) => e.status === 'running').length;
  const failed = flat.filter((e) => e.status === 'failed').length;
  const totalTokens = flat.reduce((sum, e) => sum + (e.usedTokens ?? 0), 0);

  if (!total) {
    return (
      <div className="flex flex-col items-center justify-center gap-2 py-12 text-text-muted text-ui-sm">
        <Network className="w-5 h-5" />
        <span>暂无智能体任务</span>
      </div>
    );
  }

  return (
    <div className="flex flex-col h-full" data-testid="agents-panel">
      {/* 统计头 */}
      <div className="flex items-center gap-3 px-3 py-2 border-b border-border text-ui-xs text-text-muted shrink-0">
        <span>
          {done}/{total} 完成
        </span>
        {running > 0 && <span className="text-info">{running} 运行中</span>}
        {failed > 0 && <span className="text-error">{failed} 失败</span>}
        {totalTokens > 0 && <span className="tabular-nums">{formatTokens(totalTokens)} tok</span>}
        {/* tick 驱动运行中 entry 刷新 */}
        <span className="hidden">{tick}</span>
      </div>

      {/* 任务列表 */}
      <div className="flex-1 overflow-y-auto px-1 py-1">
        {flat.map((entry) => (
          <EntryRow key={entry.taskId} entry={entry} />
        ))}
      </div>
    </div>
  );
}
