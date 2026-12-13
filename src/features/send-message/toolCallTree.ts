/**
 * 委派工具卡 → 子代理活动嵌套树（P2-2，2026-12-12）。
 *
 * 对标 deepseek-harness ``ToolCallTree``：把 ``parent_tool_call_id`` 命中的
 * 子任务折叠为树节点（子任务 → 活动叶子），按事件时间排序，子任务数 /
 * 活动数设上限（超出显式省略计数）。深度天然固定两级（委派 → 子任务 →
 * 活动），无需深度遍历参数；父链环检测仅为「task_id 与工具调用 id 撞车」
 * 这类自环的防御性兜底（正常数据无环）。纯函数，不改事件契约。
 */
import type { SubagentLiveEvent, SubagentLiveState, TaskPlanItem } from '../../shared/api/types';

import {
  deriveTurnPhase,
  isActivityLive,
  projectAgentActivity,
  type AgentActivityItem,
  type AgentTurnPhase,
} from './activityProjection';

/** 单次委派展示的子任务上限（最新优先；超出记 omittedNodes）。 */
export const MAX_TREE_CHILDREN = 8;

/** 单子任务展示的活动上限默认值（尾部保留；超出记 omittedActivities）。
 *
 * 默认 10 时"另有 N 条未展示"真实可达；调用方可按展示档位传更大值
 * （verbose=20 与活动投影硬上限 MAX_ACTIVITY_ITEMS 对齐 —— 该档位下
 * 省略分支只在投影自身截断前可达，属有意取舍）。
 */
export const MAX_TREE_ACTIVITIES = 10;

export interface SubagentTreeNode {
  taskId: string;
  agentId: string;
  goal: string;
  phase: AgentTurnPhase;
  live: boolean;
  activities: AgentActivityItem[];
  omittedActivities: number;
}

export interface SubagentTreeResult {
  nodes: SubagentTreeNode[];
  omittedNodes: number;
}

/** 规范化上限参数（最小 1；非法值回落默认）。 */
function clampLimit(value: number | undefined, fallback: number): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) return fallback;
  return Math.max(1, Math.trunc(value));
}

/**
 * 父链环检测：返回环路径（首尾相同）或 null。
 *
 * 只沿 ``parentOf`` 内存在的键走（外部引用视为已满足），原型污染由
 * ``hasOwnProperty`` 挡住。当前接线中所有候选都指向同一个外部工具调用
 * id（不是 ``parentOf`` 的键），故实际只能兜底「task_id 与工具调用 id
 * 撞车」这类自环；未来采集真实多级父子关系时此函数可直接复用。
 */
export function findParentCycle(
  parentOf: Record<string, string | null | undefined>,
): string[] | null {
  const WHITE = 0;
  const GRAY = 1;
  const BLACK = 2;
  const color = new Map<string, number>();
  const stack: string[] = [];

  const parentOfNode = (node: string): string | null => {
    const parent = parentOf[node];
    return parent && Object.prototype.hasOwnProperty.call(parentOf, parent) ? parent : null;
  };

  const visit = (node: string): string[] | null => {
    color.set(node, GRAY);
    stack.push(node);
    const parent = parentOfNode(node);
    if (parent) {
      const parentColor = color.get(parent) ?? WHITE;
      if (parentColor === GRAY) {
        const start = stack.indexOf(parent);
        return [...stack.slice(start >= 0 ? start : 0), parent];
      }
      if (parentColor === WHITE) {
        const found = visit(parent);
        if (found) return found;
      }
    }
    stack.pop();
    color.set(node, BLACK);
    return null;
  };

  for (const node of Object.keys(parentOf)) {
    if ((color.get(node) ?? WHITE) === WHITE) {
      const found = visit(node);
      if (found) return found;
    }
  }
  return null;
}

/**
 * 构建单次委派下的子任务活动树。
 *
 * - 只收 ``events`` 中存在 ``parent_tool_call_id === parentToolCallId`` 的任务；
 * - 节点按命中事件的 ts 升序；超出 ``maxChildren`` 取最新并记 ``omittedNodes``；
 * - 活动走中央投影后取尾部 ``maxActivities`` 条，超出记 ``omittedActivities``；
 * - 成环（防御）节点跳过。
 */
export function buildSubagentToolTree(input: {
  parentToolCallId?: string | null;
  live?: Record<string, SubagentLiveState> | null;
  plan?: readonly TaskPlanItem[] | null;
  maxChildren?: number;
  maxActivities?: number;
}): SubagentTreeResult {
  const empty: SubagentTreeResult = { nodes: [], omittedNodes: 0 };
  const parentId = input.parentToolCallId;
  if (!parentId || !input.live) return empty;
  const maxChildren = clampLimit(input.maxChildren, MAX_TREE_CHILDREN);
  const maxActivities = clampLimit(input.maxActivities, MAX_TREE_ACTIVITIES);
  const planById = new Map((input.plan ?? []).map((item) => [item.task_id, item]));

  const parentOf: Record<string, string | null | undefined> = {};
  const candidates: Array<{
    taskId: string;
    state: SubagentLiveState;
    ts: number;
    matched: SubagentLiveEvent;
  }> = [];
  for (const [taskId, state] of Object.entries(input.live)) {
    if (!state || !Array.isArray(state.events) || state.events.length === 0) continue;
    const matched = state.events.find((event) => event.parent_tool_call_id === parentId);
    if (!matched) continue;
    parentOf[taskId] = parentId;
    candidates.push({
      taskId,
      state,
      ts: typeof matched.ts === 'number' ? matched.ts : 0,
      matched,
    });
  }
  if (candidates.length === 0) return empty;

  const cycle = findParentCycle(parentOf);
  const cycleNodes = new Set(cycle ?? []);

  let nodes: SubagentTreeNode[] = candidates
    .filter((candidate) => !cycleNodes.has(candidate.taskId))
    .sort((left, right) => left.ts - right.ts)
    .map(({ taskId, state, matched }) => {
      const projected = projectAgentActivity(state.events);
      const activities = projected.slice(-maxActivities);
      const planItem = planById.get(taskId);
      const phase = deriveTurnPhase(state.events);
      return {
        taskId,
        // 回落取「命中事件」而非首事件：环形缓冲首条可能是更早的、字段
        // 为空的历史事件（排序同样用命中事件）。
        agentId: planItem?.agent_id || matched.agent_id || 'subagent',
        goal: planItem?.goal || matched.goal || '',
        phase,
        live: isActivityLive(phase),
        activities,
        omittedActivities: Math.max(0, projected.length - activities.length),
      };
    });

  const omittedNodes = Math.max(0, nodes.length - maxChildren);
  if (omittedNodes > 0) {
    nodes = nodes.slice(-maxChildren);
  }
  return { nodes, omittedNodes };
}
