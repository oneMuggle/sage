import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { I18nProvider } from '../../../../shared/lib/i18n';
import type { ToolCall } from '../../../../shared/lib/store';
import { ToolCallCard } from '../ToolCallCard';
import { DEFERRED_BODY_DELAY_MS, LARGE_TOOL_BODY_CHARS } from '../toolDisclosure';
import { useToolDisclosureStore } from '../toolDisclosureStore';

beforeEach(() => {
  vi.useRealTimers();
  useToolDisclosureStore.getState().clear();
});

function cardEl(tc: ToolCall, defaultCollapsed = false) {
  return (
    <I18nProvider>
      <ToolCallCard
        tc={tc}
        toolName={tc.name}
        title={<span>{tc.name}</span>}
        defaultCollapsed={defaultCollapsed}
      >
        <div data-testid="card-body">body content</div>
      </ToolCallCard>
    </I18nProvider>
  );
}

function renderCard(tc: ToolCall, defaultCollapsed = false) {
  return render(cardEl(tc, defaultCollapsed));
}

const header = () => screen.getByRole('button');

describe('ToolCallCard disclosure state machine (P1-2)', () => {
  it('auto-opens while running and auto-collapses once the call succeeds', () => {
    const tc: ToolCall = { id: 'c-1', name: 'bash', args: {} };
    const { rerender } = renderCard(tc);
    expect(screen.getByTestId('card-body')).toBeInTheDocument();
    expect(header()).toHaveAttribute('aria-expanded', 'true');

    rerender(cardEl({ ...tc, result: JSON.stringify({ success: true, exit_code: 0 }) }));
    expect(screen.queryByTestId('card-body')).toBeNull();
    expect(header()).toHaveAttribute('aria-expanded', 'false');
  });

  it('auto-opens when a collapsed card transitions to error', () => {
    const base: ToolCall = { id: 'c-2', name: 'bash', args: {} };
    const { rerender } = renderCard({ ...base, result: JSON.stringify({ success: true }) }, true);
    expect(screen.queryByTestId('card-body')).toBeNull();

    rerender(cardEl({ ...base, result: JSON.stringify({ is_error: true, error: 'boom' }) }, true));
    expect(screen.getByTestId('card-body')).toBeInTheDocument();
  });

  it('remembers a manual collapse by call id across remounts (others unaffected)', () => {
    const tc: ToolCall = { id: 'c-3', name: 'bash', args: {} };
    const first = renderCard(tc);
    expect(screen.getByTestId('card-body')).toBeInTheDocument();
    fireEvent.click(header());
    expect(screen.queryByTestId('card-body')).toBeNull();
    first.unmount();

    const second = renderCard(tc);
    expect(screen.queryByTestId('card-body')).toBeNull();
    expect(header()).toHaveAttribute('aria-expanded', 'false');
    second.unmount();

    renderCard({ id: 'c-other', name: 'bash', args: {} });
    expect(screen.getByTestId('card-body')).toBeInTheDocument();
  });

  it('keeps the user choice when the call finishes (no auto-collapse over override)', () => {
    const tc: ToolCall = { id: 'c-4', name: 'bash', args: {} };
    const { rerender } = renderCard(tc);
    // 收起再展开 → 用户明确选择「展开」
    fireEvent.click(header());
    fireEvent.click(header());
    expect(screen.getByTestId('card-body')).toBeInTheDocument();

    rerender(cardEl({ ...tc, result: JSON.stringify({ success: true }) }));
    expect(screen.getByTestId('card-body')).toBeInTheDocument();
  });

  it('defers mounting large bodies and swaps the placeholder once the delay elapses', () => {
    vi.useFakeTimers();
    try {
      const big = 'x'.repeat(LARGE_TOOL_BODY_CHARS + 100);
      renderCard({ id: 'c-big', name: 'bash', args: {}, result: big }, false);
      expect(screen.queryByTestId('card-body')).toBeNull();
      expect(screen.getByTestId('tool-call-body-deferred')).toBeInTheDocument();

      act(() => {
        vi.advanceTimersByTime(DEFERRED_BODY_DELAY_MS);
      });
      expect(screen.getByTestId('card-body')).toBeInTheDocument();
      expect(screen.queryByTestId('tool-call-body-deferred')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('mounts small bodies immediately when open', () => {
    renderCard({ id: 'c-small', name: 'bash', args: {}, result: 'ok' }, false);
    expect(screen.getByTestId('card-body')).toBeInTheDocument();
    expect(screen.queryByTestId('tool-call-body-deferred')).toBeNull();
  });

  it('cancels the deferred mount when collapsed before the delay elapses', () => {
    vi.useFakeTimers();
    try {
      const big = 'x'.repeat(LARGE_TOOL_BODY_CHARS + 100);
      renderCard({ id: 'c-big-2', name: 'bash', args: {}, result: big }, false);
      expect(screen.getByTestId('tool-call-body-deferred')).toBeInTheDocument();

      fireEvent.click(header());
      act(() => {
        vi.advanceTimersByTime(DEFERRED_BODY_DELAY_MS);
      });
      expect(screen.queryByTestId('card-body')).toBeNull();
      expect(screen.queryByTestId('tool-call-body-deferred')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('clears the deferred timer on unmount', () => {
    vi.useFakeTimers();
    try {
      const big = 'x'.repeat(LARGE_TOOL_BODY_CHARS + 100);
      const { unmount } = renderCard({ id: 'c-big-3', name: 'bash', args: {}, result: big }, false);
      expect(vi.getTimerCount()).toBeGreaterThan(0);
      unmount();
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });
});
