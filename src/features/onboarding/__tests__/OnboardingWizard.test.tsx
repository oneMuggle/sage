/**
 * R26: 首启配置向导测试
 *
 * - 无可用端点时 Welcome 展示向导；已配置/手动关闭后不展示
 * - 三步流: 协议 → 地址密钥 → openai 测试连接选模型保存
 * - 非 openai 协议跳过测试直接保存
 * - updateSettings 写入 endpoints + chatModel 选择
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const testConnectionMock = vi.fn();
const updateSettingsMock = vi.fn();

vi.mock('../../manage-endpoints/api', async () => {
  const actual = await vi.importActual<typeof import('../../manage-endpoints/api')>(
    '../../manage-endpoints/api',
  );
  return {
    ...actual,
    testEndpointConnection: (...args: unknown[]) => testConnectionMock(...args),
  };
});

vi.mock('../../manage-settings/useSettings', () => ({
  useSettings: () => ({
    settings: {
      endpoints: currentEndpoints,
      modelSelections: {
        chatModel: { endpointId: null, modelId: null },
        visionModel: { endpointId: null, modelId: null },
        embeddingModel: { endpointId: null, modelId: null },
        ttsModel: { endpointId: null, modelId: null },
        asrModel: { endpointId: null, modelId: null },
        imageGenModel: { endpointId: null, modelId: null },
      },
    },
    isLoading: false,
    updateSettings: updateSettingsMock,
    updateSettingsStrict: updateSettingsMock,
    loadSettings: vi.fn(),
    resetSettings: vi.fn(),
  }),
}));

import { I18nProvider } from '../../../shared/lib/i18n';
import { OnboardingWizard, formatOnboardingWizardJson, formatOnboardingWizardMarkdown } from '../OnboardingWizard';

let currentEndpoints: { baseUrl: string; apiKey: string; protocol: string }[] = [];

const renderWizard = () =>
  render(
    <I18nProvider defaultLocale="zh">
      <OnboardingWizard onComplete={vi.fn()} />
    </I18nProvider>,
  );

describe('OnboardingWizard — R26', () => {
  beforeEach(() => {
    currentEndpoints = [];
    testConnectionMock.mockReset();
    updateSettingsMock.mockReset();
    updateSettingsMock.mockResolvedValue(undefined);
  });

  it('默认展示协议选择（第一步）', () => {
    renderWizard();
    expect(screen.getByTestId('wizard-step-protocol')).toBeInTheDocument();
  });

  it('协议选 openai → 填地址密钥 → 测试成功 → 选模型保存', async () => {
    testConnectionMock.mockResolvedValue({
      success: true,
      message: '发现 3 个模型',
      latency: 12,
      discoveredModels: [{ id: 'gpt-x' }, { id: 'gpt-y' }, { id: 'text-embed' }],
    });
    renderWizard();

    // 第一步默认 openai-compatible，直接下一步
    fireEvent.click(screen.getByTestId('wizard-next-0'));
    expect(screen.getByTestId('wizard-step-credentials')).toBeInTheDocument();

    fireEvent.change(screen.getByTestId('wizard-baseurl'), {
      target: { value: 'https://api.example.com/v1' },
    });
    fireEvent.change(screen.getByTestId('wizard-apikey'), { target: { value: 'sk-1' } });
    fireEvent.click(screen.getByTestId('wizard-next-1'));

    expect(screen.getByTestId('wizard-step-test')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('wizard-test'));
    await waitFor(() =>
      expect(testConnectionMock).toHaveBeenCalledWith(
        'https://api.example.com/v1',
        'sk-1',
        undefined,
        'openai-compatible',
      ),
    );
    expect(screen.getByTestId('wizard-test-result')).toHaveTextContent('发现 3 个模型');

    fireEvent.change(screen.getByTestId('wizard-model'), { target: { value: 'gpt-x' } });
    fireEvent.click(screen.getByTestId('wizard-save'));

    await waitFor(() => expect(screen.getByTestId('wizard-finish')).toBeInTheDocument());
    expect(updateSettingsMock).toHaveBeenCalledTimes(1);
    const patch = updateSettingsMock.mock.calls[0][0];
    expect(patch.endpoints).toHaveLength(1);
    expect(patch.endpoints[0].baseUrl).toBe('https://api.example.com/v1');
    expect(patch.endpoints[0].modelId).toBe('gpt-x');
    expect(patch.modelSelections.chatModel).toEqual({
      endpointId: patch.endpoints[0].id,
      modelId: 'gpt-x',
    });
  });

  it('R33: ollama 协议免密钥，走协议级测试步后保存', async () => {
    testConnectionMock.mockResolvedValue({
      success: true,
      message: '连接成功 · 发现 2 个模型 · 该协议未做对话连通测试',
      latency: 3,
      discoveredModels: [{ id: 'llama3' }, { id: 'qwen2.5' }],
    });
    renderWizard();
    // 选 Ollama（第 4 个协议卡）
    fireEvent.click(screen.getByText('Ollama（本地）'));
    fireEvent.click(screen.getByTestId('wizard-next-0'));
    // 无密钥输入框
    expect(screen.queryByTestId('wizard-apikey')).not.toBeInTheDocument();
    fireEvent.change(screen.getByTestId('wizard-baseurl'), {
      target: { value: 'http://localhost:11434' },
    });
    // R33: ollama 也走测试步（协议级 /api/tags 发现）
    fireEvent.click(screen.getByTestId('wizard-next-1'));
    expect(screen.getByTestId('wizard-test')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('wizard-test'));

    await waitFor(() =>
      expect(testConnectionMock).toHaveBeenCalledWith(
        'http://localhost:11434',
        '',
        undefined,
        'ollama',
      ),
    );
    await waitFor(() => expect(screen.getByTestId('wizard-test-result')).toBeInTheDocument());
    fireEvent.change(screen.getByTestId('wizard-model'), { target: { value: 'llama3' } });
    fireEvent.click(screen.getByTestId('wizard-save'));

    await waitFor(() => expect(updateSettingsMock).toHaveBeenCalled());
    const patch = updateSettingsMock.mock.calls[0][0];
    expect(patch.endpoints[0].protocol).toBe('ollama');
  });

  it('测试失败展示错误信息，仍可保存', async () => {
    testConnectionMock.mockResolvedValue({
      success: false,
      message: '连接被拒绝',
      latency: 5,
    });
    renderWizard();
    fireEvent.click(screen.getByTestId('wizard-next-0'));
    fireEvent.change(screen.getByTestId('wizard-baseurl'), {
      target: { value: 'https://bad.example.com' },
    });
    fireEvent.change(screen.getByTestId('wizard-apikey'), { target: { value: 'k' } });
    fireEvent.click(screen.getByTestId('wizard-next-1'));
    fireEvent.click(screen.getByTestId('wizard-test'));
    await waitFor(() =>
      expect(screen.getByTestId('wizard-test-result')).toHaveTextContent('连接被拒绝'),
    );
    fireEvent.change(screen.getByTestId('wizard-model-manual'), {
      target: { value: 'manual-model' },
    });
    fireEvent.click(screen.getByTestId('wizard-save'));
    await waitFor(() => expect(updateSettingsMock).toHaveBeenCalled());
  });

  it('does not claim completion before the backend acknowledges the save', async () => {
    let resolve!: () => void;
    updateSettingsMock.mockImplementation(
      () =>
        new Promise<void>((done) => {
          resolve = done;
        }),
    );
    renderWizard();
    fireEvent.click(screen.getByTestId('wizard-next-0'));
    fireEvent.change(screen.getByTestId('wizard-baseurl'), {
      target: { value: 'https://api.example.com/v1' },
    });
    fireEvent.change(screen.getByTestId('wizard-apikey'), { target: { value: 'test-key' } });
    fireEvent.click(screen.getByTestId('wizard-next-1'));
    fireEvent.change(screen.getByTestId('wizard-model-manual'), { target: { value: 'model' } });
    fireEvent.click(screen.getByTestId('wizard-save'));
    await waitFor(() => expect(updateSettingsMock).toHaveBeenCalled());
    expect(screen.queryByTestId('wizard-finish')).not.toBeInTheDocument();
    expect(screen.getByTestId('wizard-save')).toBeDisabled();
    resolve();
    await waitFor(() => expect(screen.getByTestId('wizard-finish')).toBeInTheDocument());
  });

  it('shows an unconfirmed save and permits retry instead of reporting success', async () => {
    updateSettingsMock.mockRejectedValue(new Error('offline'));
    renderWizard();
    fireEvent.click(screen.getByTestId('wizard-next-0'));
    fireEvent.change(screen.getByTestId('wizard-baseurl'), {
      target: { value: 'https://api.example.com/v1' },
    });
    fireEvent.change(screen.getByTestId('wizard-apikey'), { target: { value: 'test-key' } });
    fireEvent.click(screen.getByTestId('wizard-next-1'));
    fireEvent.change(screen.getByTestId('wizard-model-manual'), { target: { value: 'model' } });
    fireEvent.click(screen.getByTestId('wizard-save'));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('保存未确认'));
    expect(screen.queryByTestId('wizard-finish')).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId('wizard-save')).not.toBeDisabled());
  });

  it('跳过按钮不写入任何设置', () => {
    renderWizard();
    fireEvent.click(screen.getByTestId('wizard-skip'));
    expect(updateSettingsMock).not.toHaveBeenCalled();
  });

  it('formats and copies onboarding wizard state as Markdown and JSON', () => {
    const md = formatOnboardingWizardMarkdown({
      step: 1,
      protocol: 'openai-compatible',
      baseUrl: 'http://localhost:11434/v1',
      selectedModel: 'qwen2.5:7b',
      saved: false,
    });
    expect(md).toContain('# 首启配置向导状态 (Onboarding Wizard Summary)');
    expect(md).toContain('qwen2.5:7b');

    const parsed = JSON.parse(
      formatOnboardingWizardJson({
        step: 2,
        protocol: 'anthropic',
        baseUrl: '',
        selectedModel: '',
        saved: true,
      }),
    );
    expect(parsed.step).toBe(2);
    expect(parsed.saved).toBe(true);

    renderWizard();
  });
});

describe('OnboardingWizard — ONNX 首启引导', () => {
  beforeEach(() => {
    currentEndpoints = [];
    testConnectionMock.mockReset();
    updateSettingsMock.mockReset();
    updateSettingsMock.mockResolvedValue(undefined);
  });

  afterEach(() => {
    delete (window as unknown as { electronAPI?: unknown }).electronAPI;
  });

  async function driveToSaved() {
    testConnectionMock.mockResolvedValue({
      success: true,
      message: 'ok',
      latency: 5,
      discoveredModels: [{ id: 'gpt-x' }],
    });
    renderWizard();
    fireEvent.click(screen.getByTestId('wizard-next-0'));
    fireEvent.change(screen.getByTestId('wizard-baseurl'), {
      target: { value: 'https://api.example.com/v1' },
    });
    fireEvent.change(screen.getByTestId('wizard-apikey'), { target: { value: 'sk-1' } });
    fireEvent.click(screen.getByTestId('wizard-next-1'));
    fireEvent.click(screen.getByTestId('wizard-test'));
    await waitFor(() =>
      expect(screen.getByTestId('wizard-test-result')).toBeInTheDocument(),
    );
    fireEvent.change(screen.getByTestId('wizard-model'), { target: { value: 'gpt-x' } });
    fireEvent.click(screen.getByTestId('wizard-save'));
    await waitFor(() => expect(screen.getByTestId('wizard-finish')).toBeInTheDocument());
  }

  it('无 Electron 下载桥时不渲染语义模型下载入口', async () => {
    await driveToSaved();
    expect(screen.queryByTestId('wizard-embedder-download')).not.toBeInTheDocument();
  });

  it('Electron 下载桥可用 → 完成页可选下载，下载成功后尝试启用 onnx', async () => {
    const download = vi.fn().mockResolvedValue({ ok: true });
    const apiInvoke = vi.fn().mockResolvedValue({});
    (window as unknown as { electronAPI?: unknown }).electronAPI = {
      invoke: apiInvoke,
      modelDownload: { download },
    };
    await driveToSaved();
    expect(screen.getByTestId('wizard-embedder-download')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('wizard-embedder-download-button'));
    await waitFor(() => expect(download).toHaveBeenCalled());
    await waitFor(() =>
      expect(apiInvoke).toHaveBeenCalledWith('embedder_select', { mode: 'onnx' }),
    );
    await waitFor(() =>
      expect(screen.getByTestId('wizard-embedder-download-button')).toHaveTextContent(
        '语义模型已下载',
      ),
    );
  });
});
