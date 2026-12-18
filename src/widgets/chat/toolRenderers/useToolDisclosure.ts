// src/widgets/chat/toolRenderers/useToolDisclosure.ts
//
// 工具卡折叠状态机的 React 接线（2026-12-18，round5 P1-2）：
// - 初始状态 / 状态跃迁交给 toolDisclosure 纯函数；
// - 用户 toggle 后按 callId 记入 toolDisclosureStore（跨 remount 保留）；
// - 大 body（isLargeToolBody）展开后延迟 DEFERRED_BODY_DELAY_MS 再挂载，收起即清。
import { useCallback, useEffect, useState } from 'react';

import type { ToolCall } from '../../../shared/lib/store';

import {
  DEFERRED_BODY_DELAY_MS,
  initialToolDisclosureState,
  isAutoCollapseOnCompleteEnabled,
  isLargeToolBody,
  reduceToolDisclosure,
  type ToolDisclosureState,
} from './toolDisclosure';
import { useToolDisclosureStore } from './toolDisclosureStore';
import type { ToolStatus } from './toolStatus';

export interface UseToolDisclosureOptions {
  status: ToolStatus;
  defaultCollapsed?: boolean;
}

export interface ToolDisclosureHandle {
  /** 卡片当前是否展开 */
  open: boolean;
  /** 用户点击折叠/展开 */
  toggle: () => void;
  /** 是否挂载 body（open 且非大 body 或延迟已到） */
  bodyMounted: boolean;
  /** open 但大 body 的延迟挂载尚未到点（显示占位） */
  bodyDeferredPending: boolean;
}

export function useToolDisclosure(
  tc: ToolCall,
  { status, defaultCollapsed = false }: UseToolDisclosureOptions,
): ToolDisclosureHandle {
  const callId = tc.id;
  const savedOpen = useToolDisclosureStore((s) => (callId ? s.overrides[callId] : undefined));
  const setOverride = useToolDisclosureStore((s) => s.setOverride);

  const [state, setState] = useState<ToolDisclosureState>(() =>
    initialToolDisclosureState(status, defaultCollapsed, savedOpen),
  );

  // 状态跃迁：waiting/error/aborted 自动展开；running|waiting → success 自动收起
  // （autoCollapseOnComplete 读 localStorage 配置，默认开）。
  useEffect(() => {
    setState((prev) =>
      reduceToolDisclosure(
        prev,
        { type: 'status', status },
        { autoCollapseOnComplete: isAutoCollapseOnCompleteEnabled() },
      ),
    );
  }, [status]);

  const toggle = useCallback(() => {
    setState((prev) => reduceToolDisclosure(prev, { type: 'toggle' }));
  }, []);

  // 用户手动选择持久化（按 callId；无 id 的旧数据不持久化）。
  useEffect(() => {
    if (callId && state.userOverridden) {
      setOverride(callId, state.open);
    }
  }, [callId, state.userOverridden, state.open, setOverride]);

  // 大 body 延迟挂载：展开时启动 300ms timer；收起/卸载即清（并重置就绪态）。
  const largeBody = isLargeToolBody(tc);
  const [deferredReady, setDeferredReady] = useState(false);
  useEffect(() => {
    if (!state.open || !largeBody) {
      setDeferredReady(false);
      return;
    }
    const timer = setTimeout(() => setDeferredReady(true), DEFERRED_BODY_DELAY_MS);
    return () => clearTimeout(timer);
  }, [state.open, largeBody]);

  return {
    open: state.open,
    toggle,
    bodyMounted: state.open && (!largeBody || deferredReady),
    bodyDeferredPending: state.open && largeBody && !deferredReady,
  };
}
