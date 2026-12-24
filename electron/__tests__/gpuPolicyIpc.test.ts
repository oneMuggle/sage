// electron/__tests__/gpuPolicyIpc.test.ts
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  type GpuDecision,
  DISABLE_GPU_ENV,
  ENABLE_GPU_ENV,
  type GpuPolicyFile,
} from '../gpuPolicy';
import {
  computeGpuPolicyState,
  GPU_POLICY_CHANNELS,
  registerGpuPolicyIpc,
  type GpuPolicyIpcDeps,
} from '../gpuPolicyIpc';

type Handler = (evt: unknown, ...args: unknown[]) => unknown;

const trustedSender = { id: 'trusted' };
const untrustedSender = { id: 'evil' };

const tmpDirs: string[] = [];

afterEach(() => {
  for (const dir of tmpDirs.splice(0)) rmSync(dir, { recursive: true, force: true });
});

function bootDecision(over: Partial<GpuDecision> = {}): GpuDecision {
  return {
    hardwareAcceleration: true,
    source: 'default',
    platformDefault: true,
    autoFailed: false,
    reason: 'platform default: hardware acceleration',
    ...over,
  };
}

function setup(overrides: Partial<GpuPolicyIpcDeps> = {}) {
  const dir = mkdtempSync(join(tmpdir(), 'sage-gpu-ipc-'));
  tmpDirs.push(dir);
  const policyFile = join(dir, 'gpu-policy.json');
  const handlers = new Map<string, Handler>();
  const ipcMain = {
    handle: (ch: string, h: Handler) => handlers.set(ch, h),
    removeHandler: (ch: string) => handlers.delete(ch),
  };
  const deps: GpuPolicyIpcDeps = {
    isTrustedRenderer: (sender) => sender === (trustedSender as never),
    policyFile,
    legacyWindows: false,
    bootDecision: bootDecision(),
    env: {},
    nowIso: () => '2026-12-23T03:00:00Z',
    relaunch: vi.fn(),
    ...overrides,
  };
  const cleanup = registerGpuPolicyIpc(ipcMain as never, deps);
  const call = (channel: string, payload?: unknown, sender: unknown = trustedSender) => {
    const handler = handlers.get(channel);
    if (!handler) throw new Error(`no handler for ${channel}`);
    return handler({ sender }, ...(payload === undefined ? [] : [payload]));
  };
  return { dir, policyFile, handlers, deps, call, cleanup, ipcMain };
}

