/**
 * 「数据存储位置」设置（2026-12-22，M2 批次）：
 * 显示当前用户数据目录 / 配置目录（.sage），支持在应用内把数据复制迁移到
 * 新目录（ZCode 式：校验 → 复制 → 写指针 → 提示重启）。
 *
 * 指针写入（HKCU\Software\Sage\UserDataDir / 非 win32 appData 指针文件）
 * 在下次启动由 electron/bootstrapUserData.ts 生效——本页不改变当前会话。
 * web / 旧 preload 无 electronAPI.dataDir 时整段隐藏。
 */
import { useCallback, useEffect, useState } from 'react';

import type { DataDirState } from '../../../electron/dataDirIpc';
import { useI18n, type TranslationKey } from '../../shared/lib/i18n';

import { SettingRow } from './components';

type MigratePhase =
  | { phase: 'idle' }
  | { phase: 'picked'; targetDir: string }
  | { phase: 'migrating'; targetDir: string }
  | { phase: 'done'; targetDir: string; files: number }
  | { phase: 'error'; code: string; detail: string };

const ERROR_KEYS: Record<string, TranslationKey> = {
  'target-not-empty': 'settings.dataDir.error.target-not-empty',
  'env-override': 'settings.dataDir.error.env-override',
  'in-flight': 'settings.dataDir.error.in-flight',
  'same-as-current': 'settings.dataDir.error.same-as-current',
  'copy-failed': 'settings.dataDir.error.copy-failed',
  'not-packaged': 'settings.dataDir.error.not-packaged',
};

