/**
 * 工具卡状态模型（2026-12-06，工具卡展示重构 M2/M3）。
 *
 * 从 `ToolCallCard.tsx` 抽出的纯逻辑模块：
 * - `inferToolStatus`：结构化结果优先（`is_error` / `success=false` /
 *   `exit_code≠0` / `error` 非空），字符串启发式兜底保持既有行为；
 * - `errorSummary`：失败卡折叠行的一行错误摘要；
 * - `isToolAwaitingApproval` / `useToolStatus`：按 `tool_call_id` 匹配
 *   挂起审批，工具卡显示「等待审批」而非干等 spinner。
 */
import { usePermissionState } from '../../../entities/permission/permissionState';
import type { ToolCall } from '../../../shared/lib/store';

export type ToolStatus = 'running' | 'waiting' | 'success' | 'error' | 'aborted';

/**
 * 解析结构化结果：JSON 对象字符串或对象本身；否则 null。
 *
 * 单条 memo：同一结果在一次渲染链里会被 inferToolStatus / errorSummary /
 * buildToolEvidence 反复解析（大输出可达 MB 级），以最近一次 (string → parsed)
 * 缓存避免重复 JSON.parse。
 */
let lastStringResult: string | null = null;
let lastParsed: Record<string, unknown> | null = null;

export function parseStructuredResult(result: unknown): Record<string, unknown> | null {
  if (typeof result === 'object' && result !== null && !Array.isArray(result)) {
    return result as Record<string, unknown>;
  }
  if (typeof result !== 'string') return null;
  if (result === lastStringResult) return lastParsed;
  const trimmed = result.trim();
  let parsed: Record<string, unknown> | null = null;
  if (trimmed.startsWith('{')) {
    try {
      const value: unknown = JSON.parse(trimmed);
      if (typeof value === 'object' && value !== null && !Array.isArray(value)) {
        parsed = value as Record<string, unknown>;
      }
    } catch {
      parsed = null;
    }
  }
  lastStringResult = result;
  lastParsed = parsed;
  return parsed;
}

function pickExitCode(parsed: Record<string, unknown> | null): number | null {
  if (!parsed) return null;
  const raw = parsed.exit_code ?? parsed.exitCode;
  return typeof raw === 'number' && Number.isFinite(raw) ? raw : null;
}

const ERROR_STATUS_WORDS = new Set(['error', 'failed', 'failure']);

/**
 * 推断工具调用状态。结构化信号优先：
 * 1. `metadata.blockReason` → error；
 * 2. `is_error === true` / `success === false` / `exit_code ≠ 0` / 非空
 *    `error` / `status ∈ {error,failed,failure}` → error；
 * 3. 显式成功（`success === true` 或 `exit_code === 0`）→ success；
 * 4. 其余保持旧的字符串启发式（error:/failed/traceback）。
 * 5. `metadata.aborted` → aborted（流结束未返回结果，优先于 running）。
 */
export function inferToolStatus(tc: ToolCall): ToolStatus {
  // 2026-12-08：流结束时仍未返回结果的调用由 finishStream 标记 aborted ——
  // 优先级高于 running，避免用户中止后工具卡永久 spinner。
  if (tc.metadata?.aborted === true) return 'aborted';
  if (tc.result === undefined) return 'running';
  if (tc.metadata?.blockReason) return 'error';
  if (tc.metadata?.isError) return 'error';

  const parsed = parseStructuredResult(tc.result);
  if (parsed) {
    if (parsed.is_error === true || parsed.success === false) return 'error';
    const exitCode = pickExitCode(parsed);
    if (exitCode !== null && exitCode !== 0) return 'error';
    const error = parsed.error;
    if (typeof error === 'string' && error.trim() !== '') return 'error';
    const status = parsed.status;
    if (typeof status === 'string' && ERROR_STATUS_WORDS.has(status.toLowerCase())) {
      return 'error';
    }
    if (parsed.success === true || exitCode === 0) return 'success';
  }

  const r = typeof tc.result === 'string' ? tc.result.toLowerCase() : '';
  if (r.includes('error:') || r.includes('failed') || r.includes('traceback')) return 'error';
  return 'success';
}

const ERROR_SUMMARY_MAX_CHARS = 160;

/** 失败卡的一行错误摘要（结构化 error 优先，其次结果首行）；非失败返回 null。 */
export function errorSummary(tc: ToolCall): string | null {
  if (inferToolStatus(tc) !== 'error') return null;
  const parsed = parseStructuredResult(tc.result);
  // stderr 先于 message：bash 失败时 message 常是通用文案，stderr 才是真实原因。
  const candidates: unknown[] = [parsed?.error, parsed?.stderr, parsed?.message, tc.result];
  for (const candidate of candidates) {
    if (typeof candidate !== 'string') continue;
    const firstLine = candidate.trim().split('\n')[0]?.trim() ?? '';
    if (firstLine === '') continue;
    return firstLine.length > ERROR_SUMMARY_MAX_CHARS
      ? firstLine.slice(0, ERROR_SUMMARY_MAX_CHARS - 1) + '…'
      : firstLine;
  }
  return null;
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
