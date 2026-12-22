// electron/dataDirIpc.ts
/**
 * In-app 「数据存储位置」 IPC — lets the Settings page view the current
 * userData/.sage locations and migrate them to a new directory (ZCode-style
 * copy-then-restart).
 *
 * Channels (direct invoke, like update:* / skills:*; not part of the
 * sage:invoke → backend COMMAND_ROUTES manifest):
 *   data-dir:get-state  → DataDirState
 *   data-dir:migrate    → { ok, ... } — validate → copy → write pointer
 *   data-dir:relaunch   → { ok } — app.relaunch() + app.quit()
 *
 * The actual redirect happens on the NEXT launch: bootstrapUserData re-reads
 * the pointer written here and calls app.setPath('userData', R) + SAGE_HOME.
 */
import type { IpcMain, IpcMainInvokeEvent } from 'electron';
import { homedir as osHomedir } from 'node:os';
import { join, resolve } from 'node:path';

import {
  getDefaultUserDataDir,
  resolveInstallDir,
  SAGE_HOME_ENV,
  validateCustomUserDataDir,
  writeUserDataDirPointer,
} from './bootstrapUserData';
import {
  migrateUserData,
  MigrationTargetNotEmptyError,
  type MigrationFs,
  type MigrationResult,
} from './userDataMigration';

export const DATA_DIR_CHANNELS = [
  'data-dir:get-state',
  'data-dir:migrate',
  'data-dir:relaunch',
] as const;

export interface DataDirState {
  isPackaged: boolean;
  currentUserDataDir: string;
  currentHomeDir: string;
  defaultUserDataDir: string | null;
  isCustom: boolean;
  /** SAGE_USER_DATA_DIR env override active — in-app migration is disabled. */
  envOverride: boolean;
}

export type DataDirMigrateResult =
  | {
      ok: true;
      targetDir: string;
      restartRequired: true;
      files: number;
      bytes: number;
      skippedSymlinks: number;
      copiedHome: boolean;
    }
  | { ok: false; error: string; code: string };

export interface DataDirAppLike {
  isPackaged: boolean;
  getPath(name: 'userData' | 'appData'): string;
  getAppPath?(): string;
}

export interface DataDirIpcDeps {
  isTrustedRenderer: (sender: IpcMainInvokeEvent['sender']) => boolean;
  getApp: () => DataDirAppLike;
  env?: NodeJS.ProcessEnv;
  platform?: NodeJS.Platform;
  homedir?: () => string;
  defaultUserDataDir?: () => string | null;
  migrate?: (opts: {
    currentUserDataDir: string;
    currentHomeDir: string;
    targetDir: string;
    fs?: MigrationFs;
  }) => Promise<MigrationResult>;
  writePointer?: (dir: string | null) => void;
  relaunch?: () => void;
  fs?: MigrationFs;
}

type InvokeHandler = (event: IpcMainInvokeEvent, ...args: unknown[]) => unknown;
type DataDirIpcMain = Pick<IpcMain, 'handle' | 'removeHandler'>;

let migrationInFlight = false;

function foldedPath(p: string, platform: NodeJS.Platform): string {
  const r = resolve(p);
  return platform === 'win32' ? r.toLowerCase() : r;
}

function computeState(deps: DataDirIpcDeps): DataDirState {
  const env = deps.env ?? process.env;
  const platform = deps.platform ?? process.platform;
  const app = deps.getApp();
  const currentUserDataDir = app.getPath('userData');
  const defaultUserDataDir = (deps.defaultUserDataDir ?? getDefaultUserDataDir)();
  const isCustom =
    Boolean(defaultUserDataDir) &&
    foldedPath(currentUserDataDir, platform) !== foldedPath(defaultUserDataDir as string, platform);
  const sageHome = (env[SAGE_HOME_ENV] ?? '').trim();
  const currentHomeDir = sageHome
    ? sageHome
    : isCustom
      ? join(currentUserDataDir, '.sage')
      : join((deps.homedir ?? osHomedir)(), '.sage');
  return {
    isPackaged: Boolean(app.isPackaged),
    currentUserDataDir,
    currentHomeDir,
    defaultUserDataDir,
    isCustom,
    envOverride: Boolean((env.SAGE_USER_DATA_DIR ?? '').trim()),
  };
}

