/**
 * FactLedgerPanel 组件测试 —— mock store，验证：
 * - 初始渲染 + 关闭按钮 + 过滤器 chips
 * - contested 项高亮 + data-testid
 * - 过滤切换
 * - loading / error / empty 状态
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockLoad = vi.fn();
const mockLoadStats = vi.fn();

vi.mock('../../../entities/orchestration/factLedgerStore', () => ({
  useFactLedgerStore: (selector: (s: unknown) => unknown) => {
    const state = (globalThis as unknown as { __ledgerState: Record<string, unknown> })
      .__ledgerState;
    return selector(state);
  },
}));

import { FactLedgerPanel } from '../FactLedgerPanel';

type TestFact = {
  fact_id: string;
  scope: string;
  subject: string;
  predicate: string;
  value: string;
  source: string | null;
  confidence: number;
  status: 'active' | 'contested' | 'superseded' | 'retracted';
  valid_from: number;
  valid_to: number | null;
  superseded_by: string | null;
  created_at: number;
};

function makeFact(overrides: Partial<TestFact> = {}): TestFact {
  return {
    fact_id: 'f-1',
    scope: 's',
    subject: 'subj',
    predicate: 'pred',
    value: 'val',
    source: null,
    confidence: 0.9,
    status: 'active',
    valid_from: 1000,
    valid_to: null,
    superseded_by: null,
    created_at: 0,
    ...overrides,
  };
}

function setStoreState(state: Record<string, unknown>) {
  (globalThis as unknown as { __ledgerState: Record<string, unknown> }).__ledgerState = {
    facts: [],
    total: 0,
    stats: null,
    loading: false,
    error: null,
    scope: null,
    load: mockLoad,
    loadStats: mockLoadStats,
    ...state,
  };
}

describe('FactLedgerPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setStoreState({});
  });

  it('渲染标题与关闭按钮', () => {
    const onClose = vi.fn();
    render(<FactLedgerPanel scope="sess-1" onClose={onClose} />);
    expect(screen.getByTestId('fact-ledger-panel')).toBeInTheDocument();
    expect(screen.getByTestId('fact-ledger-close')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('fact-ledger-close'));
    expect(onClose).toHaveBeenCalledOnce();
  });

  it('初始调用 load + loadStats', () => {
    render(<FactLedgerPanel scope="sess-1" onClose={() => {}} />);
    expect(mockLoad).toHaveBeenCalledWith({ scope: 'sess-1', limit: 200 });
    expect(mockLoadStats).toHaveBeenCalledWith('sess-1');
  });

  it('contested 项高亮 + 特定 data-testid', () => {
    const contestedFact = makeFact({ fact_id: 'f-c', status: 'contested' });
    const activeFact = makeFact({ fact_id: 'f-a', status: 'active' });
    setStoreState({ facts: [activeFact, contestedFact] });

    render(<FactLedgerPanel onClose={() => {}} />);

    // contested 的 index 是「组内序号」—— 过滤切换后仍稳定。
    const contestedItem = screen.getByTestId('fact-ledger-item-contested-0');
    expect(contestedItem).toBeInTheDocument();
    expect(contestedItem.className).toContain('bg-bg-warning');
    expect(contestedItem).toHaveAttribute('data-fact-status', 'contested');
    expect(screen.getByTestId('fact-ledger-item-f-a')).toBeInTheDocument();
  });

  it('过滤器：点击「矛盾」只显示 contested', () => {
    setStoreState({
      facts: [
        makeFact({ fact_id: 'a', status: 'active' }),
        makeFact({ fact_id: 'c', status: 'contested' }),
      ],
    });
    render(<FactLedgerPanel onClose={() => {}} />);

    fireEvent.click(screen.getByTestId('fact-ledger-filter-contested'));
    expect(screen.getByTestId('fact-ledger-item-contested-0')).toBeInTheDocument();
    expect(screen.queryByTestId('fact-ledger-item-a')).not.toBeInTheDocument();
  });

  it('loading 态显示加载指示', () => {
    setStoreState({ loading: true });
    render(<FactLedgerPanel onClose={() => {}} />);
    expect(screen.getByTestId('fact-ledger-loading')).toBeInTheDocument();
  });

  it('error 态显示错误信息', () => {
    setStoreState({ error: 'fetch failed' });
    render(<FactLedgerPanel onClose={() => {}} />);
    expect(screen.getByTestId('fact-ledger-error')).toHaveTextContent('fetch failed');
  });

  it('empty 态提示', () => {
    setStoreState({ facts: [] });
    render(<FactLedgerPanel onClose={() => {}} />);
    expect(screen.getByTestId('fact-ledger-empty')).toBeInTheDocument();
  });

  it('stats 栏展示汇总数字', () => {
    setStoreState({
      stats: { scope: 's', total: 5, active: 3, superseded: 1, contested: 1, retracted: 0 },
    });
    render(<FactLedgerPanel onClose={() => {}} />);
    const statsEl = screen.getByTestId('fact-ledger-stats');
    expect(statsEl).toHaveTextContent('共 5');
    expect(statsEl).toHaveTextContent('生效 3');
    expect(statsEl).toHaveTextContent('矛盾 1');
  });
});
