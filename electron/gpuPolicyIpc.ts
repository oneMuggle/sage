// electron/gpuPolicyIpc.ts
/**
 * GPU 策略设置 IPC（2026-12-23，§247）。
 *
 * 通道（直接 invoke，不属 sage:invoke → backend COMMAND_ROUTES）：
 *   gpu-policy:get-state           → GpuPolicyState
 *   gpu-policy:set-enabled(state)  → GpuPolicyState（enabled: true | false | null=平台默认）
 *   gpu-policy:relaunch            → { ok } — app.relaunch() + app.quit()
 *
 * 持久化文件 `<userData>/diagnostics/gpu-policy.json` 由 main 在下次启动最早期读取
 * （app ready 前才能决定 disableHardwareAcceleration）。本模块只做读写与状态投影，
 * 不改变当前会话。
 */
import type { IpcMain, IpcMainInvokeEvent } from 'electron';

import {
  DISABLE_GPU_ENV,
  ENABLE_GPU_ENV,
  isTruthyEnv,
  readGpuPolicy,
  resolveGpuDecision,
  writeGpuPolicy,
  type GpuDecision,
  type GpuPolicyFile,
  type GpuPolicySource,
} from './gpuPolicy';

export const GPU_POLICY_CHANNELS = [
  'gpu-policy:get-state',
  'gpu-policy:set-enabled',
  'gpu-policy:relaunch',
] as const;

export interface GpuPolicyState {
  /** 持久化偏好：true / false / null（= 平台默认）。 */
  persistedEnabled: boolean | null;
  /** 平台默认：非 legacy 平台 true（开启），legacy Windows false（保守软件路径）。 */
  platformDefault: boolean;
  legacyWindows: boolean;
  /** 环境变量覆盖：SAGE_DISABLE_GPU 优先于 SAGE_ENABLE_GPU。 */
  envOverride: 'enable' | 'disable' | null;
  /** 下次常规启动将生效的硬件加速决策（不含未来的 unclean 回落）。 */
  effectiveEnabled: boolean;
  /** 本次启动实际采用的硬件加速决策。 */
  bootHardwareAcceleration: boolean;
  bootSource: GpuPolicySource;
  /** 本次是否因上一次 unclean boot 自动回落。 */
  autoFallback: boolean;
  /** 持久化文件中的 reason（user setting / 自动回落 …）。 */
  reason: string;
  /** 下次生效结果与本次启动决策不一致 → 需要重启才生效。 */
  restartRequired: boolean;
}

export interface GpuPolicyIpcDeps {
  isTrustedRenderer: (sender: IpcMainInvokeEvent['sender']) => boolean;
  policyFile: string;
  legacyWindows: boolean;
  bootDecision: GpuDecision;
  env?: Record<string, string | undefined>;
  /** 本次启动是否处于安全模式 / compat 档位 L1+（预测下次启动同样走软件路径）。 */
  safeMode?: boolean;
  nowIso?: () => string;
  relaunch?: () => void;
}

type InvokeHandler = (event: IpcMainInvokeEvent, ...args: unknown[]) => unknown;
type GpuPolicyIpcMain = Pick<IpcMain, 'handle' | 'removeHandler'>;

function readEnvOverride(env: Record<string, string | undefined>): 'enable' | 'disable' | null {
  if (isTruthyEnv(env[DISABLE_GPU_ENV])) return 'disable';
  if (isTruthyEnv(env[ENABLE_GPU_ENV])) return 'enable';
  return null;
}

export function computeGpuPolicyState(deps: GpuPolicyIpcDeps): GpuPolicyState {
  const env = deps.env ?? process.env;
  const persisted = readGpuPolicy(deps.policyFile);
  const next = resolveGpuDecision({
    legacyWindows: deps.legacyWindows,
    env,
    persisted,
    previousRunUnclean: false,
    isPackaged: true,
    safeMode: deps.safeMode === true,
  });
  return {
    persistedEnabled: persisted.enabled,
    platformDefault: !deps.legacyWindows,
    legacyWindows: deps.legacyWindows,
    envOverride: readEnvOverride(env),
    effectiveEnabled: next.hardwareAcceleration,
    bootHardwareAcceleration: deps.bootDecision.hardwareAcceleration,
    bootSource: deps.bootDecision.source,
    autoFallback: deps.bootDecision.autoFailed,
    reason: persisted.reason,
    restartRequired: next.hardwareAcceleration !== deps.bootDecision.hardwareAcceleration,
  };
}

function handleSetEnabled(payload: unknown, deps: GpuPolicyIpcDeps): GpuPolicyState {
  const enabled =
    payload && typeof payload === 'object' && 'enabled' in payload
      ? (payload as { enabled?: unknown }).enabled
      : undefined;
  if (enabled !== null && typeof enabled !== 'boolean') {
    throw new Error('invalid gpu policy value');
  }
  const persisted = readGpuPolicy(deps.policyFile);
  const next: GpuPolicyFile = {
    ...persisted,
    schema: 1,
    enabled,
    reason: 'user setting',
    updatedAt: (deps.nowIso ?? (() => new Date().toISOString()))(),
  };
  writeGpuPolicy(deps.policyFile, next);
  return computeGpuPolicyState(deps);
}

export function registerGpuPolicyIpc(
  ipcMain: GpuPolicyIpcMain,
  deps: GpuPolicyIpcDeps,
): () => void {
  const requireTrusted = (event: IpcMainInvokeEvent): void => {
    if (!deps.isTrustedRenderer(event.sender)) throw new Error('未授权的窗口请求');
  };
  const register = (channel: string, handler: InvokeHandler): void => {
    ipcMain.handle(channel, handler);
  };

  register('gpu-policy:get-state', (event) => {
    requireTrusted(event);
    return computeGpuPolicyState(deps);
  });
  register('gpu-policy:set-enabled', (event, payload) => {
    requireTrusted(event);
    return handleSetEnabled(payload, deps);
  });
  register('gpu-policy:relaunch', (event) => {
    requireTrusted(event);
    if (!deps.relaunch) throw new Error('relaunch 未接线');
    deps.relaunch();
    return { ok: true };
  });

  return () => {
    for (const channel of GPU_POLICY_CHANNELS) ipcMain.removeHandler(channel);
  };
}
