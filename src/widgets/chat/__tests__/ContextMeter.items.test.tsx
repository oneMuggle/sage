// src/widgets/chat/__tests__/ContextMeter.items.test.tsx
// P4-T1：类别内条目明细（工具/技能名 + 估算 token）可展开显示。
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import type { ContextBreakdownItem, SessionUsage } from '../../../shared/api/usageApi';
import { ContextMeter } from '../ContextMeter';

function usageFixture(items?: Record<string, ContextBreakdownItem[]>): SessionUsage {
  return {
    session_id: 's1',
    requests: 1,
    prompt_tokens: 40_000,
    completion_tokens: 0,
    total_tokens: 40_000,
    estimated_cost_usd: 0,
    cached_tokens: 0,
    cache_read_tokens: 0,
    cache_creation_tokens: 0,
    cache_hit_rate: 0,
    last_model: 'claude-sonnet-4',
    last_prompt_tokens: 40_000,
    last_cached_tokens: 0,
    last_at_ms: 1,
    effective_context_window: 200_000,
    last_context_breakdown: {
      categories: { tools: 12_000, skills: 3_000 },
      estimated_total: 15_000,
      prompt_tokens: 40_000,
      calibrated: true,
      ...(items ? { items } : {}),
    },
    avg_latency_ms: null,
    p95_latency_ms: null,
    max_latency_ms: null,
  };
}

function openPanel(items?: Record<string, ContextBreakdownItem[]>): void {
  render(<ContextMeter usage={usageFixture(items)} />);
  fireEvent.click(screen.getByTestId('context-meter'));
}

describe('ContextMeter 类别条目明细', () => {
  it('有 items 的类别可展开列出条目名与 token，无 items 的类别不可展开', () => {
    openPanel({
      tools: [
        { name: 'bash', tokens: 4_200 },
        { name: 'grep_search', tokens: 900 },
      ],
    });
    const toggle = screen.getByTestId('context-meter-category-toggle-tools');
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    fireEvent.click(toggle);
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    const list = screen.getByTestId('context-meter-category-items-tools');
    expect(list.textContent).toContain('bash');
    expect(list.textContent).toContain('4.2k');
    expect(list.textContent).toContain('grep_search');
    expect(list.textContent).toContain('本地估算');
    expect(screen.queryByTestId('context-meter-category-toggle-skills')).toBeNull();
  });

  it('items 不存在时（旧快照）类别行保持纯展示，无展开入口', () => {
    openPanel(undefined);
    expect(screen.queryByTestId('context-meter-category-toggle-tools')).toBeNull();
    expect(screen.queryByTestId('context-meter-category-items-tools')).toBeNull();
    expect(screen.getByText(/工具定义/)).toBeTruthy();
  });
});
