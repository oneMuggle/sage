// src/widgets/chat/toolRenderers/toolDisclosureStore.ts
//
// 工具卡折叠的「用户记忆」—— 按 tool_call_id 记住用户的手动展开/收起选择
// （2026-12-18，round5 P1-2）。模块级 zustand store，有界 LRU（200 条）防长会话
// 无界增长；不持久化到磁盘（刷新页面后的默认折叠由 defaultCollapsed/状态决定）。
import { create } from 'zustand';

import { MAX_DISCLOSURE_OVERRIDES } from './toolDisclosure';

export interface ToolDisclosureStoreState {
  /** tool_call_id → 用户手动选择（true = 展开） */
  overrides: Record<string, boolean>;
  /** LRU 顺序（旧 → 新） */
  order: string[];
  setOverride: (callId: string, open: boolean) => void;
  clear: () => void;
}

export const useToolDisclosureStore = create<ToolDisclosureStoreState>((set) => ({
  overrides: {},
  order: [],
  setOverride: (callId, open) =>
    set((prev) => {
      if (!callId) return prev;
      const overrides = { ...prev.overrides, [callId]: open };
      const order = [...prev.order.filter((id) => id !== callId), callId];
      while (order.length > MAX_DISCLOSURE_OVERRIDES) {
        const oldest = order.shift();
        if (oldest !== undefined) delete overrides[oldest];
      }
      return { overrides, order };
    }),
  clear: () => set({ overrides: {}, order: [] }),
}));
