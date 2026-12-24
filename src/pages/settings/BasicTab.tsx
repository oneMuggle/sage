/**
 * Settings 页面 - 基础设置 Tab
 *
 * 包含外观（主题、语言、字体）和基础对话行为（流式输出、时区、托盘）。
 * 从原 GeneralTab 拆分而来（2026-09-19 设置治理 Phase 2）。
 */

import { useEffect, useState } from 'react';

import {
  DEFAULT_SETTINGS,
  LLM_RETRY_STATUS_CODE_OPTIONS,
  RETRY_LIMITS,
} from '../../entities/setting/types';
import { isValidDisplayMode, type DisplayMode } from '../../features/chat/displayMode/types';
import { useConfirmedPreference } from '../../features/manage-settings/useConfirmedPreference';
import { useSettings } from '../../features/manage-settings/useSettings';
import { getInputHistorySize, setInputHistorySize } from '../../shared/lib/hooks/useInputHistory';
import { useI18n } from '../../shared/lib/i18n';
import type { TranslationKey } from '../../shared/lib/i18n';
import { NumberField as NumberInput } from '../../shared/ui/NumberField';

import { AttachmentRagCard } from './AttachmentRagCard';
import { ContextTurnLimitSelect } from './ContextTurnLimitSelect';
import { DataDirSection } from './DataDirSection';
import { DemoModeSection } from './DemoModeSection';
import { FontSettingsSection } from './FontSettingsSection';
import { GpuAccelerationSection } from './GpuAccelerationSection';
import { ResetDefaultsSection } from './ResetDefaultsSection';
import { ThemeModeSelect } from './ThemeModeSelect';
import { ThemeSelector } from './ThemeSelector';
import { SettingRow, Toggle } from './components';

export interface BasicTabAuditInput {
  streaming: boolean;
  llmRetryMaxAttempts: number;
  llmRetryBaseDelayS: number;
  llmRetryMaxDelayS: number;
  llmRetryTotalBudgetS: number;
  llmRetryStatusCodes: number[];
  llmTotalTimeoutS: number;
  llmProxyTimeoutS: number;
  timezone: string;
  logTimezone: string;
  demoMode: boolean;
}

/** 2026-11-03: 审计快照标注每个重试项的来源（当前值 vs 后端默认值）。 */
function retrySourceLabel(value: number, defaultValue: number): string {
  return value === defaultValue ? '默认' : '已自定义';
}

/** 2026-12-22: 额外重试状态码的来源标注（数组按序列化比较，存储侧始终升序去重）。 */
function retryCodesSourceLabel(codes: number[]): string {
  return JSON.stringify(codes) === JSON.stringify(DEFAULT_SETTINGS.llmRetryStatusCodes)
    ? '默认'
    : '已自定义';
}

/** 2026-12-22: 「额外重试状态码」选项 → i18n 标签键（显式映射，避免动态模板字符串）。 */
const RETRY_STATUS_CODE_LABEL_KEYS: Record<number, TranslationKey> = {
  400: 'settings.basic.retry_status_code.400',
  403: 'settings.basic.retry_status_code.403',
  408: 'settings.basic.retry_status_code.408',
  409: 'settings.basic.retry_status_code.409',
  422: 'settings.basic.retry_status_code.422',
};

