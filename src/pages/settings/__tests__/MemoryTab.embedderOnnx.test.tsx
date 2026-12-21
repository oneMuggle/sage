// @vitest-environment jsdom
/**
 * 2026-12-21 ONNX 首启引导（MemoryTab / 设置 → 记忆 → 语义嵌入）：
 * - semantic=false 时展示引导：模型未就绪 → 下载引导；已就绪 → 启用指引
 * - 下载成功 → 自动 embedder_select('onnx')（下载→启用闭环）
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { I18nProvider } from '../../../shared/lib/i18n';
import { MemoryTab } from '../MemoryTab';

const invokeMock = vi.fn();
vi.mock('../../../shared/api/desktopInvoke', () => ({
  invoke: (...args: unknown[]) => invokeMock(...args),
}));

type EmbedderStatus = {
  type: string;
  dimensions: number;
  table: string | null;
  model_dir: string;
  model_ready: boolean;
  semantic: boolean;
};

function embedderStatus(overrides: Partial<EmbedderStatus> = {}): EmbedderStatus {
  return {
    type: 'HashEmbedder',
    dimensions: 256,
    table: 'memories_vec',
    model_dir: '/tmp/sage/models/bge-small-zh-v1.5',
    model_ready: false,
    semantic: false,
    ...overrides,
  };
}

function renderTab() {
  return render(
    <I18nProvider defaultLocale="zh">
      <MemoryTab />
    </I18nProvider>,
  );
}

describe('MemoryTab — ONNX 首启引导', () => {
  beforeEach(() => {
    invokeMock.mockReset();
    invokeMock.mockImplementation((channel: string) => {
      if (channel === 'embedder_get_status') return Promise.resolve(embedderStatus());
      return Promise.resolve(null);
    });
  });

  afterEach(() => {
    delete (window as unknown as { electronAPI?: unknown }).electronAPI;
  });

  it('语义嵌入未启用且模型未就绪 → 展示下载引导', async () => {
    renderTab();
    const guide = await screen.findByTestId('embedder-onnx-guide');
    expect(guide).toHaveTextContent('缺省嵌入器为 onnx');
    expect(screen.getByTestId('embedder-model-download')).toBeInTheDocument();
  });

  it('模型就绪但未启用 → 展示启用指引', async () => {
    invokeMock.mockImplementation((channel: string) => {
      if (channel === 'embedder_get_status')
        return Promise.resolve(embedderStatus({ model_ready: true }));
      return Promise.resolve(null);
    });
    renderTab();
    const guide = await screen.findByTestId('embedder-onnx-guide');
    expect(guide).toHaveTextContent('本地语义模型已就绪');
  });

  it('语义嵌入已启用 → 不展示引导', async () => {
    invokeMock.mockImplementation((channel: string) => {
      if (channel === 'embedder_get_status')
        return Promise.resolve(embedderStatus({ semantic: true, model_ready: true }));
      return Promise.resolve(null);
    });
    renderTab();
    await waitFor(() =>
      expect(screen.queryByText('嵌入器状态加载中…')).not.toBeInTheDocument(),
    );
    expect(screen.queryByTestId('embedder-onnx-guide')).not.toBeInTheDocument();
  });

  it('下载成功后自动调用 embedder_select(onnx)（下载→启用闭环）', async () => {
    const download = vi.fn().mockResolvedValue({ ok: true });
    (window as unknown as { electronAPI?: unknown }).electronAPI = {
      listen: vi.fn().mockResolvedValue(() => undefined),
      modelDownload: {
        download,
        cancel: vi.fn().mockResolvedValue({ ok: true }),
      },
    };
    renderTab();
    await screen.findByTestId('embedder-model-download');
    fireEvent.click(screen.getByTestId('embedder-model-download'));
    await waitFor(() => expect(download).toHaveBeenCalled());
    await waitFor(() =>
      expect(invokeMock).toHaveBeenCalledWith('embedder_select', { mode: 'onnx' }),
    );
  });
});
