// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { GpuPolicyState } from '../../../../electron/gpuPolicyIpc';
import { I18nProvider } from '../../../shared/lib/i18n';
import { GpuAccelerationSection } from '../GpuAccelerationSection';

const BASE_STATE: GpuPolicyState = {
  persistedEnabled: null,
  platformDefault: true,
  legacyWindows: false,
  envOverride: null,
  effectiveEnabled: true,
  bootHardwareAcceleration: true,
  bootSource: 'default',
  autoFallback: false,
  reason: '',
  restartRequired: false,
};

function installBridge(initial: Partial<GpuPolicyState> = {}) {
  const state = { ...BASE_STATE, ...initial };
  const gpuPolicy = {
    getState: vi.fn(async () => ({ ...state })),
    setEnabled: vi.fn(async (enabled: boolean | null) => ({
      ...state,
      persistedEnabled: enabled,
      effectiveEnabled: enabled ?? state.platformDefault,
      restartRequired: (enabled ?? state.platformDefault) !== state.bootHardwareAcceleration,
      reason: 'user setting',
    })),
    relaunch: vi.fn(async () => ({ ok: true })),
  };
  (window as unknown as { electronAPI?: unknown }).electronAPI = { gpuPolicy };
  return gpuPolicy;
}

function renderSection() {
  return render(
    <I18nProvider defaultLocale="zh">
      <GpuAccelerationSection />
    </I18nProvider>,
  );
}

describe('GpuAccelerationSection', () => {
  afterEach(() => {
    delete (window as { electronAPI?: unknown }).electronAPI;
  });

  it('无 gpuPolicy bridge（web / 旧 preload）时整段隐藏', () => {
    const { container } = renderSection();
    expect(container.querySelector('[data-testid="gpu-accel-section"]')).toBeNull();
  });

  it('渲染状态：平台默认开启，不显示重启与恢复默认', async () => {
    installBridge();
    renderSection();
    const toggle = (await screen.findByTestId('gpu-accel-toggle')) as HTMLInputElement;
    expect(toggle.checked).toBe(true);
    expect(toggle.disabled).toBe(false);
    expect(screen.getByTestId('gpu-accel-effective')).toHaveTextContent('当前启动：硬件加速已启用');
    expect(screen.queryByTestId('gpu-accel-restart')).toBeNull();
    expect(screen.queryByTestId('gpu-accel-reset')).toBeNull();
    expect(screen.queryByTestId('gpu-accel-env-note')).toBeNull();
  });

  it('关闭开关写入偏好并提示重启；点击重启调用 relaunch', async () => {
    const bridge = installBridge();
    renderSection();
    const toggle = (await screen.findByTestId('gpu-accel-toggle')) as HTMLInputElement;
    fireEvent.click(toggle);
    await waitFor(() => expect(bridge.setEnabled).toHaveBeenCalledWith(false));
    expect(await screen.findByTestId('gpu-accel-restart-hint')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('gpu-accel-restart'));
    await waitFor(() => expect(bridge.relaunch).toHaveBeenCalledTimes(1));
    // persistedEnabled 非 null → 出现「恢复平台默认」
    expect(screen.getByTestId('gpu-accel-reset')).toBeInTheDocument();
  });

  it('恢复平台默认调用 setEnabled(null)', async () => {
    const bridge = installBridge({ persistedEnabled: false, effectiveEnabled: false });
    renderSection();
    await screen.findByTestId('gpu-accel-toggle');
    fireEvent.click(screen.getByTestId('gpu-accel-reset'));
    await waitFor(() => expect(bridge.setEnabled).toHaveBeenCalledWith(null));
  });

  it('env 覆盖时禁用开关、开关显示实际生效值并显示提示', async () => {
    installBridge({ envOverride: 'disable', effectiveEnabled: false });
    renderSection();
    const toggle = (await screen.findByTestId('gpu-accel-toggle')) as HTMLInputElement;
    expect(toggle.disabled).toBe(true);
    expect(toggle.checked).toBe(false);
    expect(screen.getByTestId('gpu-accel-env-note')).toBeInTheDocument();
  });

  it('env SAGE_ENABLE_GPU 覆盖（持久化 false）时开关显示生效值 true', async () => {
    installBridge({
      envOverride: 'enable',
      effectiveEnabled: true,
      persistedEnabled: false,
      bootHardwareAcceleration: false,
    });
    renderSection();
    const toggle = (await screen.findByTestId('gpu-accel-toggle')) as HTMLInputElement;
    expect(toggle.disabled).toBe(true);
    expect(toggle.checked).toBe(true);
  });

  it('加载失败显示错误并可重试', async () => {
    const bridge = installBridge();
    bridge.getState.mockRejectedValueOnce(new Error('boom'));
    renderSection();
    expect(await screen.findByTestId('gpu-accel-load-error')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('gpu-accel-retry'));
    const toggle = (await screen.findByTestId('gpu-accel-toggle')) as HTMLInputElement;
    expect(toggle.checked).toBe(true);
  });

  it('保存失败显示错误提示且状态保持原值', async () => {
    const bridge = installBridge();
    bridge.setEnabled.mockRejectedValueOnce(new Error('denied'));
    renderSection();
    const toggle = (await screen.findByTestId('gpu-accel-toggle')) as HTMLInputElement;
    fireEvent.click(toggle);
    expect(await screen.findByTestId('gpu-accel-save-error')).toBeInTheDocument();
    expect(toggle.checked).toBe(true);
  });

  it('自动回落时显示说明', async () => {
    installBridge({
      bootHardwareAcceleration: false,
      bootSource: 'persisted',
      autoFallback: true,
      persistedEnabled: false,
      reason: 'auto fallback after unclean boot',
    });
    renderSection();
    expect(await screen.findByTestId('gpu-accel-autofallback-note')).toBeInTheDocument();
    expect(screen.getByTestId('gpu-accel-effective')).toHaveTextContent(
      '当前启动：软件渲染（硬件加速关闭）',
    );
  });
});
