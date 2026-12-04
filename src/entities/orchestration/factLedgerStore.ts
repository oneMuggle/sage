/**
 * 事实账本 Zustand store —— 复用 `laneBoardStore` 模式：
 * 不可变更新 + `getErrorMessage(error: unknown)` 兜底。
 *
 * 单一职责：封装 listFacts / factsStats 的远端调用与本地状态。
 * Panel 组件通过 selector 订阅所需字段，避免全量重渲染。
 */
import { create } from 'zustand';

import {
  factsStats,
  listFacts,
  type Fact,
  type FactListResponse,
  type FactStats,
  type ListFactsOptions,
} from '../../shared/api/factLedgerClient';

interface FactLedgerState {
  facts: Fact[];
  total: number;
  stats: FactStats | null;
  loading: boolean;
  error: string | null;
  /** 最近一次 load 的 scope；refresh() 沿用，避免用户切换 scope 后失效。 */
  scope: string | null;
  load: (opts?: ListFactsOptions) => Promise<void>;
  refresh: () => Promise<void>;
  loadStats: (scope?: string) => Promise<void>;
}

function getErrorMessage(error: unknown): string {
  if (error instanceof Error) return error.message;
  return String(error);
}

export const useFactLedgerStore = create<FactLedgerState>((set, get) => ({
  facts: [],
  total: 0,
  stats: null,
  loading: false,
  error: null,
  scope: null,

  async load(opts: ListFactsOptions = {}) {
    set({ loading: true, error: null, scope: opts.scope ?? null });
    try {
      const response: FactListResponse = await listFacts(opts);
      set({ facts: response.items, total: response.total, loading: false });
    } catch (error: unknown) {
      set({ facts: [], total: 0, loading: false, error: getErrorMessage(error) });
    }
  },

  async refresh() {
    const { scope } = get();
    const opts: ListFactsOptions = {};
    if (scope) opts.scope = scope;
    try {
      const response: FactListResponse = await listFacts(opts);
      set({ facts: response.items, total: response.total, error: null });
    } catch (error: unknown) {
      set({ error: getErrorMessage(error) });
    }
  },

  async loadStats(scope?: string) {
    try {
      const stats = await factsStats(scope);
      set({ stats, error: null });
    } catch (error: unknown) {
      // stats 是辅助展示 —— 失败置 null 降级，不阻断主列表渲染。
      set({ stats: null, error: getErrorMessage(error) });
    }
  },
}));
