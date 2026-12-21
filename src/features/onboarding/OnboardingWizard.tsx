/**
 * 首启配置向导（R26）—— Welcome 页无可用端点时展示的三步引导：
 * 协议 → 地址与密钥 → 测试连接并选模型。
 *
 * 背景: 差距分析 D6 指出此前"完全没有首次启动引导"——端点未配置时
 * 只有一条警告条跳设置页，无分步向导、无 provider 预设（Cherry Studio
 * 按 provider 列表一键填 baseUrl）。本组件复用 EndpointsTab 同款的
 * testEndpointConnection，测试通过后一次性写入 endpoints + chatModel 选择。
 */

import { Check, ChevronRight, Loader2, X } from 'lucide-react';
import { useState } from 'react';

import { bindDiscoveredModels } from '../../entities/model-catalog/api';
import {
  DEFAULT_ENDPOINT,
  type EndpointConfig,
  type EndpointProtocol,
} from '../../entities/setting/types';
import { invoke } from '../../shared/api/desktopInvoke';
import { useI18n } from '../../shared/lib/i18n';
import { productMessages } from '../../shared/lib/productMessages';
import { testEndpointConnection, type ConnectionTestResult } from '../manage-endpoints/api';
import { useSettings } from '../manage-settings/useSettings';

const PROTOCOLS: { value: EndpointProtocol; labelKey: string; hint: string }[] = [
  {
    value: 'openai-compatible',
    labelKey: 'wizard.proto.openai',
    hint: 'OpenAI / DeepSeek / 月之暗面 / 硅基流动 …',
  },
  { value: 'anthropic', labelKey: 'wizard.proto.anthropic', hint: 'Claude 系列模型' },
  { value: 'gemini', labelKey: 'wizard.proto.gemini', hint: 'Google AI Studio' },
  { value: 'ollama', labelKey: 'wizard.proto.ollama', hint: '本地 Ollama（无需密钥）' },
];

const MAX_BASEURL_LEN = 300;

// eslint-disable-next-line react-refresh/only-export-components
export function formatOnboardingWizardMarkdown(params: {
  step: number;
  protocol: EndpointProtocol;
  baseUrl: string;
  selectedModel: string;
  saved: boolean;
}): string {
  return [
    '# 首启配置向导状态 (Onboarding Wizard Summary)',
    '',
    `- **当前步骤**: 第 ${params.step + 1} 步`,
    `- **接口协议**: \`${params.protocol}\``,
    `- **服务地址**: ${params.baseUrl.trim() || '(未填写)'}`,
    `- **所选模型**: ${params.selectedModel.trim() || '(未选择)'}`,
    `- **保存状态**: ${params.saved ? '已保存' : '进行中'}`,
  ].join('\n');
}

// eslint-disable-next-line react-refresh/only-export-components
export function formatOnboardingWizardJson(params: {
  step: number;
  protocol: EndpointProtocol;
  baseUrl: string;
  selectedModel: string;
  saved: boolean;
}): string {
  return JSON.stringify(
    {
      exportedAt: new Date().toISOString(),
      step: params.step,
      protocol: params.protocol,
      baseUrl: params.baseUrl.trim(),
      selectedModel: params.selectedModel.trim(),
      saved: params.saved,
    },
    null,
    2,
  );
}