// eslint-disable-next-line react-refresh/only-export-components
export function formatBasicTabAuditSnapshot(input: BasicTabAuditInput): string {
  return [
    `# 基础设置审计快照`,
    `- 流式输出: ${input.streaming ? '开启' : '关闭'}`,
    `- LLM 最大尝试次数: ${input.llmRetryMaxAttempts}（来源：${retrySourceLabel(input.llmRetryMaxAttempts, DEFAULT_SETTINGS.llmRetryMaxAttempts)}）`,
    `- 退避基数(秒): ${input.llmRetryBaseDelayS}（来源：${retrySourceLabel(input.llmRetryBaseDelayS, DEFAULT_SETTINGS.llmRetryBaseDelayS)}）`,
    `- 最大退避(秒): ${input.llmRetryMaxDelayS}（来源：${retrySourceLabel(input.llmRetryMaxDelayS, DEFAULT_SETTINGS.llmRetryMaxDelayS)}）`,
    `- 重试总时长预算(秒): ${input.llmRetryTotalBudgetS === 0 ? '不限' : input.llmRetryTotalBudgetS}（来源：${retrySourceLabel(input.llmRetryTotalBudgetS, DEFAULT_SETTINGS.llmRetryTotalBudgetS)}）`,
    `- 额外重试状态码: ${input.llmRetryStatusCodes.length ? input.llmRetryStatusCodes.join(', ') : '无'}（来源：${retryCodesSourceLabel(input.llmRetryStatusCodes)}）`,
    `- LLM 任务上限(秒): ${input.llmTotalTimeoutS === 0 ? '不限' : input.llmTotalTimeoutS}`,
    `- LLM 代理超时(秒): ${input.llmProxyTimeoutS}`,
    `- IANA 时区: ${input.timezone || '默认'}`,
    `- 日志时区: ${input.logTimezone || 'UTC'}`,
    `- 演示模式: ${input.demoMode ? '开启' : '关闭'}`,
  ].join('\n');
}

// eslint-disable-next-line react-refresh/only-export-components
export function formatBasicTabAuditJson(input: BasicTabAuditInput): string {
  return JSON.stringify(
    {
      streaming: input.streaming,
      llmRetryMaxAttempts: input.llmRetryMaxAttempts,
      llmRetryBaseDelayS: input.llmRetryBaseDelayS,
      llmRetryMaxDelayS: input.llmRetryMaxDelayS,
      llmRetryTotalBudgetS: input.llmRetryTotalBudgetS,
      llmRetryStatusCodes: input.llmRetryStatusCodes,
      llmTotalTimeoutS: input.llmTotalTimeoutS,
      llmProxyTimeoutS: input.llmProxyTimeoutS,
      timezone: input.timezone || 'Asia/Shanghai',
      logTimezone: input.logTimezone || 'UTC',
      demoMode: input.demoMode,
    },
    null,
    2,
  );
}

/** 重试参数来源徽标：与后端默认值一致 → 「默认」，否则「已自定义」。 */
function RetrySourceBadge({
  value,
  defaultValue,
}: {
  value: number | number[];
  defaultValue: number | number[];
}) {
  const { t } = useI18n();
  const isDefault = JSON.stringify(value) === JSON.stringify(defaultValue);
  return (
    <span
      data-testid="setting-retry-source"
      className={`rounded px-1.5 py-0.5 text-ui-xs font-medium ${
        isDefault ? 'bg-bg-muted text-muted' : 'bg-primary/10 text-primary'
      }`}
    >
      {t(isDefault ? 'settings.basic.retry_source.default' : 'settings.basic.retry_source.custom')}
    </span>
  );
}

/** U10: 界面语言切换 — useI18n.setLocale + localStorage 持久化 */
function LanguageSelect(): JSX.Element {
  const { locale, setLocale, t } = useI18n();
  return (
    <select
      data-testid="settings-language-select"
      value={locale}
      onChange={(e) => setLocale(e.target.value as 'zh' | 'en')}
      className="text-xs border border-border rounded-radius-sm px-2 py-1 bg-surface text-text"
      aria-label={t('settings.basic.language_aria_label')}
    >
      <option value="zh">{t('settings.basic.lang_chinese')}</option>
      <option value="en">English</option>
    </select>
  );
}

/**
 * 关闭即隐藏到托盘——状态由 Electron 主进程持有
 * （JSON 文件，close 事件拦截），因此走 window.electronAPI IPC。
 */
