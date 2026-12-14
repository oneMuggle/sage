import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ThinkingPanel } from '../MessageMarkdownParts';
import { clearThinkingDurations } from '../thinkingTimingStore';

afterEach(() => {
  vi.useRealTimers();
  clearThinkingDurations();
});

// ThinkingPanel 仅被 Message.tsx 使用，且内部使用字面中文标签 —— 无需 I18nProvider。
// 每个测试使用独一无二的 reasoning 文本，避免模块级 memory Map 跨测试污染。
describe('ThinkingPanel — variant key + streaming auto-expand gating', () => {
  beforeEach(() => {
    sessionStorage.clear();
  });

  it('mode="detail" + isStreaming auto-expands', () => {
    const reasoning = 'A-first-line\nA-second-detail-auto-expand-detail-mode';
    const { container } = render(
      <ThinkingPanel reasoning={reasoning} isStreaming mode="detail" defaultExpanded={false} />,
    );
    const header = screen.getByRole('button', { name: /思考过程/ });
    expect(header).toHaveAttribute('aria-expanded', 'true');
    expect(container.textContent).toContain('A-second-detail-auto-expand-detail-mode');
  });

  it('mode="trace" + isStreaming stays collapsed', () => {
    const reasoning =
      'B-first-line\nB-second-detail-trace-should-stay-hidden\nB-streaming-tail';
    const { container } = render(
      <ThinkingPanel reasoning={reasoning} isStreaming mode="trace" defaultExpanded={false} />,
    );
    const header = screen.getByRole('button', { name: /思考过程/ });
    expect(header).toHaveAttribute('aria-expanded', 'false');
    // 折叠态 preview 取流式末行（B-streaming-tail）；中间 detail 行不应出现在 DOM 中。
    expect(container.textContent).not.toContain('B-second-detail-trace-should-stay-hidden');
  });

  it('isolates expansion state per mode and resets on mode switch', () => {
    const reasoning =
      'C-first-line\nC-second-detail-variant-switch\nC-streaming-tail';
    const { container, rerender } = render(
      <ThinkingPanel reasoning={reasoning} isStreaming mode="detail" defaultExpanded={false} />,
    );
    const detailHeader = screen.getByRole('button', { name: /思考过程/ });
    // detail + streaming → auto-expanded
    expect(detailHeader).toHaveAttribute('aria-expanded', 'true');

    // switch to trace → collapsed (trace has no stored state / no auto-expand)
    rerender(
      <ThinkingPanel reasoning={reasoning} isStreaming mode="trace" defaultExpanded={false} />,
    );
    expect(screen.getByRole('button', { name: /思考过程/ })).toHaveAttribute(
      'aria-expanded',
      'false',
    );
    // 折叠态 preview 取末行（C-streaming-tail）；中间 detail 行不出现在 DOM 中。
    expect(container.textContent).not.toContain('C-second-detail-variant-switch');

    // switch back to detail → memory remembers the detail key → expanded again
    rerender(
      <ThinkingPanel reasoning={reasoning} isStreaming mode="detail" defaultExpanded={false} />,
    );
    expect(screen.getByRole('button', { name: /思考过程/ })).toHaveAttribute(
      'aria-expanded',
      'true',
    );
    expect(container.textContent).toContain('C-second-detail-variant-switch');
  });

  it('preserves explicit user choice across rerenders in the same mode', () => {
    const reasoning = 'D-first-line\nD-second-detail-explicit-choice';
    const { container, rerender } = render(
      <ThinkingPanel
        reasoning={reasoning}
        isStreaming={false}
        mode="trace"
        defaultExpanded={false}
      />,
    );
    // default collapsed
    expect(screen.getByRole('button', { name: /思考过程/ })).toHaveAttribute(
      'aria-expanded',
      'false',
    );

    // user explicitly expands
    fireEvent.click(screen.getByRole('button', { name: /思考过程/ }));
    expect(screen.getByRole('button', { name: /思考过程/ })).toHaveAttribute(
      'aria-expanded',
      'true',
    );
    expect(container.textContent).toContain('D-second-detail-explicit-choice');

    // rerender same mode → explicit choice preserved
    rerender(
      <ThinkingPanel
        reasoning={reasoning}
        isStreaming={false}
        mode="trace"
        defaultExpanded={false}
      />,
    );
    expect(screen.getByRole('button', { name: /思考过程/ })).toHaveAttribute(
      'aria-expanded',
      'true',
    );
    expect(container.textContent).toContain('D-second-detail-explicit-choice');
  });

  it('keeps a user-expanded panel open while streamed reasoning grows (ref-gated reset)', () => {
    const { rerender } = render(<ThinkingPanel reasoning="第一行思考" isStreaming mode="trace" />);
    fireEvent.click(screen.getByRole('button', { name: /思考过程/ }));
    expect(screen.getByRole('button', { name: /思考过程/ })).toHaveAttribute(
      'aria-expanded',
      'true',
    );

    // 流式 delta 改变 reasoning 内容 → thinkingExpansionKey 变化；mode 未变，
    // reset effect 必须被 prevModeRef 挡住，不能把用户手动展开的面板折回去。
    rerender(<ThinkingPanel reasoning="第一行思考\n第二行新增" isStreaming mode="trace" />);
    expect(screen.getByRole('button', { name: /思考过程/ })).toHaveAttribute(
      'aria-expanded',
      'true',
    );
  });

  it('shows elapsed seconds after streaming finishes and preserves it on remount', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-01-01T00:00:00Z'));
    const reasoning = 'E-duration-line-for-timing-test';

    const { rerender, unmount } = render(
      <ThinkingPanel reasoning={reasoning} isStreaming mode="trace" defaultExpanded={false} />,
    );
    act(() => {
      vi.advanceTimersByTime(4000);
    });
    rerender(
      <ThinkingPanel
        reasoning={reasoning}
        isStreaming={false}
        mode="trace"
        defaultExpanded={false}
      />,
    );
    expect(screen.getByRole('button', { name: /思考过程/ })).toHaveTextContent('4s');

    // 模拟流结束后消息 id 替换导致的重挂载：终态耗时从内存缓存恢复
    unmount();
    render(
      <ThinkingPanel
        reasoning={reasoning}
        isStreaming={false}
        mode="trace"
        defaultExpanded={false}
      />,
    );
    expect(screen.getByRole('button', { name: /思考过程/ })).toHaveTextContent('4s');
  });

  it('records duration when the streaming instance unmounts (real id-replacement path)', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-01-01T00:00:00Z'));
    const reasoning = 'F-unmount-while-streaming-reasoning';

    const { unmount } = render(
      <ThinkingPanel reasoning={reasoning} isStreaming mode="trace" defaultExpanded={false} />,
    );
    act(() => {
      vi.advanceTimersByTime(3000);
    });
    // 模拟流结束时 replaceMessageId 先卸载旧实例（此时 isStreaming 仍为 true）
    unmount();
    render(
      <ThinkingPanel
        reasoning={reasoning}
        isStreaming={false}
        mode="trace"
        defaultExpanded={false}
      />,
    );
    expect(screen.getByRole('button', { name: /思考过程/ })).toHaveTextContent('3s');
  });
});
