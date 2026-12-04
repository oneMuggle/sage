/**
 * factLedgerStore 单元测试 —— mock 客户端，验证状态转移：
 * load() 成功 / 失败、refresh() 沿用 scope、loadStats() 降级 null。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { listFactsMock, factsStatsMock } = vi.hoisted(() => ({
  listFactsMock: vi.fn(),
  factsStatsMock: vi.fn(),
}));
vi.mock('../../../shared/api/factLedgerClient', () => ({
  listFacts: (...args: unknown[]) => listFactsMock(...args),
  factsStats: (...args: unknown[]) => factsStatsMock(...args),
}));

import { useFactLedgerStore } from '../factLedgerStore';

function resetStore() {
  useFactLedgerStore.setState({
    facts: [],
    total: 0,
    stats: null,
    loading: false,
    error: null,
    scope: null,
  });
}

describe('factLedgerStore', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    resetStore();
  });

  describe('load()', () => {
    it('成功：写入 facts + total，loading 回落 false', async () => {
      const items = [
        {
          fact_id: 'f1',
          scope: 's',
          subject: 'a',
          predicate: 'b',
          value: 'v',
          source: null,
          confidence: 1,
          status: 'active',
          valid_from: 0,
          valid_to: null,
          superseded_by: null,
          created_at: 0,
        },
      ];
      listFactsMock.mockResolvedValueOnce({ items, total: 1, limit: 200, offset: 0 });

      await useFactLedgerStore.getState().load({ scope: 's' });

      const state = useFactLedgerStore.getState();
      expect(state.facts).toEqual(items);
      expect(state.total).toBe(1);
      expect(state.loading).toBe(false);
      expect(state.error).toBeNull();
      expect(state.scope).toBe('s');
    });

    it('失败：清空 facts，error 写入 message', async () => {
      listFactsMock.mockRejectedValueOnce(new Error('network down'));

      await useFactLedgerStore.getState().load();

      const state = useFactLedgerStore.getState();
      expect(state.facts).toEqual([]);
      expect(state.total).toBe(0);
      expect(state.loading).toBe(false);
      expect(state.error).toBe('network down');
    });

    it('非 Error 异常也写入 error', async () => {
      listFactsMock.mockRejectedValueOnce('weird string');
      await useFactLedgerStore.getState().load();
      expect(useFactLedgerStore.getState().error).toBe('weird string');
    });

    it('loading 期间设为 true', async () => {
      let resolve: (v: unknown) => void = () => {};
      listFactsMock.mockReturnValueOnce(
        new Promise((r) => {
          resolve = r;
        }),
      );
      const p = useFactLedgerStore.getState().load();
      expect(useFactLedgerStore.getState().loading).toBe(true);
      resolve({ items: [], total: 0, limit: 200, offset: 0 });
      await p;
      expect(useFactLedgerStore.getState().loading).toBe(false);
    });
  });

  describe('refresh()', () => {
    it('沿用上次 load 的 scope', async () => {
      listFactsMock.mockResolvedValue({ items: [], total: 0, limit: 200, offset: 0 });
      await useFactLedgerStore.getState().load({ scope: 'sess-x' });
      await useFactLedgerStore.getState().refresh();
      expect(listFactsMock).toHaveBeenLastCalledWith({ scope: 'sess-x' });
    });

    it('无 scope 则不带 scope', async () => {
      listFactsMock.mockResolvedValue({ items: [], total: 0, limit: 200, offset: 0 });
      await useFactLedgerStore.getState().refresh();
      expect(listFactsMock).toHaveBeenLastCalledWith({});
    });

    it('失败不清空 facts，只写 error', async () => {
      listFactsMock.mockResolvedValueOnce({
        items: [
          {
            fact_id: 'f1',
            scope: 's',
            subject: 'a',
            predicate: 'b',
            value: 'v',
            source: null,
            confidence: 1,
            status: 'active',
            valid_from: 0,
            valid_to: null,
            superseded_by: null,
            created_at: 0,
          },
        ],
        total: 1,
        limit: 200,
        offset: 0,
      });
      await useFactLedgerStore.getState().load();
      listFactsMock.mockRejectedValueOnce(new Error('boom'));
      await useFactLedgerStore.getState().refresh();
      const state = useFactLedgerStore.getState();
      expect(state.facts).toHaveLength(1);
      expect(state.error).toBe('boom');
    });
  });

  describe('loadStats()', () => {
    it('成功写入 stats', async () => {
      const stats = { scope: 's', total: 5, active: 3, superseded: 1, contested: 1, retracted: 0 };
      factsStatsMock.mockResolvedValueOnce(stats);
      await useFactLedgerStore.getState().loadStats('s');
      expect(useFactLedgerStore.getState().stats).toEqual(stats);
      expect(useFactLedgerStore.getState().error).toBeNull();
    });

    it('失败降级 stats=null，写 error（不阻断主列表）', async () => {
      factsStatsMock.mockRejectedValueOnce(new Error('stats fail'));
      await useFactLedgerStore.getState().loadStats('s');
      const state = useFactLedgerStore.getState();
      expect(state.stats).toBeNull();
      expect(state.error).toBe('stats fail');
    });
  });
});