describe('registerGpuPolicyIpc', () => {
  it('注册三个通道并在 cleanup 时移除', () => {
    const { handlers, cleanup } = setup();
    expect([...handlers.keys()].sort()).toEqual([...GPU_POLICY_CHANNELS].sort());
    cleanup();
    expect(handlers.size).toBe(0);
  });

  it('未授权 sender 一律拒绝', () => {
    const { call } = setup();
    expect(() => call('gpu-policy:get-state', undefined, untrustedSender)).toThrow(
      '未授权的窗口请求',
    );
    expect(() => call('gpu-policy:set-enabled', { enabled: false }, untrustedSender)).toThrow(
      '未授权的窗口请求',
    );
    expect(() => call('gpu-policy:relaunch', undefined, untrustedSender)).toThrow(
      '未授权的窗口请求',
    );
  });

  it('get-state：无持久化文件时按平台默认投影（现代平台开启）', () => {
    const { call } = setup();
    const state = call('gpu-policy:get-state') as ReturnType<typeof computeGpuPolicyState>;
    expect(state.persistedEnabled).toBeNull();
    expect(state.platformDefault).toBe(true);
    expect(state.legacyWindows).toBe(false);
    expect(state.envOverride).toBeNull();
    expect(state.effectiveEnabled).toBe(true);
    expect(state.bootHardwareAcceleration).toBe(true);
    expect(state.bootSource).toBe('default');
    expect(state.autoFallback).toBe(false);
    expect(state.restartRequired).toBe(false);
  });

  it('legacy Windows：平台默认软件路径，可开启并提示重启', () => {
    const { call, policyFile } = setup({
      legacyWindows: true,
      bootDecision: bootDecision({
        hardwareAcceleration: false,
        source: 'default',
        platformDefault: false,
      }),
    });
    const before = call('gpu-policy:get-state') as ReturnType<typeof computeGpuPolicyState>;
    expect(before.platformDefault).toBe(false);
    expect(before.effectiveEnabled).toBe(false);
    expect(before.restartRequired).toBe(false);

    const after = call('gpu-policy:set-enabled', { enabled: true }) as ReturnType<
      typeof computeGpuPolicyState
    >;
    expect(after.persistedEnabled).toBe(true);
    expect(after.effectiveEnabled).toBe(true);
    expect(after.restartRequired).toBe(true);
    expect(after.reason).toBe('user setting');

    const raw = JSON.parse(readFileSync(policyFile, 'utf-8')) as GpuPolicyFile;
    expect(raw.schema).toBe(1);
    expect(raw.enabled).toBe(true);
    expect(raw.updatedAt).toBe('2026-12-23T03:00:00Z');
  });

  it('set-enabled(null) 恢复平台默认；非法值抛错且不落盘', () => {
    const { call, policyFile } = setup();
    call('gpu-policy:set-enabled', { enabled: false });
    const restored = call('gpu-policy:set-enabled', { enabled: null }) as ReturnType<
      typeof computeGpuPolicyState
    >;
    expect(restored.persistedEnabled).toBeNull();
    expect(restored.effectiveEnabled).toBe(true);

    expect(() => call('gpu-policy:set-enabled', { enabled: 'yes' })).toThrow(
      'invalid gpu policy value',
    );
    expect(() => call('gpu-policy:set-enabled', {})).toThrow('invalid gpu policy value');
    const raw = JSON.parse(readFileSync(policyFile, 'utf-8')) as GpuPolicyFile;
    expect(raw.enabled).toBeNull();
  });

  it('env 覆盖投影：disable 优先于 enable', () => {
    const legacyOff = bootDecision({
      hardwareAcceleration: false,
      platformDefault: false,
    });
    const { call } = setup({
      legacyWindows: true,
      bootDecision: legacyOff,
      env: { [ENABLE_GPU_ENV]: '1' },
    });
    const state = call('gpu-policy:get-state') as ReturnType<typeof computeGpuPolicyState>;
    expect(state.envOverride).toBe('enable');
    expect(state.effectiveEnabled).toBe(true);
    expect(state.restartRequired).toBe(true);

    const { call: call2 } = setup({
      env: { [ENABLE_GPU_ENV]: '1', [DISABLE_GPU_ENV]: '1' },
    });
    const state2 = call2('gpu-policy:get-state') as ReturnType<typeof computeGpuPolicyState>;
    expect(state2.envOverride).toBe('disable');
    expect(state2.effectiveEnabled).toBe(false);
  });

  it('autoFallback 来自本次 boot 决策', () => {
    const { call } = setup({
      bootDecision: bootDecision({
        hardwareAcceleration: false,
        autoFailed: true,
        reason: 'unclean boot while hardware acceleration was enabled',
      }),
    });
    const state = call('gpu-policy:get-state') as ReturnType<typeof computeGpuPolicyState>;
    expect(state.autoFallback).toBe(true);
    expect(state.bootHardwareAcceleration).toBe(false);
  });

  it('safeMode 投影：预测下次启动软件路径，bootSource=safe-mode', () => {
    const { call } = setup({
      safeMode: true,
      bootDecision: bootDecision({
        hardwareAcceleration: false,
        source: 'safe-mode',
        reason: 'safe mode / compat level >= 1: software rendering',
      }),
    });
    const state = call('gpu-policy:get-state') as ReturnType<typeof computeGpuPolicyState>;
    expect(state.effectiveEnabled).toBe(false);
    expect(state.bootHardwareAcceleration).toBe(false);
    expect(state.bootSource).toBe('safe-mode');
    expect(state.restartRequired).toBe(false);
  });

  it('relaunch 调用依赖；未接线时抛错', () => {
    const { call, deps } = setup();
    expect(call('gpu-policy:relaunch')).toEqual({ ok: true });
    expect(deps.relaunch).toHaveBeenCalledTimes(1);

    const { call: callNoRelaunch } = setup({ relaunch: undefined });
    expect(() => callNoRelaunch('gpu-policy:relaunch')).toThrow('relaunch 未接线');
  });

  it('set-enabled 无 payload 时抛错', () => {
    const { call } = setup();
    expect(() => call('gpu-policy:set-enabled')).toThrow('invalid gpu policy value');
  });

  it('临时目录可清理', () => {
    const { dir } = setup();
    expect(dir).toContain('sage-gpu-ipc-');
    rmSync(dir, { recursive: true, force: true });
  });
});