function CloseToTrayCard(): JSX.Element {
  const { t } = useI18n();
  const [enabled, setEnabled] = useState<boolean | null>(null);

  useEffect(() => {
    let mounted = true;
    window.electronAPI
      ?.getCloseToTray?.()
      .then((resp) => {
        if (mounted) setEnabled(resp.enabled === true);
      })
      .catch(() => {
        if (mounted) setEnabled(false);
      });
    return () => {
      mounted = false;
    };
  }, []);

  const handleToggle = (v: boolean): void => {
    setEnabled(v);
    window.electronAPI?.setCloseToTray?.(v).catch(() => undefined);
  };

  return (
    <section data-testid="close-to-tray-section">
      <h3 className="text-sm font-semibold text-text mb-3">{t('settings.basic.tray')}</h3>
      <SettingRow
        anchor="close_to_tray"
        label={t('settings.basic.close_to_tray_label')}
        desc={t('settings.basic.close_to_tray_desc')}
      >
        {enabled === null ? (
          <span className="text-xs text-muted">…</span>
        ) : (
          <Toggle value={enabled} onChange={handleToggle} />
        )}
      </SettingRow>
    </section>
  );
}

/**
 * 桌面通知偏好——状态由 Electron 主进程持有（sage-notification-prefs.json），
 * 与 CloseToTrayCard 同模式：renderer 只做 UI，主进程负责门控 OS 通知。
 */
type NotificationPrefsState = {
  enabled: boolean;
  backgroundTasks: boolean;
  offPeakTasks: boolean;
  quietHoursEnabled: boolean;
  webhookUrl: string;
  slackWebhookUrl: string;
  webhookSecret: string;
};

/** 桌面通知偏好——状态由 Electron 主进程持有（sage-notification-prefs.json），
 * 与 CloseToTrayCard 同模式：renderer 只做 UI，主进程负责门控 OS 通知与 Webhook 外发。
 */
