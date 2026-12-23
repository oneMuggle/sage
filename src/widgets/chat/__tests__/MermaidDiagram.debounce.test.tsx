// 2026-12-23: MermaidDiagram 渲染 trailing 防抖回归 —— 流式期间 code
// 每合批窗口变化一次，连续变化只应在稳定 250ms 后跑一次 mermaid.render。
import { render, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const renderMock = vi.fn();
const parseMock = vi.fn();
const initializeMock = vi.fn();

vi.mock('mermaid', () => ({
  default: {
    initialize: (...args: unknown[]) => initializeMock(...args),
    render: (...args: unknown[]) => renderMock(...args),
    parse: (...args: unknown[]) => parseMock(...args),
  },
}));

import { I18nProvider } from '../../../shared/lib/i18n';
import { MermaidDiagram } from '../MermaidDiagram';

const EXTRA_WAIT_MS = 300;

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

describe('MermaidDiagram 渲染防抖（2026-12-23）', () => {
  afterEach(() => {
    vi.clearAllMocks();
  });

  it('code 快速连续变化只在稳定后渲染一次（用最新 code）', async () => {
    renderMock.mockResolvedValue({ svg: '<svg data-testid="mermaid-svg"></svg>' });
    parseMock.mockResolvedValue(true);

    const { rerender } = render(
      <I18nProvider defaultLocale="zh">
        <MermaidDiagram code={'graph TD\n  A --> B'} theme="default" />
      </I18nProvider>,
    );
    rerender(
      <I18nProvider defaultLocale="zh">
        <MermaidDiagram code={'graph TD\n  A --> C'} theme="default" />
      </I18nProvider>,
    );
    rerender(
      <I18nProvider defaultLocale="zh">
        <MermaidDiagram code={'graph TD\n  A --> D'} theme="default" />
      </I18nProvider>,
    );

    // 防抖窗口内不应触发渲染
    expect(renderMock).not.toHaveBeenCalled();
    // 防抖窗口（250ms）后触发一次渲染；waitFor 容忍慢 CI
    await waitFor(() => expect(renderMock).toHaveBeenCalledTimes(1));
    expect(renderMock.mock.calls[0][1]).toBe('graph TD\n  A --> D');
    // 再等一个窗口确认无额外渲染
    await sleep(EXTRA_WAIT_MS);
    expect(renderMock).toHaveBeenCalledTimes(1);
  });
});