export function DataDirSection() {
  const { t } = useI18n();
  const bridge = typeof window !== 'undefined' ? window.electronAPI?.dataDir : undefined;
  const [state, setState] = useState<DataDirState | null>(null);
  const [migrate, setMigrate] = useState<MigratePhase>({ phase: 'idle' });
  const [restarting, setRestarting] = useState(false);

  const refresh = useCallback(async () => {
    if (!bridge) return;
    try {
      setState(await bridge.getState());
    } catch {
      // 主进程 IPC 不可用时保持 loading 态，不阻塞设置页其余部分
    }
  }, [bridge]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  if (!bridge) return null;

  const busy = migrate.phase === 'migrating';
  const blocked = !state || state.envOverride || !state.isPackaged;
  const btn =
    'px-3 py-1.5 text-xs border border-border rounded-radius-sm text-text hover:bg-bg-muted transition-colors disabled:opacity-50 disabled:cursor-not-allowed';

  const pickTarget = async (): Promise<void> => {
    const picked = await window.electronAPI?.selectDirectory?.({
      intent: 'create',
      defaultPath: state?.currentUserDataDir,
      title: t('settings.dataDir.pick_title'),
      buttonLabel: t('settings.dataDir.pick_button'),
    });
    if (picked) setMigrate({ phase: 'picked', targetDir: picked });
  };

  const runMigrate = async (targetDir: string): Promise<void> => {
    setMigrate({ phase: 'migrating', targetDir });
    try {
      const result = await bridge.migrate(targetDir);
      if (result.ok) {
        setMigrate({ phase: 'done', targetDir: result.targetDir, files: result.files });
        void refresh();
      } else {
        setMigrate({ phase: 'error', code: result.code, detail: result.error });
      }
    } catch (err) {
      setMigrate({
        phase: 'error',
        code: 'copy-failed',
        detail: err instanceof Error ? err.message : String(err),
      });
    }
  };

  const relaunch = async (): Promise<void> => {
    setRestarting(true);
    try {
      await bridge.relaunch();
    } catch {
      setRestarting(false);
    }
  };

  return (
    <div data-testid="data-dir-section">
      <SettingRow
        anchor="dataDir"
        label={t('settings.dataDir.title')}
        desc={t('settings.dataDir.desc')}
      >
        <div className="flex flex-col items-end gap-1.5">
          {state ? (
            <>
              <div
                className="text-xs text-text font-mono break-all text-right"
                data-testid="data-dir-current"
              >
                {`${t('settings.dataDir.current_label')}: ${state.currentUserDataDir}`}
              </div>
              <div
                className="text-xs text-muted font-mono break-all text-right"
                data-testid="data-dir-home"
              >
                {`${t('settings.dataDir.home_label')}: ${state.currentHomeDir}`}
              </div>
              <span
                className="text-ui-2xs px-1.5 py-0.5 rounded bg-bg-muted text-muted"
                data-testid="data-dir-badge"
              >
                {state.isCustom
                  ? t('settings.dataDir.badge_custom')
                  : t('settings.dataDir.badge_default')}
              </span>
            </>
          ) : (
            <div className="text-xs text-muted">{t('settings.dataDir.loading')}</div>
          )}
          <div className="flex items-center gap-2">
            {state?.isCustom && (
              <button
                type="button"
                className={btn}
                data-testid="data-dir-revert"
                disabled={busy || blocked}
                onClick={() => {
                  if (state.defaultUserDataDir) {
                    setMigrate({ phase: 'picked', targetDir: state.defaultUserDataDir });
                  }
                }}
              >
                {t('settings.dataDir.revert')}
              </button>
            )}
            <button
              type="button"
              className={btn}
              data-testid="data-dir-change"
              disabled={busy || blocked}
              onClick={() => {
                void pickTarget();
              }}
            >
              {t('settings.dataDir.change')}
            </button>
          </div>
        </div>
      </SettingRow>

      {state?.envOverride && (
        <div className="text-xs text-error mt-1" data-testid="data-dir-env-note">
          {t('settings.dataDir.env_override')}
        </div>
      )}
      {state && !state.isPackaged && !state.envOverride && (
        <div className="text-xs text-muted mt-1" data-testid="data-dir-devmode-note">
          {t('settings.dataDir.not_packaged')}
        </div>
      )}

      {migrate.phase === 'picked' && (
        <div className="mt-2 flex flex-wrap items-center gap-2" data-testid="data-dir-confirm">
          <span className="text-xs text-text font-mono break-all">
            {t('settings.dataDir.confirm').replace('{path}', migrate.targetDir)}
          </span>
          <button
            type="button"
            className={btn}
            data-testid="data-dir-confirm-button"
            onClick={() => {
              void runMigrate(migrate.targetDir);
            }}
          >
            {t('settings.dataDir.confirm_button')}
          </button>
          <button
            type="button"
            className={btn}
            data-testid="data-dir-cancel"
            onClick={() => setMigrate({ phase: 'idle' })}
          >
            {t('settings.dataDir.cancel')}
          </button>
        </div>
      )}

      {migrate.phase === 'migrating' && (
        <div className="mt-2 text-xs text-muted" data-testid="data-dir-migrating">
          {t('settings.dataDir.migrating')}
        </div>
      )}

      {migrate.phase === 'done' && (
        <div className="mt-2 flex flex-wrap items-center gap-2" data-testid="data-dir-done">
          <span className="text-xs text-success">{t('settings.dataDir.migrated')}</span>
          <button
            type="button"
            className={btn}
            data-testid="data-dir-restart"
            disabled={restarting}
            onClick={() => {
              void relaunch();
            }}
          >
            {restarting ? t('settings.dataDir.restarting') : t('settings.dataDir.restart_now')}
          </button>
          <span className="text-xs text-muted">{t('settings.dataDir.restart_hint')}</span>
        </div>
      )}

      {migrate.phase === 'error' && (
        <div className="mt-2 text-xs text-error" data-testid="data-dir-error">
          {t(ERROR_KEYS[migrate.code] ?? 'settings.dataDir.error.invalid-target')}
          {migrate.detail ? ` (${migrate.detail})` : ''}
        </div>
      )}
    </div>
  );
}
