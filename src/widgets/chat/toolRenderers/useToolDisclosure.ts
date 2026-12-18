// src/widgets/chat/toolRenderers/useToolDisclosure.ts
//
// 工具卡折叠状态机的 React 接线（2026-12-18，round5 P1-2）：
// - 初始状态 / 状态跃迁交给 toolDisclosure 纯函数；
// - 用户 toggle 时按 callId 记入 toolDisclosureStore（跨 remount 保留；仅 toggle
//   写 store —— mount 不再重复写入/扰动 LRU）；
// - 组件实例被复用于另一个 callId 时（Message 的 key 按 name+idx）渲染期重置为
//   新 call 的初始态（React「prop 变化时调整 state」模式），旧 call 的 open/override
//   不泄漏到新 call；
// - 大 body（isLargeToolBody）展开后延迟 DEFERRED_BODY_DELAY_MS 再挂载，收起即清。
import { useCallback, useEffect, useRef, useState } from 'react';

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
  const [trackedCallId, setTrackedCallId] = useState<string | undefined>(callId);
  // 大 body 延迟挂载就绪态（随 callId 变化一并重置，避免复用实例跳过占位期）。
  const [deferredReady, setDeferredReady] = useState(false);

  // 组件实例被复用、callId 变化时：渲染期重置为新 call 的初始态（官方
  // "adjusting state when a prop changes" 模式）。React 会在提交前立即重渲染，
  // 旧 call 的 open/userOverridden 不会泄漏到新 call。
  let current = state;
  if (trackedCallId !== callId) {
    current = initialToolDisclosureState(status, defaultCollapsed, savedOpen);
    setTrackedCallId(callId);
    setState(current);
    setDeferredReady(false);
  }

  // 最新状态 ref：toggle 需要基于最新 state 计算 next 并写 store（避免把
  // 副作用放进 setState updater）。
  const currentRef = useRef(current);
  currentRef.current = current;

  // 状态跃迁：waiting/error/aborted 自动展开；running|waiting → success 自动收起
  // （autoCollapseOnComplete 读 localStorage 配置，默认开；在 updater 外读一次）。
  useEffect(() => {
    const autoCollapseOnComplete = isAutoCollapseOnCompleteEnabled();
    setState((prev) => {
      const next = reduceToolDisclosure(
        prev,
        { type: 'status', status },
        { autoCollapseOnComplete },
      );
      currentRef.current = next;
      return next;
    });
  }, [status]);

  const toggle = useCallback(() => {
    const next = reduceToolDisclosure(currentRef.current, { type: 'toggle' });
    currentRef.current = next;
    setState(next);
    if (callId) {
      setOverride(callId, next.open);
    }
  }, [callId, setOverride]);

  // 大 body 延迟挂载：展开时启动 300ms timer；收起/卸载/callId 变化即清（并重置就绪态）。
  const largeBody = isLargeToolBody(tc);
  useEffect(() => {
    if (!current.open || !largeBody) {
      setDeferredReady(false);
      return;
    }
    setDeferredReady(false);
    const timer = setTimeout(() => setDeferredReady(true), DEFERRED_BODY_DELAY_MS);
    return () => clearTimeout(timer);
  }, [current.open, largeBody, callId]);

  return {
    open: current.open,
    toggle,
    bodyMounted: current.open && (!largeBody || deferredReady),
    bodyDeferredPending: current.open && largeBody && !deferredReady,
  };
}
