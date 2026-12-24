/**
 * 「硬件加速（GPU 策略）」设置（2026-12-23，§247）：
 * 读写持久化偏好（下次启动生效）。默认：非 Win7 平台开启硬件加速、Win7 保持
 * 保守软件路径；SAGE_ENABLE_GPU / SAGE_DISABLE_GPU 环境变量优先；上次启用
 * GPU 且异常退出会自动回落到软件渲染（reason 由 main 写入）。
 *
 * web / 旧 preload 无 window.electronAPI.gpuPolicy 时整段隐藏。
 */
import { useCallback, useEffect, useState } from 'react';

import type { GpuPolicyState } from '../../../electron/gpuPolicyIpc';
import { useI18n } from '../../shared/lib/i18n';

import { SettingRow } from './components';

const BTN_CLASS =
  'px-3 py-1.5 text-xs border border-border rounded-radius-sm text-text hover:bg-bg-muted transition-colors disabled:opacity-50 disabled:cursor-not-allowed';

export function GpuAccelerationSection() {
  const { t } = useI18n();
  const bridge = typeof window !== 'undefined' ? window.electronAPI?.gpuPolicy : undefined;
  const [state, setState] = useState<GpuPolicyState | null>(null);
  const [loadError, setLoadError] = useState(false);
  const [saveError, setSaveError] = useState(false);
  const [busy, setBusy] = useState(false);
  const [restarting, setRestarting] = useState(false);

  // 读取状态（首次挂载 + 加载失败后的重试）
  const refresh = useCallback(async (): Promise<void> => {
    if (!bridge) return;
    setLoadError(false);
    try {
      setState(await bridge.getState());
    } catch {
      setLoadError(true);
    }
  }, [bridge]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  if (!bridge) return null;

  const envLocked = state?.envOverride != null;
  // env 覆盖时显示实际生效值；否则显示持久化偏好（null → 平台默认）。
  const checked = state
    ? state.envOverride
      ? state.effectiveEnabled
      : (state.persistedEnabled ?? state.platformDefault)
    : false;

  const apply = async (next: boolean | null): Promise<void> => {
    if (busy) return;
    setBusy(true);
    setSaveError(false);
    try {
      setState(await bridge.setEnabled(next));
    } catch {
      setSaveError(true);
    } finally {
      setBusy(false);
    }
  };

  const restart = async (): Promise<void> => {
    if (restarting) return;
    setRestarting(true);
    try {
      await bridge.relaunch();
    } catch {
      setRestarting(false);
    }
  };

  return (
    <div data-testid="gpu-accel-section">
      <SettingRow
        anchor="gpuAcceleration"
        label={t('settings.gpu.title')}
        desc={t('settings.gpu.desc')}
      >
        <div className="flex flex-col items-end gap-1.5 text-xs">
          {state ? (
            <>
              <label className="inline-flex items-center gap-2 text-text cursor-pointer">
                <input
                  type="checkbox"
                  data-testid="gpu-accel-toggle"
                  checked={checked}
                  disabled={busy || envLocked}
                  onChange={(e) => {
                    void apply(e.target.checked);
                  }}
                />
                <span>{t('settings.gpu.toggle')}</span>
              </label>
              <span className="text-muted" data-testid="gpu-accel-effective">
                {t(
                  state.bootHardwareAcceleration
                    ? 'settings.gpu.boot_status_enabled'
                    : 'settings.gpu.boot_status_disabled',
                )}
              </span>
              {state.restartRequired && !envLocked && (
                <span className="inline-flex items-center gap-2">
                  <span className="text-muted" data-testid="gpu-accel-restart-hint">
                    {t('settings.gpu.restart_required')}
                  </span>
                  <button
                    type="button"
                    className={BTN_CLASS}
                    data-testid="gpu-accel-restart"
                    disabled={restarting}
                    onClick={() => {
                      void restart();
                    }}
                  >
                    {restarting ? t('settings.gpu.restarting') : t('settings.gpu.restart_now')}
                  </button>
                </span>
              )}
              {state.persistedEnabled !== null && !envLocked && (
                <button
                  type="button"
                  className="underline text-muted hover:text-text disabled:opacity-50"
                  data-testid="gpu-accel-reset"
                  disabled={busy}
                  onClick={() => {
                    void apply(null);
                  }}
                >
                  {t('settings.gpu.reset_default')}
                </button>
              )}
            </>
          ) : loadError ? (
            <span className="inline-flex items-center gap-2">
              <span className="text-error" data-testid="gpu-accel-load-error">
                {t('settings.gpu.load_failed')}
              </span>
              <button
                type="button"
                className={BTN_CLASS}
                data-testid="gpu-accel-retry"
                onClick={() => {
                  void refresh();
                }}
              >
                {t('settings.gpu.retry')}
              </button>
            </span>
          ) : (
            <span className="text-muted" data-testid="gpu-accel-loading">
              {t('settings.gpu.loading')}
            </span>
          )}
        </div>
      </SettingRow>

      {saveError && (
        <div className="text-xs text-error mt-1" data-testid="gpu-accel-save-error">
          {t('settings.gpu.save_failed')}
        </div>
      )}
      {state?.envOverride && (
        <div className="text-xs text-error mt-1" data-testid="gpu-accel-env-note">
          {t(
            state.envOverride === 'disable'
              ? 'settings.gpu.env_override_disable'
              : 'settings.gpu.env_override_enable',
          )}
        </div>
      )}
      {state?.autoFallback && (
        <div className="text-xs text-warning mt-1" data-testid="gpu-accel-autofallback-note">
          {t('settings.gpu.auto_fallback')}
        </div>
      )}
    </div>
  );
}
