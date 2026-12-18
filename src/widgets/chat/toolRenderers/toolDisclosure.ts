/**
 * 工具卡折叠状态机（2026-12-18，round5 P1-2）。
 *
 * 纯逻辑（无 React / 无 IO），由 `useToolDisclosure` 驱动：
 * - 初始：用户记忆（savedOverride）优先；否则 running/waiting/error 自动展开，
 *   其余按 `defaultCollapsed`；
 * - 跃迁：waiting/error/aborted 自动展开；`running|waiting → success` 边沿自动收起
 *   （`autoCollapseOnComplete` 可配置，默认开）；用户手动 toggle 后
 *   `userOverridden=true`，后续状态跃迁不再覆盖；
 * - `isLargeToolBody(tc)` 判定大 payload，供 hook 延迟挂载 body。
 */
import type { ToolCall } from '../../../shared/lib/store';

import type { ToolStatus } from './toolStatus';

export interface ToolDisclosureState {
  open: boolean;
  userOverridden: boolean;
  lastStatus: ToolStatus;
}

export type ToolDisclosureEvent =
  | { type: 'toggle' }
  | { type: 'set'; open: boolean }
  | { type: 'status'; status: ToolStatus };

export interface ToolDisclosureOptions {
  autoCollapseOnComplete?: boolean;
}

/** 大 body 阈值（`tc.result` 序列化字符数）：超过则展开后延迟挂载 body。 */
export const LARGE_TOOL_BODY_CHARS = 8000;
/** 大 body 延迟挂载毫秒（ZCode ToolLayout 300ms 卸载思路）。 */
export const DEFERRED_BODY_DELAY_MS = 300;
/** 用户折叠记忆（overrides）容量上限（LRU 淘汰）。 */
export const MAX_DISCLOSURE_OVERRIDES = 200;
/** localStorage 键：工具完成后是否自动收起（'0'/'false' 关闭；默认开）。 */
export const AUTO_COLLAPSE_STORAGE_KEY = 'sage:toolCard:autoCollapseOnComplete';

export function isAutoCollapseOnCompleteEnabled(): boolean {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return true;
    const raw = window.localStorage.getItem(AUTO_COLLAPSE_STORAGE_KEY);
    if (raw === null) return true;
    const normalized = raw.trim().toLowerCase();
    return normalized !== '0' && normalized !== 'false';
  } catch {
    return true;
  }
}

/** 初始状态：savedOverride 优先；否则 running/waiting/error 自动展开，其余按默认折叠。 */
export function initialToolDisclosureState(
  status: ToolStatus,
  defaultCollapsed: boolean,
  savedOpen?: boolean,
): ToolDisclosureState {
  if (typeof savedOpen === 'boolean') {
    return { open: savedOpen, userOverridden: true, lastStatus: status };
  }
  if (status === 'running' || status === 'waiting' || status === 'error') {
    return { open: true, userOverridden: false, lastStatus: status };
  }
  return { open: !defaultCollapsed, userOverridden: false, lastStatus: status };
}

/** 状态机 reducer（纯函数）。用户 override 后状态跃迁只更新 lastStatus，不改 open。 */
export function reduceToolDisclosure(
  state: ToolDisclosureState,
  event: ToolDisclosureEvent,
  options: ToolDisclosureOptions = {},
): ToolDisclosureState {
  switch (event.type) {
    case 'toggle':
      return { ...state, open: !state.open, userOverridden: true };
    case 'set':
      return { ...state, open: event.open, userOverridden: true };
    case 'status': {
      const status = event.status;
      if (state.lastStatus === status) return state;
      const next: ToolDisclosureState = { ...state, lastStatus: status };
      if (state.userOverridden) return next;
      const autoCollapse = options.autoCollapseOnComplete ?? true;
      if (status === 'waiting' || status === 'error' || status === 'aborted') {
        // 等待审批 / 失败 / 中止 → 自动展开让用户看到原因
        next.open = true;
      } else if (
        status === 'success' &&
        (state.lastStatus === 'running' || state.lastStatus === 'waiting') &&
        autoCollapse
      ) {
        // running/waiting → success 边沿自动收起（可关）
        next.open = false;
      }
      return next;
    }
  }
}

/** `tc.result` 序列化后是否超过大 body 阈值。 */
export function isLargeToolBody(tc: ToolCall): boolean {
  const result = tc.result;
  if (typeof result === 'string') return result.length > LARGE_TOOL_BODY_CHARS;
  if (result === undefined || result === null) return false;
  try {
    return JSON.stringify(result).length > LARGE_TOOL_BODY_CHARS;
  } catch {
    return false;
  }
}