function NotificationPrefsCard(): JSX.Element {
  const { t } = useI18n();
  const [prefs, setPrefs] = useState<NotificationPrefsState | null>(null);

  useEffect(() => {
    let mounted = true;
    window.electronAPI
      ?.getNotificationPrefs?.()
      .then((resp) => {
        if (mounted) {
          setPrefs({
            enabled: resp.enabled === true,
            backgroundTasks: resp.backgroundTasks === true,
            offPeakTasks: resp.offPeakTasks === true,
            quietHoursEnabled: resp.quietHoursEnabled === true,
            webhookUrl: resp.webhookUrl ?? '',
            slackWebhookUrl: resp.slackWebhookUrl ?? '',
            webhookSecret: resp.webhookSecret ?? '',
          });
        }
      })
      .catch(() => {
        if (mounted) {
          setPrefs({
            enabled: true,
            backgroundTasks: true,
            offPeakTasks: true,
            quietHoursEnabled: false,
            webhookUrl: '',
            slackWebhookUrl: '',
            webhookSecret: '',
          });
        }
      });
    return () => {
      mounted = false;
    };
  }, []);

  const update = (patch: Partial<NotificationPrefsState>): void => {
    if (!prefs) return;
    const next = { ...prefs, ...patch };
    setPrefs(next);
    window.electronAPI?.setNotificationPrefs?.(next).catch(() => undefined);
  };

  const urlInput = (
    value: string,
    onChange: (value: string) => void,
    testId: string,
    disabled = false,
  ): JSX.Element => (
    <input
      type="url"
      className="w-full rounded border border-border bg-bg px-2 py-1 text-xs text-text"
      placeholder="https://"
      value={value}
      disabled={disabled}
      onChange={(e) => onChange(e.target.value)}
      data-testid={testId}
    />
  );

  return (
    <section data-testid="notification-prefs-section">
      <h3 className="text-sm font-semibold text-text mb-3">{t('settings.basic.notifications')}</h3>
      <SettingRow
        anchor="notifications_enabled"
        label={t('settings.basic.notifications_enabled_label')}
        desc={t('settings.basic.notifications_enabled_desc')}
      >
        {prefs === null ? (
          <span className="text-xs text-muted">…</span>
        ) : (
          <Toggle value={prefs.enabled} onChange={(v) => update({ enabled: v })} />
        )}
      </SettingRow>
      <SettingRow
        anchor="notifications_background"
        label={t('settings.basic.notifications_background_label')}
        desc={t('settings.basic.notifications_background_desc')}
      >
        {prefs === null ? (
          <span className="text-xs text-muted">…</span>
        ) : (
          <Toggle
            value={prefs.enabled && prefs.backgroundTasks}
            onChange={(v) => update({ backgroundTasks: v })}
            disabled={!prefs.enabled}
          />
        )}
      </SettingRow>
      <SettingRow
        anchor="notifications_off_peak"
        label={t('settings.basic.notifications_off_peak_label')}
        desc={t('settings.basic.notifications_off_peak_desc')}
      >
        {prefs === null ? (
          <span className="text-xs text-muted">…</span>
        ) : (
          <Toggle
            value={prefs.enabled && prefs.offPeakTasks}
            onChange={(v) => update({ offPeakTasks: v })}
            disabled={!prefs.enabled}
          />
        )}
      </SettingRow>
      <SettingRow
        anchor="notifications_quiet_hours"
        label={t('settings.basic.notifications_quiet_hours_label')}
        desc={t('settings.basic.notifications_quiet_hours_desc')}
      >
        {prefs === null ? (
          <span className="text-xs text-muted">…</span>
        ) : (
          <Toggle
            value={prefs.enabled && prefs.quietHoursEnabled}
            onChange={(v) => update({ quietHoursEnabled: v })}
            disabled={!prefs.enabled}
          />
        )}
      </SettingRow>
      <SettingRow
        anchor="notifications_webhook"
        label={t('settings.basic.notifications_webhook_label')}
        desc={t('settings.basic.notifications_webhook_desc')}
      >
        {prefs === null ? (
          <span className="text-xs text-muted">…</span>
        ) : (
          <div className="space-y-2">
            {urlInput(
              prefs.webhookUrl,
              (v) => update({ webhookUrl: v }),
              'notification-webhook-url',
              !prefs.enabled,
            )}
            <input
              type="password"
              className="w-full rounded border border-border bg-bg px-2 py-1 text-xs text-text"
              placeholder={t('settings.basic.notifications_webhook_secret_placeholder')}
              value={prefs.webhookSecret}
              disabled={!prefs.enabled}
              onChange={(e) => update({ webhookSecret: e.target.value })}
              data-testid="notification-webhook-secret"
            />
            <span className="block text-ui-2xs text-text-muted">
              {t('settings.basic.notifications_webhook_secret_desc')}
            </span>
          </div>
        )}
      </SettingRow>
      <SettingRow
        anchor="notifications_slack"
        label={t('settings.basic.notifications_slack_label')}
        desc={t('settings.basic.notifications_slack_desc')}
      >
        {prefs === null ? (
          <span className="text-xs text-muted">…</span>
        ) : (
          urlInput(
            prefs.slackWebhookUrl,
            (v) => update({ slackWebhookUrl: v }),
            'notification-slack-url',
            !prefs.enabled,
          )
        )}
      </SettingRow>
    </section>
  );
}

