/**
 * 工具卡状态模型（2026-12-06，工具卡展示重构 M2/M3；2026-12-19 P1-1 迁入结构化信封）。
 *
 * - `inferToolStatus`：P1-1 起统一经 `shared/lib/toolCallEnvelope.parseToolError`
 *   判定 —— 类型化错误（`error_info` / `error{code}` / `error_code`）优先，遗留
 *   结构化信号与字符串启发式兜底；
 * - `errorSummary`：失败卡折叠行的一行错误摘要（类型化 message，160 截断）；
 * - `isToolAwaitingApproval` / `useToolStatus`：按 `tool_call_id` 匹配
 *   挂起审批，工具卡显示「等待审批」而非干等 spinner。
 */
import { usePermissionState } from '../../../entities/permission/permissionState';
import type { ToolCall } from '../../../shared/lib/store';
import {
  parseStructuredToolResult,
  parseToolError,
  toolErrorSummary,
} from '../../../shared/lib/toolCallEnvelope';

export type ToolStatus = 'running' | 'waiting' | 'success' | 'error' | 'aborted';

/** 兼容旧导出：结构化结果解析（实现迁到 shared/lib/toolCallEnvelope.ts）。 */
export const parseStructuredResult = parseStructuredToolResult;

/**
 * 推断工具调用状态。类型化错误优先（P1-1），遗留结构化信号与字符串启发式
 * 统一收口在 `parseToolError`：
 * 1. `metadata.aborted` → aborted（流结束未返回结果，优先于 running）；
 * 2. `result === undefined` → running；
 * 3. `parseToolError(tc)` 非空 → error；
 * 4. 否则 success。
 */
export function inferToolStatus(tc: ToolCall): ToolStatus {
  // 2026-12-08：流结束时仍未返回结果的调用由 finishStream 标记 aborted ——
  // 优先级高于 running，避免用户中止后工具卡永久 spinner。
  if (tc.metadata?.aborted === true) return 'aborted';
  if (tc.result === undefined) return 'running';
  if (parseToolError(tc)) return 'error';
  return 'success';
}

/** 失败卡的一行错误摘要（类型化 message 优先）；非失败返回 null。 */
export function errorSummary(tc: ToolCall): string | null {
  // 与 inferToolStatus 的优先序一致：aborted / 无结果不产摘要。
  if (tc.result === undefined || tc.metadata?.aborted === true) return null;
  return toolErrorSummary(parseToolError(tc));
}

export interface PendingApprovalLike {
  tool_call_id?: string;
}

/** 按 tool_call_id 精确匹配挂起审批（旧后端无该字段 → 不匹配）。 */
export function isToolAwaitingApproval(
  toolCallId: string | undefined,
  pendingBySession: Record<string, PendingApprovalLike | undefined>,
): boolean {
  if (!toolCallId) return false;
  return Object.values(pendingBySession).some((request) => request?.tool_call_id === toolCallId);
}

/** 工具卡状态：挂起审批优先于 running（结果未到达前的等待期）。 */
export function useToolStatus(tc: ToolCall): ToolStatus {
  const awaiting = usePermissionState((s) => isToolAwaitingApproval(tc.id, s.pendingBySession));
  return awaiting ? 'waiting' : inferToolStatus(tc);
}