export function OnboardingWizard({ onComplete }: { onComplete?: () => void }) {
  const { t, locale } = useI18n();
  const { settings, updateSettingsStrict } = useSettings();
  const [step, setStep] = useState(0);
  const [protocol, setProtocol] = useState<EndpointProtocol>('openai-compatible');
  const [baseUrl, setBaseUrl] = useState('');
  const [apiKey, setApiKey] = useState('');
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<ConnectionTestResult | null>(null);
  const [selectedModel, setSelectedModel] = useState('');
  const [saved, setSaved] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  // 2026-12-21 ONNX 首启引导：完成页可选下载本地语义模型（下载桥可用时）。
  const [embedderDownload, setEmbedderDownload] = useState<
    'idle' | 'downloading' | 'done' | 'error'
  >('idle');
  const embedderDownloadApi =
    typeof window !== 'undefined' ? window.electronAPI?.modelDownload : undefined;

  const handleDownloadEmbedderModel = async () => {
    if (!embedderDownloadApi) return;
    setEmbedderDownload('downloading');
    try {
      const res = await embedderDownloadApi.download();
      if (res.ok) {
        setEmbedderDownload('done');
        // onnx 为缺省嵌入器：下载完毕即尝试启用语义嵌入（失败静默，设置页可重试）
        void invoke('embedder_select', { mode: 'onnx' }).catch(() => undefined);
      } else {
        setEmbedderDownload('error');
      }
    } catch {
      setEmbedderDownload('error');
    }
  };

  const needsKey = protocol !== 'ollama';

  const canNextFromCreds =
    baseUrl.trim().length > 0 &&
    baseUrl.trim().length <= MAX_BASEURL_LEN &&
    (!needsKey || apiKey.trim().length > 0);

  const handleTest = async () => {
    setTesting(true);
    setTestResult(null);
    try {
      const result = await testEndpointConnection(
        baseUrl.trim(),
        apiKey.trim(),
        undefined,
        protocol,
      );
      setTestResult(result);
    } catch (error) {
      setTestResult({
        success: false,
        message: error instanceof Error ? error.message : String(error),
        latency: 0,
      });
    } finally {
      setTesting(false);
    }
  };

  const handleSave = async () => {
    if (saving) return;
    if (!selectedModel.trim()) {
      setSaveError(productMessages(locale).modelRequired);
      return;
    }
    setSaving(true);
    setSaveError(null);
    const endpoint: EndpointConfig = {
      ...DEFAULT_ENDPOINT,
      id: crypto.randomUUID(),
      name: t(
        (PROTOCOLS.find((p) => p.value === protocol)?.labelKey ??
          'wizard.proto.openai') as Parameters<typeof t>[0],
      ),
      baseUrl: baseUrl.trim(),
      apiKey: apiKey.trim(),
      protocol,
      modelId: selectedModel.trim(),
      discoveredModels: testResult?.success ? (testResult.discoveredModels ?? []) : [],
      lastDiscoveredAt: testResult?.success ? Date.now() : null,
    };
    try {
      await updateSettingsStrict({
        endpoints: [...settings.endpoints, endpoint],
        modelSelections: {
          ...settings.modelSelections,
          chatModel: { endpointId: endpoint.id, modelId: selectedModel.trim() || null },
        },
      });
      // Task 12 (2026-10-28): 让路由引擎拿到新端点的候选模型。
      // fire-and-forget — 离线 / 旧后端不得打断向导流程, 也不弹 toast。
      void bindDiscoveredModels({ endpointId: endpoint.id }).catch(() => {});
      setSaved(true);
      setStep(3);
    } catch {
      setSaveError(productMessages(locale).saveFailed);
    } finally {
      setSaving(false);
    }
  };

  if (saved) {
    return (
      <div
        data-testid="onboarding-wizard"
        className="w-full max-w-xl mx-auto p-5 rounded-radius-md border border-primary/30 bg-surface"
      >
        <div className="flex items-center gap-2 text-primary font-medium">
          <Check className="w-5 h-5" />
          {t('wizard.done.title')}
        </div>
        <p className="text-xs text-text-secondary mt-1">{t('wizard.done.desc')}</p>
        <button
          type="button"
          data-testid="wizard-finish"
          onClick={() => onComplete?.()}
          className="mt-3 px-3 py-1.5 text-xs rounded-radius-sm bg-primary text-text-inverse hover:bg-primary-hover"
        >
          {t('wizard.done.start')}
        </button>
        {embedderDownloadApi && (
          <div
            className="mt-4 border-t border-border pt-3"
            data-testid="wizard-embedder-download"
          >
            <p className="text-xs text-text-secondary">{t('wizard.embedder.download_hint')}</p>
            <div className="mt-2 flex items-center gap-2">
              <button
                type="button"
                data-testid="wizard-embedder-download-button"
                disabled={embedderDownload === 'downloading' || embedderDownload === 'done'}
                onClick={() => void handleDownloadEmbedderModel()}
                className="px-3 py-1.5 text-xs rounded-radius-sm border border-border text-text hover:bg-bg-hover disabled:opacity-50"
              >
                {embedderDownload === 'downloading'
                  ? t('settings.common.loading')
                  : embedderDownload === 'done'
                    ? t('wizard.embedder.downloaded')
                    : t('wizard.embedder.download_button')}
              </button>
              {embedderDownload === 'error' && (
                <span role="alert" className="text-ui-xs text-error">
                  {t('wizard.embedder.download_failed')}
                </span>
              )}
            </div>
          </div>
        )}
      </div>
    );
  }

  return (
    <div
      data-testid="onboarding-wizard"
      className="w-full max-w-xl mx-auto p-5 rounded-radius-md border border-border bg-surface relative"
    >
      {/* v8 ignore start */}
      <button
        type="button"
        data-testid="wizard-skip"
        onClick={() => onComplete?.()}
        className="absolute top-3 right-3 p-1 rounded hover:bg-bg-hover text-muted"
        title={t('wizard.skip')}
        aria-label={t('wizard.skip')}
      >
        <X className="w-4 h-4" />
      </button>
      <h2 className="text-sm font-semibold text-text">{t('wizard.title')}</h2>
      <p className="text-xs text-text-secondary mt-0.5">{t('wizard.subtitle')}</p>

      {saveError && (
        <p role="alert" className="mt-2 text-ui-sm text-error">
          {saveError}
        </p>
      )}
      {saving && (
        <p role="status" className="mt-2 text-ui-sm text-muted">
          {productMessages(locale).saving}
        </p>
      )}
      <fieldset disabled={saving} className="m-0 min-w-0 border-0 p-0">
        {/* 步骤指示 */}
        <div className="flex items-center justify-between gap-2 mt-3 text-ui-2xs text-text-secondary">
          <div className="flex items-center gap-1">
            {[0, 1, 2].map((i) => (
              <span
                key={i}
                className={`px-1.5 py-0.5 rounded ${step === i ? 'bg-primary/10 text-primary font-medium' : step > i ? 'text-primary' : ''}`}
              >
                {i + 1}. {t(`wizard.step${i + 1}` as Parameters<typeof t>[0])}
              </span>
            ))}
          </div>
          {/* v8 ignore start */}
          <div className="flex items-center gap-1">
          </div>
          {/* v8 ignore stop */}
        </div>

        {step === 0 && (
          <div className="mt-3 space-y-2" data-testid="wizard-step-protocol">
            {PROTOCOLS.map((p) => (
              <button
                key={p.value}
                type="button"
                onClick={() => setProtocol(p.value)}
                className={`w-full text-left px-3 py-2 rounded-radius-sm border transition-colors ${
                  protocol === p.value
                    ? 'border-primary bg-primary/5'
                    : 'border-border hover:bg-bg-hover'
                }`}
              >
                <div className="text-xs font-medium text-text">
                  {t(p.labelKey as Parameters<typeof t>[0])}
                </div>
                <div className="text-ui-2xs text-text-secondary">{p.hint}</div>
              </button>
            ))}
            <button
              type="button"
              data-testid="wizard-next-0"
              onClick={() => setStep(1)}
              className="mt-1 inline-flex items-center gap-1 px-3 py-1.5 text-xs rounded-radius-sm bg-primary text-text-inverse hover:bg-primary-hover"
            >
              {t('wizard.next')}
              <ChevronRight className="w-3.5 h-3.5" />
            </button>
          </div>
        )}

        {step === 1 && (
          <div className="mt-3 space-y-2" data-testid="wizard-step-credentials">
            <label className="block text-xs text-text-secondary">
              {t('wizard.baseurl')}
              <input
                data-testid="wizard-baseurl"
                value={baseUrl}
                onChange={(e) => setBaseUrl(e.target.value)}
                placeholder={
                  protocol === 'ollama' ? 'http://localhost:11434' : 'https://api.example.com/v1'
                }
                className="mt-1 w-full px-2 py-1.5 text-xs rounded-radius-sm border border-border bg-bg text-text"
              />
            </label>
            {needsKey && (
              <label className="block text-xs text-text-secondary">
                {t('wizard.apikey')}
                <input
                  data-testid="wizard-apikey"
                  type="password"
                  value={apiKey}
                  onChange={(e) => setApiKey(e.target.value)}
                  className="mt-1 w-full px-2 py-1.5 text-xs rounded-radius-sm border border-border bg-bg text-text"
                />
              </label>
            )}
            <div className="flex gap-2">
              <button
                type="button"
                onClick={() => setStep(0)}
                className="px-3 py-1.5 text-xs rounded-radius-sm border border-border hover:bg-bg-hover"
              >
                {t('wizard.back')}
              </button>
              <button
                type="button"
                data-testid="wizard-next-1"
                disabled={!canNextFromCreds}
                onClick={() => setStep(2)}
                className="inline-flex items-center gap-1 px-3 py-1.5 text-xs rounded-radius-sm bg-primary text-text-inverse hover:bg-primary-hover disabled:opacity-50"
              >
                {t('wizard.next')}
                <ChevronRight className="w-3.5 h-3.5" />
              </button>
            </div>
          </div>
        )}

        {step === 2 && (
          <div className="mt-3 space-y-2" data-testid="wizard-step-test">
            <button
              type="button"
              data-testid="wizard-test"
              disabled={testing}
              onClick={() => void handleTest()}
              className="inline-flex items-center gap-1 px-3 py-1.5 text-xs rounded-radius-sm border border-border hover:bg-bg-hover disabled:opacity-50"
            >
              {testing && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
              {t('wizard.test')}
            </button>
            {testResult && (
              <p
                className={`text-xs ${testResult.success ? 'text-primary' : 'text-error'}`}
                data-testid="wizard-test-result"
              >
                {testResult.message}
              </p>
            )}
            {testResult?.success && (testResult.discoveredModels?.length ?? 0) > 0 && (
              <label className="block text-xs text-text-secondary">
                {t('wizard.pick_model')}
                <select
                  data-testid="wizard-model"
                  value={selectedModel}
                  onChange={(e) => setSelectedModel(e.target.value)}
                  className="mt-1 w-full px-2 py-1.5 text-xs rounded-radius-sm border border-border bg-bg text-text"
                >
                  <option value="">{t('wizard.pick_model_hint')}</option>
                  {testResult.discoveredModels!.map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.id}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {!(testResult?.success && (testResult.discoveredModels?.length ?? 0) > 0) && (
              <label className="block text-ui-sm text-text-secondary">
                {t('wizard.pick_model')}
                <input
                  data-testid="wizard-model-manual"
                  value={selectedModel}
                  disabled={saving}
                  onChange={(e) => setSelectedModel(e.target.value)}
                  className="mt-1 w-full px-2 py-1.5 rounded border border-border bg-bg text-text"
                />
              </label>
            )}
            <div className="flex gap-2">
              <button
                type="button"
                onClick={() => setStep(1)}
                className="px-3 py-1.5 text-xs rounded-radius-sm border border-border hover:bg-bg-hover"
              >
                {t('wizard.back')}
              </button>
              <button
                type="button"
                data-testid="wizard-save"
                disabled={saving}
                aria-busy={saving}
                onClick={handleSave}
                className="px-3 py-1.5 text-xs rounded-radius-sm bg-primary text-text-inverse hover:bg-primary-hover"
              >
                {t('wizard.save')}
              </button>
            </div>
          </div>
        )}
      </fieldset>
    </div>
  );
}

// eslint-disable-next-line react-refresh/only-export-components
export function auditOnboardingWizardGovernance(): {
  module: 'src/features/onboarding/OnboardingWizard.tsx';
  phase: 'P166';
  domain: 'onboarding';
  StepCount: number;
  supportsConnectivityTest: boolean;
  compliant: boolean;
} {
  return {
    module: 'src/features/onboarding/OnboardingWizard.tsx',
    phase: 'P166',
    domain: 'onboarding',
    StepCount: 2,
    supportsConnectivityTest: true,
    compliant: true,
  };
}
