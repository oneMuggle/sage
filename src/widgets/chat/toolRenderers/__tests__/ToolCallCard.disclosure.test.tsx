import { act, fireEvent, render, screen } from '@testing-library/react';
import { StrictMode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { usePermissionState } from '../../../../entities/permission/permissionState';
import { I18nProvider } from '../../../../shared/lib/i18n';
import type { ToolCall } from '../../../../shared/lib/store';
import { ToolCallCard } from '../ToolCallCard';
import {
  AUTO_COLLAPSE_STORAGE_KEY,
  DEFERRED_BODY_DELAY_MS,
  LARGE_TOOL_BODY_CHARS,
} from '../toolDisclosure';
import { useToolDisclosureStore } from '../toolDisclosureStore';

beforeEach(() => {
  vi.useRealTimers();
  useToolDisclosureStore.getState().clear();
  usePermissionState.setState({ currentRequest: null, pendingBySession: {} });
});

afterEach(() => {
  try {
    window.localStorage.removeItem(AUTO_COLLAPSE_STORAGE_KEY);
  } catch {
    /* ignore */
  }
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
    expect(useToolDisclosureStore.getState().overrides['c-3']).toBe(false);
    expect(useToolDisclosureStore.getState().overrides['c-other']).toBeUndefined();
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

  it('resets state when the same component instance is reused for another call id', () => {
    const { rerender } = renderCard({ id: 'reuse-a', name: 'bash', args: {} });
    fireEvent.click(header()); // 用户收起 call a
    expect(screen.queryByTestId('card-body')).toBeNull();

    // Message key = name+idx → 同实例换 call b：running 的新 call 应自动展开，
    // 且不沿用 a 的用户偏好（也不得把 a 的偏好写进 b）。
    rerender(cardEl({ id: 'reuse-b', name: 'bash', args: {} }));
    expect(screen.getByTestId('card-body')).toBeInTheDocument();
    expect(useToolDisclosureStore.getState().overrides['reuse-b']).toBeUndefined();
    expect(useToolDisclosureStore.getState().overrides['reuse-a']).toBe(false);
  });

  it('does not rewrite the store when remounting with an existing override', () => {
    const tc: ToolCall = { id: 'c-remount', name: 'bash', args: {} };
    const first = renderCard(tc);
    fireEvent.click(header());
    first.unmount();

    const before = useToolDisclosureStore.getState().overrides;
    renderCard(tc);
    expect(useToolDisclosureStore.getState().overrides).toBe(before);
    expect(screen.queryByTestId('card-body')).toBeNull();
  });

  it('auto-opens on waiting approval and collapses again after waiting->success', () => {
    const tc: ToolCall = {
      id: 'wait-1',
      name: 'bash',
      args: {},
      result: JSON.stringify({ success: true }),
    };
    const { rerender } = renderCard(tc, true);
    expect(screen.queryByTestId('card-body')).toBeNull();

    act(() => {
      usePermissionState.setState({
        pendingBySession: {
          s1: {
            request_id: 'req-1',
            tool_name: 'bash',
            args_summary: '',
            risk: 'safe',
            message: '需要确认',
            created_at: 0,
            tool_call_id: 'wait-1',
          },
        },
        currentRequest: null,
      });
    });
    expect(screen.getByTestId('card-body')).toBeInTheDocument();

    act(() => {
      usePermissionState.setState({ currentRequest: null, pendingBySession: {} });
    });
    rerender(cardEl(tc, true));
    expect(screen.queryByTestId('card-body')).toBeNull();
  });

  it('auto-opens on transition to aborted (stream ended without result)', () => {
    const base: ToolCall = { id: 'abor-1', name: 'bash', args: {} };
    const { rerender } = renderCard({ ...base, result: JSON.stringify({ success: true }) }, true);
    expect(screen.queryByTestId('card-body')).toBeNull();

    rerender(cardEl({ ...base, metadata: { aborted: true } }, true));
    expect(screen.getByTestId('card-body')).toBeInTheDocument();
  });

  it('keeps the card open after success when autoCollapseOnComplete is disabled', () => {
    window.localStorage.setItem(AUTO_COLLAPSE_STORAGE_KEY, '0');
    const tc: ToolCall = { id: 'c-nc', name: 'bash', args: {} };
    const { rerender } = renderCard(tc);
    expect(screen.getByTestId('card-body')).toBeInTheDocument();

    rerender(cardEl({ ...tc, result: JSON.stringify({ success: true }) }));
    expect(screen.getByTestId('card-body')).toBeInTheDocument();
  });

  it('defers a large body that only appears while the card is already open', () => {
    vi.useFakeTimers();
    try {
      const tc: ToolCall = { id: 'c-grow', name: 'bash', args: {} };
      const { rerender } = renderCard(tc);
      expect(screen.getByTestId('card-body')).toBeInTheDocument();

      const big = 'e'.repeat(LARGE_TOOL_BODY_CHARS + 100);
      rerender(cardEl({ ...tc, result: JSON.stringify({ is_error: true, error: big }) }));
      expect(screen.getByTestId('tool-call-body-deferred')).toBeInTheDocument();
      expect(screen.queryByTestId('card-body')).toBeNull();

      act(() => {
        vi.advanceTimersByTime(DEFERRED_BODY_DELAY_MS);
      });
      expect(screen.getByTestId('card-body')).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('works without a call id (no persistence across remounts)', () => {
    const first = renderCard({ name: 'bash', args: {} });
    fireEvent.click(header());
    expect(screen.queryByTestId('card-body')).toBeNull();
    first.unmount();

    renderCard({ name: 'bash', args: {} });
    expect(screen.getByTestId('card-body')).toBeInTheDocument();
    expect(Object.keys(useToolDisclosureStore.getState().overrides)).toHaveLength(0);
  });

  it('keeps two cards sharing the store independent', () => {
    const a: ToolCall = { id: 'multi-a', name: 'bash', args: {} };
    const b: ToolCall = { id: 'multi-b', name: 'bash', args: {} };
    render(
      <I18nProvider>
        <ToolCallCard tc={a} toolName={a.name} title={<span>a</span>} defaultCollapsed={false}>
          <div data-testid="body-a">a</div>
        </ToolCallCard>
        <ToolCallCard tc={b} toolName={b.name} title={<span>b</span>} defaultCollapsed={false}>
          <div data-testid="body-b">b</div>
        </ToolCallCard>
      </I18nProvider>,
    );
    const headers = screen.getAllByRole('button');
    expect(headers).toHaveLength(2);
    expect(screen.getByTestId('body-a')).toBeInTheDocument();
    expect(screen.getByTestId('body-b')).toBeInTheDocument();

    fireEvent.click(headers[0]);
    expect(screen.queryByTestId('body-a')).toBeNull();
    expect(screen.getByTestId('body-b')).toBeInTheDocument();
    expect(useToolDisclosureStore.getState().overrides).toEqual({ 'multi-a': false });
  });

  it('survives StrictMode double-mount and still auto-collapses on success', () => {
    const tc: ToolCall = { id: 'c-strict', name: 'bash', args: {} };
    const strictEl = (next: ToolCall) => (
      <StrictMode>
        <I18nProvider>
          <ToolCallCard
            tc={next}
            toolName={next.name}
            title={<span>{next.name}</span>}
            defaultCollapsed={false}
          >
            <div data-testid="card-body">body content</div>
          </ToolCallCard>
        </I18nProvider>
      </StrictMode>
    );
    const { rerender } = render(strictEl(tc));
    expect(screen.getByTestId('card-body')).toBeInTheDocument();

    rerender(strictEl({ ...tc, result: JSON.stringify({ success: true }) }));
    expect(screen.queryByTestId('card-body')).toBeNull();
  });

  it('resets the deferred placeholder when a reused card switches between two large calls', () => {
    vi.useFakeTimers();
    try {
      const bigA = 'a'.repeat(LARGE_TOOL_BODY_CHARS + 100);
      const bigB = 'b'.repeat(LARGE_TOOL_BODY_CHARS + 100);
      const { rerender } = renderCard({ id: 'big-a', name: 'bash', args: {}, result: bigA }, false);
      act(() => {
        vi.advanceTimersByTime(DEFERRED_BODY_DELAY_MS);
      });
      expect(screen.getByTestId('card-body')).toBeInTheDocument();

      // 同实例换到另一个大 body call：延迟占位态应重置（不直接挂载）
      rerender(cardEl({ id: 'big-b', name: 'bash', args: {}, result: bigB }, false));
      expect(screen.getByTestId('tool-call-body-deferred')).toBeInTheDocument();
      expect(screen.queryByTestId('card-body')).toBeNull();

      act(() => {
        vi.advanceTimersByTime(DEFERRED_BODY_DELAY_MS);
      });
      expect(screen.getByTestId('card-body')).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });
});
