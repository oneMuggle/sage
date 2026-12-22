// @vitest-environment jsdom
/**
 * BasicTab 单元测试 — LLM 重试设置 section
 *
 * 测试范围：
 * 1. LLM 重试 section 渲染（默认值、输入控件、data-testid）
 * 2. 输入变更触发 updateSettings
 * 3. 退避参数在主区直接可见（2026-11-03 从 AdvancedSection 提升）
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { FontProvider } from '../../../entities/font/useFontSettings';
import { DEFAULT_SETTINGS } from '../../../entities/setting/types';
import { I18nProvider } from '../../../shared/lib/i18n';
import { BasicTab, formatBasicTabAuditJson, formatBasicTabAuditSnapshot } from '../BasicTab';

// ==================== Mocks ====================

const mocks = vi.hoisted(() => ({
  updateSettings: vi.fn(),
  setSettings: vi.fn(),
}));

vi.mock('../../../shared/api/settingsClient', () => ({
  LOAD_TIMEOUT_MS: 5000,
  settingsClient: {
    getSettings: vi.fn().mockResolvedValue(null),
    setSettings: (...args: unknown[]) => mocks.setSettings(...args),
    getPreference: vi.fn().mockResolvedValue(null),
    setPreference: vi.fn().mockResolvedValue(undefined),
    getContextTurnLimit: vi.fn().mockResolvedValue(null),
    setContextTurnLimit: vi.fn().mockResolvedValue(undefined),
  },
}));

vi.mock('../../../features/manage-settings/useSettings', () => ({
  useSettings: () => ({
    settings: DEFAULT_SETTINGS,
    isLoading: false,
    updateSettings: mocks.updateSettings,
    resetSettings: vi.fn(),
  }),
}));

vi.mock('../ThemeSelector', () => ({
  ThemeSelector: () => <div data-testid="theme-selector-stub" />,
}));

vi.mock('../ThemeModeSelect', () => ({
  ThemeModeSelect: () => <div data-testid="theme-mode-select-stub" />,
}));

vi.mock('../../../entities/font/fontStorage', () => ({
  loadFontSettings: async () => ({
    fontUi: 'inter',
    fontCode: 'jetbrains-mono',
    fontSizeUi: 14,
    fontSizeCode: 13,
  }),
  saveFontSettings: async () => undefined,
}));

function renderTab(): void {
  render(
    <I18nProvider>
      <FontProvider>
        <BasicTab />
      </FontProvider>
    </I18nProvider>,
  );
}

beforeEach(() => {
  mocks.updateSettings.mockClear();
  mocks.setSettings.mockClear();
});

describe('BasicTab — LLM 重试 section', () => {
  it('渲染 LLM 重试 section 及默认值', () => {
    renderTab();

    // section 标题
    expect(screen.getByText('LLM 重试')).toBeTruthy();

    // 最大尝试次数 input 存在且默认值为 5（2026-11-03 与后端 RETRY_DEFAULTS 对齐）
    const maxAttemptsInput = screen.getByTestId('settings-llm-retry-max-attempts');
    expect(maxAttemptsInput).toBeTruthy();
    expect((maxAttemptsInput as HTMLInputElement).value).toBe('5');

    // 描述文本 —— 2026-11-02：语义修正为「总尝试次数（含首次请求）」
    expect(screen.getByText(/LLM 请求的总尝试次数（含首次请求）/)).toBeTruthy();

    // 2026-11-03: 每个重试字段都带来源徽标；默认值下全部为「默认」
    // 2026-12-22: 新增「额外重试状态码」行 → 5 个徽标
    const badges = screen.getAllByTestId('setting-retry-source');
    expect(badges).toHaveLength(5);
    for (const badge of badges) {
      expect(badge.textContent).toBe('默认');
    }
  });

  it('额外重试状态码默认勾选 403，其余未勾选', () => {
    renderTab();

    expect(screen.getByText('额外重试状态码')).toBeTruthy();
    expect(
      (screen.getByTestId('settings-llm-retry-status-code-403') as HTMLInputElement).checked,
    ).toBe(true);
    expect(
      (screen.getByTestId('settings-llm-retry-status-code-400') as HTMLInputElement).checked,
    ).toBe(false);
    expect(
      (screen.getByTestId('settings-llm-retry-status-code-408') as HTMLInputElement).checked,
    ).toBe(false);
    expect(
      (screen.getByTestId('settings-llm-retry-status-code-409') as HTMLInputElement).checked,
    ).toBe(false);
    expect(
      (screen.getByTestId('settings-llm-retry-status-code-422') as HTMLInputElement).checked,
    ).toBe(false);
  });

  it('勾选 400 触发 updateSettings 并保持升序', async () => {
    renderTab();

    fireEvent.click(screen.getByTestId('settings-llm-retry-status-code-400'));

    await waitFor(() => {
      expect(mocks.updateSettings).toHaveBeenCalledWith({
        llmRetryStatusCodes: [400, 403],
      });
    });
  });

  it('取消勾选 403 触发 updateSettings（空数组 = 不额外重试任何状态码）', async () => {
    renderTab();

    fireEvent.click(screen.getByTestId('settings-llm-retry-status-code-403'));

    await waitFor(() => {
      expect(mocks.updateSettings).toHaveBeenCalledWith({ llmRetryStatusCodes: [] });
    });
  });

  it('修改最大尝试次数触发 updateSettings', async () => {
    renderTab();

    const input = screen.getByTestId('settings-llm-retry-max-attempts');
    fireEvent.change(input, { target: { value: '8' } });

    await waitFor(() => {
      expect(mocks.updateSettings).toHaveBeenCalledWith({ llmRetryMaxAttempts: 8 });
    });
  });

  it('输入 0 被 clamp 到 1（2026-11-03 起 0 不再表示禁用）', async () => {
    renderTab();

    const input = screen.getByTestId('settings-llm-retry-max-attempts');
    fireEvent.change(input, { target: { value: '0' } });

    await waitFor(() => {
      expect(mocks.updateSettings).toHaveBeenCalledWith({ llmRetryMaxAttempts: 1 });
    });
  });

  it('输入超过 100 被 clamp 到 100', async () => {
    renderTab();

    const input = screen.getByTestId('settings-llm-retry-max-attempts');
    fireEvent.change(input, { target: { value: '1000' } });

    await waitFor(() => {
      expect(mocks.updateSettings).toHaveBeenCalledWith({ llmRetryMaxAttempts: 100 });
    });
  });

  it('输入负数被 clamp 到 1', async () => {
    renderTab();

    const input = screen.getByTestId('settings-llm-retry-max-attempts');
    fireEvent.change(input, { target: { value: '-5' } });

    await waitFor(() => {
      expect(mocks.updateSettings).toHaveBeenCalledWith({ llmRetryMaxAttempts: 1 });
    });
  });

  it('修改重试总时长预算触发 updateSettings', async () => {
    renderTab();

    const input = screen.getByTestId('settings-llm-retry-total-budget');
    fireEvent.change(input, { target: { value: '600' } });

    await waitFor(() => {
      expect(mocks.updateSettings).toHaveBeenCalledWith({ llmRetryTotalBudgetS: 600 });
    });
  });

  it('重试总时长预算超过 86400 被 clamp 到 86400', async () => {
    renderTab();

    const input = screen.getByTestId('settings-llm-retry-total-budget');
    fireEvent.change(input, { target: { value: '999999' } });

    await waitFor(() => {
      expect(mocks.updateSettings).toHaveBeenCalledWith({ llmRetryTotalBudgetS: 86400 });
    });
  });

  it('退避参数在主区直接可见（不再折叠于高级选项）', () => {
    renderTab();

    // 2026-11-03: 两个退避参数从 <AdvancedSection> 提升到主区
    expect(screen.queryByText('高级选项')).toBeNull();

    const baseDelayInput = screen.getByTestId('settings-llm-retry-base-delay');
    const maxDelayInput = screen.getByTestId('settings-llm-retry-max-delay');
    expect((baseDelayInput as HTMLInputElement).value).toBe('2');
    expect((maxDelayInput as HTMLInputElement).value).toBe('60');
  });

  it('修改退避基数触发 updateSettings', async () => {
    renderTab();

    const baseDelayInput = screen.getByTestId('settings-llm-retry-base-delay');
    fireEvent.change(baseDelayInput, { target: { value: '2.5' } });

    await waitFor(() => {
      expect(mocks.updateSettings).toHaveBeenCalledWith({ llmRetryBaseDelayS: 2.5 });
    });
  });

  it('修改最大退避触发 updateSettings', async () => {
    renderTab();

    const maxDelayInput = screen.getByTestId('settings-llm-retry-max-delay');
    fireEvent.change(maxDelayInput, { target: { value: '120' } });

    await waitFor(() => {
      expect(mocks.updateSettings).toHaveBeenCalledWith({ llmRetryMaxDelayS: 120 });
    });
  });

  it('exports BasicTab audit snapshot and JSON helpers; copy controls moved to the audit export tab (P3)', () => {
    const snapshot = formatBasicTabAuditSnapshot({
      streaming: true,
      llmRetryMaxAttempts: 3,
      llmRetryBaseDelayS: 1,
      llmRetryMaxDelayS: 30,
      llmRetryTotalBudgetS: 180,
      llmRetryStatusCodes: [400, 403],
      llmTotalTimeoutS: 1800,
      llmProxyTimeoutS: 60,
      timezone: 'Asia/Shanghai',
      logTimezone: 'UTC',
      demoMode: false,
    });
    expect(snapshot).toContain('# 基础设置审计快照');
    expect(snapshot).toContain('流式输出: 开启');
    expect(snapshot).toContain('IANA 时区: Asia/Shanghai');
    expect(snapshot).toContain('LLM 任务上限(秒): 1800');
    // 2026-11-03: 重试项标注来源（3/1/30/180 均非后端默认 5/2/60/300）
    expect(snapshot).toContain('- LLM 最大尝试次数: 3（来源：已自定义）');
    expect(snapshot).toContain('- 退避基数(秒): 1（来源：已自定义）');
    // 2026-12-22: 额外重试状态码列出并标注来源
    expect(snapshot).toContain('- 额外重试状态码: 400, 403（来源：已自定义）');

    const json = JSON.parse(
      formatBasicTabAuditJson({
        streaming: false,
        llmRetryMaxAttempts: 0,
        llmRetryBaseDelayS: 2,
        llmRetryMaxDelayS: 60,
        llmRetryTotalBudgetS: 180,
        llmRetryStatusCodes: [403],
        llmTotalTimeoutS: 0,
        llmProxyTimeoutS: 300,
        timezone: '',
        logTimezone: '',
        demoMode: true,
      }),
    );
    expect(json).toEqual({
      streaming: false,
      llmRetryMaxAttempts: 0,
      llmRetryBaseDelayS: 2,
      llmRetryMaxDelayS: 60,
      llmRetryTotalBudgetS: 180,
      llmRetryStatusCodes: [403],
      llmTotalTimeoutS: 0,
      llmProxyTimeoutS: 300,
      timezone: 'Asia/Shanghai',
      logTimezone: 'UTC',
      demoMode: true,
    });
  });
});

describe('BasicTab — LLM 任务上限 section', () => {
  it('渲染「LLM 任务上限」区块及默认 1800 秒', () => {
    renderTab();

    expect(screen.getByText('LLM 任务上限')).toBeTruthy();

    const input = screen.getByTestId('settings-llm-total-timeout');
    expect(input).toBeTruthy();
    expect((input as HTMLInputElement).value).toBe('1800');

    // 描述必须点明 0 = 不限 + 环境变量优先级，避免用户误以为是网络超时
    expect(screen.getByText(/0 = 不限上限/)).toBeTruthy();
    expect(screen.getByText(/SAGE_LLM_TOTAL_TIMEOUT_S/)).toBeTruthy();
  });

  it('修改总耗时上限触发 updateSettings', async () => {
    renderTab();

    const input = screen.getByTestId('settings-llm-total-timeout');
    fireEvent.change(input, { target: { value: '3600' } });

    await waitFor(() => {
      expect(mocks.updateSettings).toHaveBeenCalledWith({ llmTotalTimeoutS: 3600 });
    });
  });

  it('设为 0 表示不限上限', async () => {
    renderTab();

    const input = screen.getByTestId('settings-llm-total-timeout');
    fireEvent.change(input, { target: { value: '0' } });

    await waitFor(() => {
      expect(mocks.updateSettings).toHaveBeenCalledWith({ llmTotalTimeoutS: 0 });
    });
  });

  it('输入负数被 clamp 到 0', async () => {
    renderTab();

    const input = screen.getByTestId('settings-llm-total-timeout');
    fireEvent.change(input, { target: { value: '-30' } });

    await waitFor(() => {
      expect(mocks.updateSettings).toHaveBeenCalledWith({ llmTotalTimeoutS: 0 });
    });
  });

  it('审计快照把 0 渲染成「不限」', () => {
    const snapshot = formatBasicTabAuditSnapshot({
      streaming: true,
      llmRetryMaxAttempts: 3,
      llmRetryBaseDelayS: 1,
      llmRetryMaxDelayS: 30,
      llmRetryTotalBudgetS: 180,
      llmRetryStatusCodes: [403],
      llmTotalTimeoutS: 0,
      llmProxyTimeoutS: 300,
      timezone: 'Asia/Shanghai',
      logTimezone: 'UTC',
      demoMode: false,
    });
    expect(snapshot).toContain('LLM 任务上限(秒): 不限');
    // 默认 [403] 标注为「默认」
    expect(snapshot).toContain('- 额外重试状态码: 403（来源：默认）');
  });
});

describe('BasicTab — LLM 代理超时 section', () => {
  it('渲染默认 60 秒并说明 read 超时语义', () => {
    renderTab();

    expect(screen.getByText('LLM 代理超时')).toBeTruthy();

    const input = screen.getByTestId('settings-llm-proxy-timeout');
    expect((input as HTMLInputElement).value).toBe('60');

    // 说明必须点明「两次收到字节之间的间隔」语义，否则用户会当成整段生成耗时
    expect(screen.getByText(/两次收到字节之间的最大等待时间/)).toBeTruthy();
  });

  it('修改超时后失焦触发 updateSettings', async () => {
    renderTab();

    const input = screen.getByTestId('settings-llm-proxy-timeout');
    fireEvent.change(input, { target: { value: '300' } });

    // 输入过程中不提交：逐键 clamp 会把 "3" 改成 5，最终得到 500 而非 300
    expect((input as HTMLInputElement).value).toBe('300');
    expect(mocks.updateSettings).not.toHaveBeenCalled();

    fireEvent.blur(input);
    await waitFor(() => {
      expect(mocks.updateSettings).toHaveBeenCalledWith({ llmProxyTimeoutS: 300 });
    });
  });

  it('越界输入在失焦时被 clamp 到 5–1800', async () => {
    renderTab();

    const input = screen.getByTestId('settings-llm-proxy-timeout');
    fireEvent.change(input, { target: { value: '99999' } });
    fireEvent.blur(input);
    await waitFor(() => {
      expect(mocks.updateSettings).toHaveBeenCalledWith({ llmProxyTimeoutS: 1800 });
    });

    fireEvent.change(input, { target: { value: '1' } });
    fireEvent.blur(input);
    await waitFor(() => {
      expect(mocks.updateSettings).toHaveBeenCalledWith({ llmProxyTimeoutS: 5 });
    });
  });
});