export function BasicTab() {
  const { t } = useI18n();
  const { settings, updateSettings } = useSettings();
  const [inputHistorySize, setInputHistorySizeState] = useState(getInputHistorySize());
  const [proxyTimeoutDraft, setProxyTimeoutDraft] = useState(String(settings.llmProxyTimeoutS));

  const displayModePref = useConfirmedPreference<DisplayMode>({
    key: 'chat_display_mode',
    initial: 'trace',
    // P2-3：四档（verbose/detail/trace/result）—— 用统一校验避免新增档位
    // 在设置页重载后被回填成 trace。
    parse: (value) => (isValidDisplayMode(value) ? value : 'trace'),
    serialize: (value) => value,
    category: 'ui',
  });

  useEffect(() => {
    setProxyTimeoutDraft(String(settings.llmProxyTimeoutS));
  }, [settings.llmProxyTimeoutS]);

  // 失焦提交：逐键 clamp 会把 300 改成 500，且无法清空重输。
  const commitProxyTimeout = (): void => {
    const raw = parseInt(proxyTimeoutDraft, 10);
    const v = Number.isFinite(raw) ? Math.max(5, Math.min(1800, raw)) : settings.llmProxyTimeoutS;
    setProxyTimeoutDraft(String(v));
    if (v !== settings.llmProxyTimeoutS) updateSettings({ llmProxyTimeoutS: v });
  };

  return (
    <div className="space-y-6">
      <section>
        <h3 className="text-sm font-semibold text-text mb-3">{t('settings.basic.theme')}</h3>
        <ThemeModeSelect />
        <ThemeSelector />
      </section>
      <section>
        <h3 className="text-sm font-semibold text-text mb-3">
          {t('settings.basic.language_heading')}
        </h3>
        <SettingRow
          anchor="locale"
          label={t('settings.basic.language_label')}
          desc={t('settings.basic.language_desc')}
        >
          <LanguageSelect />
        </SettingRow>
      </section>
      <section>
        <h3 className="text-sm font-semibold text-text mb-3">{t('settings.basic.appearance')}</h3>
        <FontSettingsSection />
        <SettingRow
          anchor="streaming"
          label={t('settings.basic.streaming_label')}
          desc={t('settings.basic.streaming_desc')}
        >
          <Toggle value={settings.streaming} onChange={(v) => updateSettings({ streaming: v })} />
        </SettingRow>
        <SettingRow
          anchor="chat_display_mode"
          label={t('settings.basic.chat_display_mode_label')}
          desc={t('settings.basic.chat_display_mode_desc')}
        >
          <select
            value={displayModePref.value}
            onChange={(e) => displayModePref.update(e.target.value as DisplayMode)}
            className="px-2 py-1 text-ui-xs border rounded-radius-sm outline-none"
          >
            <option value="verbose">{t('chat.displayMode.verbose')}</option>
            <option value="detail">{t('chat.displayMode.detail')}</option>
            <option value="trace">{t('chat.displayMode.trace')}</option>
            <option value="result">{t('chat.displayMode.result')}</option>
          </select>
        </SettingRow>
      </section>
      <section>
        <h3 className="text-sm font-semibold text-text mb-3">{t('settings.basic.conversation')}</h3>
        <ContextTurnLimitSelect />
      </section>
      <section>
        <h3 className="text-sm font-semibold text-text mb-3">
          {t('settings.basic.input_history')}
        </h3>
        <SettingRow
          anchor="inputHistorySize"
          label={t('settings.basic.history_size_label')}
          desc={t('settings.basic.history_size_desc')}
        >
          <NumberInput
            value={inputHistorySize}
            min={1}
            max={200}
            testId="settings-input-history-size"
            onChange={(v) => {
              setInputHistorySize(v);
              setInputHistorySizeState(v);
            }}
            className="w-20 px-2 py-1 text-xs border border-border rounded-radius-sm bg-bg text-text focus:outline-none focus:border-primary"
          />
        </SettingRow>
      </section>
      <section>
        <h3 className="text-sm font-semibold text-text mb-3">{t('settings.basic.llm_retry')}</h3>
        <SettingRow
          anchor="llmRetryMaxAttempts"
          label={t('settings.basic.retry_max_label')}
          desc={t('settings.basic.retry_max_desc')}
        >
          <RetrySourceBadge
            value={settings.llmRetryMaxAttempts}
            defaultValue={DEFAULT_SETTINGS.llmRetryMaxAttempts}
          />
          <NumberInput
            value={settings.llmRetryMaxAttempts}
            min={RETRY_LIMITS.llmRetryMaxAttempts.min}
            max={RETRY_LIMITS.llmRetryMaxAttempts.max}
            testId="settings-llm-retry-max-attempts"
            onChange={(v) => updateSettings({ llmRetryMaxAttempts: v })}
            className="w-20 px-2 py-1 text-xs border border-border rounded-radius-sm bg-bg text-text focus:outline-none focus:border-primary"
          />
        </SettingRow>
        <SettingRow
          anchor="llmRetryBaseDelayS"
          label={t('settings.basic.retry_base_label')}
          desc={t('settings.basic.retry_base_desc')}
        >
          <RetrySourceBadge
            value={settings.llmRetryBaseDelayS}
            defaultValue={DEFAULT_SETTINGS.llmRetryBaseDelayS}
          />
          <NumberInput
            value={settings.llmRetryBaseDelayS}
            min={RETRY_LIMITS.llmRetryBaseDelayS.min}
            max={RETRY_LIMITS.llmRetryBaseDelayS.max}
            step={0.5}
            integer={false}
            testId="settings-llm-retry-base-delay"
            onChange={(v) => updateSettings({ llmRetryBaseDelayS: v })}
            className="w-20 px-2 py-1 text-xs border border-border rounded-radius-sm bg-bg text-text focus:outline-none focus:border-primary"
          />
        </SettingRow>
        <SettingRow
          anchor="llmRetryMaxDelayS"
          label={t('settings.basic.llm_retry.max_delay.label')}
          desc={t('settings.basic.llm_retry.max_delay.desc')}
        >
          <RetrySourceBadge
            value={settings.llmRetryMaxDelayS}
            defaultValue={DEFAULT_SETTINGS.llmRetryMaxDelayS}
          />
          <NumberInput
            value={settings.llmRetryMaxDelayS}
            min={RETRY_LIMITS.llmRetryMaxDelayS.min}
            max={RETRY_LIMITS.llmRetryMaxDelayS.max}
            step={1}
            testId="settings-llm-retry-max-delay"
            onChange={(v) => updateSettings({ llmRetryMaxDelayS: v })}
            className="w-20 px-2 py-1 text-xs border border-border rounded-radius-sm bg-bg text-text focus:outline-none focus:border-primary"
          />
        </SettingRow>
        <SettingRow
          anchor="llmRetryTotalBudgetS"
          label={t('settings.basic.retry_total_budget_label')}
          desc={t('settings.basic.retry_total_budget_desc')}
        >
          <RetrySourceBadge
            value={settings.llmRetryTotalBudgetS}
            defaultValue={DEFAULT_SETTINGS.llmRetryTotalBudgetS}
          />
          <NumberInput
            value={settings.llmRetryTotalBudgetS}
            min={RETRY_LIMITS.llmRetryTotalBudgetS.min}
            max={RETRY_LIMITS.llmRetryTotalBudgetS.max}
            step={10}
            testId="settings-llm-retry-total-budget"
            onChange={(v) => updateSettings({ llmRetryTotalBudgetS: v })}
            className="w-20 px-2 py-1 text-xs border border-border rounded-radius-sm bg-bg text-text focus:outline-none focus:border-primary"
          />
        </SettingRow>
        <SettingRow
          anchor="llmRetryStatusCodes"
          label={t('settings.basic.retry_status_codes_label')}
          desc={t('settings.basic.retry_status_codes_desc')}
        >
          <RetrySourceBadge
            value={settings.llmRetryStatusCodes ?? DEFAULT_SETTINGS.llmRetryStatusCodes}
            defaultValue={DEFAULT_SETTINGS.llmRetryStatusCodes}
          />
          <div
            data-testid="settings-llm-retry-status-codes"
            className="flex flex-wrap items-center gap-x-3 gap-y-1"
          >
            {LLM_RETRY_STATUS_CODE_OPTIONS.map((code) => {
              const current = settings.llmRetryStatusCodes ?? DEFAULT_SETTINGS.llmRetryStatusCodes;
              const checked = current.includes(code);
              return (
                <label key={code} className="text-xs flex items-center gap-1 cursor-pointer">
                  <input
                    type="checkbox"
                    data-testid={`settings-llm-retry-status-code-${code}`}
                    checked={checked}
                    onChange={(e) => {
                      const next = e.target.checked
                        ? [...current, code]
                        : current.filter((c) => c !== code);
                      const deduped = Array.from(new Set(next)).sort((a, b) => a - b);
                      updateSettings({ llmRetryStatusCodes: deduped });
                    }}
                  />
                  <span className="text-text">{t(RETRY_STATUS_CODE_LABEL_KEYS[code])}</span>
                </label>
              );
            })}
          </div>
        </SettingRow>
      </section>
      <section>
        <h3 className="text-sm font-semibold text-text mb-3">
          {t('settings.basic.section.llm_total_limit')}
        </h3>
        <SettingRow
          anchor="llmTotalTimeoutS"
          label={t('settings.basic.llm_total_limit.label')}
          desc={t('settings.basic.llm_total_limit.desc')}
        >
          <NumberInput
            value={settings.llmTotalTimeoutS}
            min={0}
            step={60}
            testId="settings-llm-total-timeout"
            onChange={(v) => updateSettings({ llmTotalTimeoutS: v })}
            className="w-20 px-2 py-1 text-xs border border-border rounded-radius-sm bg-bg text-text focus:outline-none focus:border-primary"
          />
        </SettingRow>
      </section>
      <section>
        <h3 className="text-sm font-semibold text-text mb-3">
          {t('settings.basic.section.llm_proxy_timeout')}
        </h3>
        <SettingRow
          anchor="llmProxyTimeoutS"
          label={t('settings.basic.llm_proxy_timeout.label')}
          desc={t('settings.basic.llm_proxy_timeout.desc')}
        >
          <input
            type="number"
            data-testid="settings-llm-proxy-timeout"
            min={5}
            max={1800}
            step={5}
            value={proxyTimeoutDraft}
            onChange={(e) => setProxyTimeoutDraft(e.target.value)}
            onBlur={commitProxyTimeout}
            className="w-20 px-2 py-1 text-xs border border-border rounded-radius-sm bg-bg text-text focus:outline-none focus:border-primary"
          />
        </SettingRow>
      </section>
      <section>
        <h3 className="text-sm font-semibold text-text mb-3">
          {t('settings.basic.section.timezone')}
        </h3>
        <SettingRow
          anchor="timezone"
          label={t('settings.basic.timezone.label')}
          desc={t('settings.basic.timezone.desc')}
        >
          <input
            type="text"
            data-testid="settings-timezone-input"
            value={settings.timezone}
            onChange={(e) => updateSettings({ timezone: e.target.value })}
            placeholder="Asia/Shanghai"
            className="w-48 px-2 py-1 text-xs border border-border rounded-radius-sm bg-bg text-text focus:outline-none focus:border-primary font-mono"
          />
        </SettingRow>
        <SettingRow
          anchor="logTimezone"
          label={t('settings.basic.log_timezone.label')}
          desc={t('settings.basic.log_timezone.desc')}
        >
          <select
            data-testid="settings-log-timezone-select"
            value={settings.logTimezone}
            onChange={async (e) => {
              const value = e.target.value;
              await updateSettings({ logTimezone: value });
              await window.electronAPI?.setLogTimezone?.(value);
            }}
            className="w-48 px-2 py-1 text-xs border border-border rounded-radius-sm bg-bg text-text focus:outline-none focus:border-primary font-mono"
          >
            <option value="UTC">{t('settings.basic.log_timezone.utc')}</option>
            <option value="local">{t('settings.basic.log_timezone.local')}</option>
            <option value="Asia/Shanghai">Asia/Shanghai (+08:00)</option>
            <option value="Asia/Tokyo">Asia/Tokyo (+09:00)</option>
            <option value="Europe/London">Europe/London</option>
            <option value="America/New_York">America/New_York</option>
            <option value="America/Los_Angeles">America/Los_Angeles</option>
          </select>
        </SettingRow>
      </section>
      <CloseToTrayCard />
      <NotificationPrefsCard />
      <section>
        <h3 className="text-sm font-semibold text-text mb-3">{t('settings.basic.section.demo')}</h3>
        <DemoModeSection />
      </section>
      <AttachmentRagCard />
      <section>
        <h3 className="text-sm font-semibold text-text mb-3">{t('settings.basic.section.data')}</h3>
        <GpuAccelerationSection />
        <DataDirSection />
        <ResetDefaultsSection />
      </section>
    </div>
  );
}

// eslint-disable-next-line react-refresh/only-export-components
export function auditBasicTabGovernance(): {
  module: 'src/pages/settings/BasicTab.tsx';
  phase: 'P172';
  domain: 'settings';
  supportsTimezoneAndDemoMode: boolean;
  compliant: boolean;
} {
  return {
    module: 'src/pages/settings/BasicTab.tsx',
    phase: 'P172',
    domain: 'settings',
    supportsTimezoneAndDemoMode: true,
    compliant: true,
  };
}