function migrateError(code: string, error: string): DataDirMigrateResult {
  return { ok: false, code, error };
}

async function handleMigrate(
  payload: unknown,
  deps: DataDirIpcDeps,
): Promise<DataDirMigrateResult> {
  const env = deps.env ?? process.env;
  const platform = deps.platform ?? process.platform;
  if ((env.SAGE_USER_DATA_DIR ?? '').trim()) {
    return migrateError('env-override', 'SAGE_USER_DATA_DIR 环境变量已覆盖数据目录');
  }
  if (migrationInFlight) return migrateError('in-flight', '已有迁移正在进行');
  const app = deps.getApp();
  const state = computeState(deps);
  if (!state.isPackaged) return migrateError('not-packaged', '仅安装版支持应用内迁移');

  const targetRaw =
    payload &&
    typeof payload === 'object' &&
    typeof (payload as { targetDir?: unknown }).targetDir === 'string'
      ? (payload as { targetDir: string }).targetDir
      : '';
  if (!targetRaw.trim()) return migrateError('empty-target', '目标目录为空');

  const validation = validateCustomUserDataDir(targetRaw, {
    defaultUserDataDir: state.defaultUserDataDir ?? state.currentUserDataDir,
    userProfile: env.USERPROFILE ?? env.HOME ?? '',
    installDir: resolveInstallDir(app, platform),
    platform,
    env,
  });

  let targetDir: string;
  let revertToDefault = false;
  if (!validation.ok) {
    if (validation.reason === 'same-as-default' && state.defaultUserDataDir) {
      revertToDefault = true;
      targetDir = state.defaultUserDataDir;
    } else {
      return migrateError(validation.reason ?? 'invalid-target', '目标目录无效');
    }
  } else {
    targetDir = validation.dir as string;
  }
  if (foldedPath(targetDir, platform) === foldedPath(state.currentUserDataDir, platform)) {
    return migrateError('same-as-current', '目标目录与当前数据目录相同');
  }

  migrationInFlight = true;
  try {
    const result = await (deps.migrate ?? migrateUserData)({
      currentUserDataDir: state.currentUserDataDir,
      currentHomeDir: state.currentHomeDir,
      targetDir,
      fs: deps.fs,
    });
    const writer =
      deps.writePointer ??
      ((dir: string | null) =>
        writeUserDataDirPointer(dir, { platform, appDataDir: app.getPath('appData') }));
    writer(revertToDefault ? null : targetDir);
    return {
      ok: true,
      targetDir,
      restartRequired: true,
      files: result.files,
      bytes: result.bytes,
      skippedSymlinks: result.skippedSymlinks,
      copiedHome: result.copiedHome,
    };
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    const code = err instanceof MigrationTargetNotEmptyError ? 'target-not-empty' : 'copy-failed';
    return migrateError(code, message);
  } finally {
    migrationInFlight = false;
  }
}

export function registerDataDirIpc(ipcMain: DataDirIpcMain, deps: DataDirIpcDeps): () => void {
  const requireTrusted = (event: IpcMainInvokeEvent): void => {
    if (!deps.isTrustedRenderer(event.sender)) throw new Error('未授权的窗口请求');
  };
  const register = (channel: string, handler: InvokeHandler): void => {
    ipcMain.handle(channel, handler);
  };

  register('data-dir:get-state', (event) => {
    requireTrusted(event);
    return computeState(deps);
  });
  register('data-dir:migrate', async (event, payload) => {
    requireTrusted(event);
    return handleMigrate(payload, deps);
  });
  register('data-dir:relaunch', (event) => {
    requireTrusted(event);
    if (!deps.relaunch) throw new Error('relaunch 未接线');
    deps.relaunch();
    return { ok: true };
  });

  return () => {
    for (const channel of DATA_DIR_CHANNELS) ipcMain.removeHandler(channel);
  };
}
