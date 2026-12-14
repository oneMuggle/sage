/**
 * 工具调用按类别连续分组（2026-12-14，UI 优化 P0-5）。
 *
 * 对标 ZCode execute/changes-tool-call-grouping：
 * - 连续的非只读 Shell（bash/terminal/run_shell/repl/runtime_exec）→ execute 组
 * - 连续的写/改文件（write_file/edit_file/apply_patch）→ changes 组
 * - 连续的只读探索（read_file/list_dir/grep_search/glob_search/glob）→ explore 组
 * - 单条不成组；特殊调用（审批拦截/图像/媒体/产物 chip/子代理委派）永远逐条
 *   展示，并打断连续分组（"审批不聚合"）。
 */
import type { Artifact } from '../../features/artifacts/artifactApi';
import type { ToolCall } from '../../shared/lib/store';

import { inferToolStatus } from './toolRenderers/toolStatus';

export type ToolCallCategory = 'explore' | 'execute' | 'changes';

export interface ToolCallRunItem {
  tc: ToolCall;
  idx: number;
}

export type ToolCallRun =
  | { kind: 'single'; key: string; tc: ToolCall; idx: number }
  | { kind: 'group'; key: string; category: ToolCallCategory; items: ToolCallRunItem[] };

export type ToolRunStatus = 'running' | 'waiting' | 'error' | 'aborted' | 'success';

const EXPLORE_TOOLS = new Set(['read_file', 'list_dir', 'grep_search', 'glob_search', 'glob']);
const EXECUTE_TOOLS = new Set(['bash', 'terminal', 'run_shell', 'repl', 'runtime_exec']);
const CHANGES_TOOLS = new Set(['write_file', 'edit_file', 'apply_patch']);

export function classifyToolCallCategory(name: string): ToolCallCategory | null {
  if (EXECUTE_TOOLS.has(name)) return 'execute';
  if (CHANGES_TOOLS.has(name)) return 'changes';
  if (EXPLORE_TOOLS.has(name)) return 'explore';
  return null;
}

export function isUngroupableToolCall(
  tc: ToolCall,
  artifactsByToolCall?: Record<string, Artifact[]>,
): boolean {
  return (
    Boolean(tc.metadata?.blockReason) ||
    Boolean(tc.metadata?.imageData) ||
    Boolean(tc.metadata?.mediaRefs?.length) ||
    Boolean(tc.metadata?.richMedia?.length) ||
    Boolean(tc.id && artifactsByToolCall?.[tc.id]?.length) ||
    tc.name === 'agent' ||
    tc.name === 'dispatch_subagents' ||
    tc.name.startsWith('subagent:')
  );
}

export function summarizeRunStatus(items: readonly ToolCallRunItem[]): ToolRunStatus {
  // 注：inferToolStatus 不产出 'waiting' —— 等待审批由组件层按 permissionState
  // 的 pendingBySession 精确匹配后覆盖（见 ToolRunGroupCard）。
  const statuses = items.map(({ tc }) => inferToolStatus(tc));
  if (statuses.includes('running')) return 'running';
  if (statuses.includes('error')) return 'error';
  if (statuses.includes('aborted')) return 'aborted';
  return 'success';
}

export function buildToolCallRuns(
  toolCalls: readonly ToolCall[],
  artifactsByToolCall?: Record<string, Artifact[]>,
): ToolCallRun[] {
  const runs: ToolCallRun[] = [];
  let pending: { category: ToolCallCategory; items: ToolCallRunItem[] } | null = null;

  const flush = () => {
    if (!pending) return;
    const { category, items } = pending;
    pending = null;
    if (items.length >= 2) {
      runs.push({ kind: 'group', key: `group-${items[0].idx}-${category}`, category, items });
    } else {
      for (const it of items) {
        runs.push({ kind: 'single', key: `single-${it.idx}`, tc: it.tc, idx: it.idx });
      }
    }
  };

  toolCalls.forEach((tc, idx) => {
    const category = isUngroupableToolCall(tc, artifactsByToolCall)
      ? null
      : classifyToolCallCategory(tc.name);
    if (category === null) {
      flush();
      runs.push({ kind: 'single', key: `single-${idx}`, tc, idx });
      return;
    }
    if (pending && pending.category !== category) flush();
    if (!pending) pending = { category, items: [] };
    pending.items.push({ tc, idx });
  });
  flush();
  return runs;
}
