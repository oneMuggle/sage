// electron/__tests__/gpuPolicy.test.ts
import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { describe, expect, it, vi } from 'vitest';

import {
  AUTO_FALLBACK_REASON,
  buildGpuFlagPlan,
  compatFlagsForGpu,
  defaultGpuPolicyFile,
  DISABLE_GPU_ENV,
  ENABLE_GPU_ENV,
  initGpuPolicyAtBoot,
  markGpuAutoFallback,
  readGpuPolicy,
  recordGpuBoot,
  resolveGpuDecision,
  SOFTWARE_DISABLE_FEATURES_BASE,
  writeGpuPolicy,
  type GpuPolicyFile,
} from '../gpuPolicy';

function policy(over: Partial<GpuPolicyFile> = {}): GpuPolicyFile {
  return { ...defaultGpuPolicyFile('2026-12-23T00:00:00Z'), ...over };
}

describe('resolveGpuDecision', () => {
  it('非 legacy 平台默认开启硬件加速', () => {
    const d = resolveGpuDecision({ legacyWindows: false });
    expect(d.hardwareAcceleration).toBe(true);
    expect(d.source).toBe('default');
    expect(d.platformDefault).toBe(true);
    expect(d.autoFailed).toBe(false);
  });

  it('legacy Windows 默认保持软件路径', () => {
    const d = resolveGpuDecision({ legacyWindows: true });
    expect(d.hardwareAcceleration).toBe(false);
    expect(d.source).toBe('default');
    expect(d.platformDefault).toBe(false);
  });

  it('持久化偏好可覆盖平台默认（win7 开启 / 现代平台关闭）', () => {
    const onLegacy = resolveGpuDecision({
      legacyWindows: true,
      persisted: policy({ enabled: true }),
    });
    expect(onLegacy.hardwareAcceleration).toBe(true);
    expect(onLegacy.source).toBe('persisted');

    const offModern = resolveGpuDecision({
      legacyWindows: false,
      persisted: policy({ enabled: false }),
    });
    expect(offModern.hardwareAcceleration).toBe(false);
    expect(offModern.source).toBe('persisted');
  });

  it('SAGE_ENABLE_GPU=1 在 legacy 上强制开启；SAGE_DISABLE_GPU=1 优先于一切', () => {
    expect(
      resolveGpuDecision({ legacyWindows: true, env: { [ENABLE_GPU_ENV]: '1' } })
        .hardwareAcceleration,
    ).toBe(true);
    expect(
      resolveGpuDecision({
        legacyWindows: false,
        env: { [ENABLE_GPU_ENV]: '1', [DISABLE_GPU_ENV]: 'true' },
      }).hardwareAcceleration,
    ).toBe(false);
    expect(
      resolveGpuDecision({
        legacyWindows: false,
        env: { [DISABLE_GPU_ENV]: '1' },
        persisted: policy({ enabled: true }),
      }).source,
    ).toBe('env-disable');
  });

  it('env-enable 为显式覆盖：unclean 不触发自动回落', () => {
    const d = resolveGpuDecision({
      legacyWindows: true,
      env: { [ENABLE_GPU_ENV]: '1' },
      previousRunUnclean: true,
      isPackaged: true,
      persisted: policy({ lastBoot: { hardwareAcceleration: true, at: '2026-12-23T00:00:00Z' } }),
    });
    expect(d.hardwareAcceleration).toBe(true);
    expect(d.autoFailed).toBe(false);
  });

  it('packaged + unclean + 上次启用了 GPU → 自动回落软件路径', () => {
    const d = resolveGpuDecision({
      legacyWindows: false,
      previousRunUnclean: true,
      isPackaged: true,
      persisted: policy({ lastBoot: { hardwareAcceleration: true, at: '2026-12-23T00:00:00Z' } }),
    });
    expect(d.hardwareAcceleration).toBe(false);
    expect(d.autoFailed).toBe(true);
    expect(d.source).toBe('default');
  });

  it('持久化 enabled=true 时 unclean 同样回落（source=persisted）', () => {
    const d = resolveGpuDecision({
      legacyWindows: true,
      previousRunUnclean: true,
      isPackaged: true,
      persisted: policy({
        enabled: true,
        lastBoot: { hardwareAcceleration: true, at: '2026-12-23T00:00:00Z' },
      }),
    });
    expect(d.hardwareAcceleration).toBe(false);
    expect(d.autoFailed).toBe(true);
    expect(d.source).toBe('persisted');
  });

  it('safemode：安全模式 / compat 档位 L1+ 强制软件，优先于 env-enable 与持久化偏好', () => {
    expect(resolveGpuDecision({ legacyWindows: false, safeMode: true })).toMatchObject({
      hardwareAcceleration: false,
      source: 'safe-mode',
      autoFailed: false,
    });
    expect(
      resolveGpuDecision({
        legacyWindows: false,
        safeMode: true,
        env: { [ENABLE_GPU_ENV]: '1' },
        persisted: policy({ enabled: true }),
      }).hardwareAcceleration,
    ).toBe(false);
    // SAGE_DISABLE_GPU 仍为最高优先
    expect(
      resolveGpuDecision({
        legacyWindows: false,
        safeMode: true,
        env: { [DISABLE_GPU_ENV]: '1' },
      }).source,
    ).toBe('env-disable');
  });

  it('以下情况不触发自动回落：未 packaged / 上次未启用 GPU / 上次正常退出', () => {
    const lastGpu = policy({
      lastBoot: { hardwareAcceleration: true, at: '2026-12-23T00:00:00Z' },
    });
    expect(
      resolveGpuDecision({
        legacyWindows: false,
        previousRunUnclean: true,
        isPackaged: false,
        persisted: lastGpu,
      }).hardwareAcceleration,
    ).toBe(true);
    expect(
      resolveGpuDecision({
        legacyWindows: false,
        previousRunUnclean: true,
        isPackaged: true,
        persisted: policy({
          lastBoot: { hardwareAcceleration: false, at: '2026-12-23T00:00:00Z' },
        }),
      }).hardwareAcceleration,
    ).toBe(true);
    expect(
      resolveGpuDecision({
        legacyWindows: false,
        previousRunUnclean: false,
        isPackaged: true,
        persisted: lastGpu,
      }).hardwareAcceleration,
    ).toBe(true);
  });
});

describe('buildGpuFlagPlan', () => {
  it('软件路径（非 legacy）：与历史实现一致的 flag 集', () => {
    const plan = buildGpuFlagPlan({
      hardwareAcceleration: false,
      legacyWindows: false,
      petTransparencyExperiment: false,
      needsNoSandbox: false,
    });
    expect(plan.disableHardwareAcceleration).toBe(true);
    expect(plan.switches).toEqual([
      { name: 'disable-gpu' },
      { name: 'disable-software-rasterizer' },
      { name: 'in-process-gpu' },
      { name: 'disable-features', value: `VizDisplayCompositor,${SOFTWARE_DISABLE_FEATURES_BASE}` },
    ]);
  });

  it('软件路径（legacy）：完整 flag 序列与旧实现一致；桌宠透明实验跳过 disable-gpu-compositing', () => {
    const legacy = buildGpuFlagPlan({
      hardwareAcceleration: false,
      legacyWindows: true,
      petTransparencyExperiment: false,
      needsNoSandbox: true,
    });
    expect(legacy.switches).toEqual([
      { name: 'no-sandbox' },
      { name: 'disable-gpu' },
      { name: 'disable-software-rasterizer' },
      { name: 'in-process-gpu' },
      { name: 'disable-features', value: `VizDisplayCompositor,${SOFTWARE_DISABLE_FEATURES_BASE}` },
      { name: 'disable-gpu-compositing' },
      { name: 'disable-gpu-sandbox' },
      { name: 'disable-dev-shm-usage' },
    ]);

    const pet = buildGpuFlagPlan({
      hardwareAcceleration: false,
      legacyWindows: true,
      petTransparencyExperiment: true,
      needsNoSandbox: true,
    });
    expect(pet.switches.map((s) => s.name)).not.toContain('disable-gpu-compositing');
    expect(pet.switches.find((s) => s.name === 'disable-features')?.value).toBe(
      SOFTWARE_DISABLE_FEATURES_BASE,
    );
  });

  it('GPU 路径：仅保留 CalculateNativeWinOcclusion，不带任何软件降级 flag', () => {
    const plan = buildGpuFlagPlan({
      hardwareAcceleration: true,
      legacyWindows: true,
      petTransparencyExperiment: false,
      needsNoSandbox: true,
    });
    expect(plan.disableHardwareAcceleration).toBe(false);
    expect(plan.switches).toEqual([
      { name: 'no-sandbox' },
      { name: 'disable-features', value: 'CalculateNativeWinOcclusion' },
    ]);
  });

  it('GPU 路径（现代平台）：无 no-sandbox', () => {
    const plan = buildGpuFlagPlan({
      hardwareAcceleration: true,
      legacyWindows: false,
      petTransparencyExperiment: false,
      needsNoSandbox: false,
    });
    expect(plan.switches).toEqual([
      { name: 'disable-features', value: 'CalculateNativeWinOcclusion' },
    ]);
  });
});

describe('compatFlagsForGpu', () => {
  it('GPU 开启时过滤软件路径降级 flag，保留其它 compat flag', () => {
    expect(
      compatFlagsForGpu(
        [
          'disable-gpu-compositing',
          'disable-accelerated-2d-canvas',
          'disable-site-isolation-trials',
        ],
        true,
      ),
    ).toEqual(['disable-site-isolation-trials']);
    expect(compatFlagsForGpu(['single-process'], true)).toEqual(['single-process']);
  });

  it('GPU 关闭时原样返回（拷贝）', () => {
    const flags = ['disable-gpu-compositing', 'disable-accelerated-2d-canvas'];
    const out = compatFlagsForGpu(flags, false);
    expect(out).toEqual(flags);
    expect(out).not.toBe(flags);
  });
});

describe('gpu-policy.json 持久化', () => {
  it('缺失/损坏/schema 不符 → 默认值', () => {
    const dir = mkdtempSync(join(tmpdir(), 'sage-gpu-'));
    try {
      expect(readGpuPolicy(join(dir, 'missing.json')).enabled).toBeNull();
      const bad = join(dir, 'bad.json');
      writeFileSync(bad, '{not-json', 'utf-8');
      expect(readGpuPolicy(bad).enabled).toBeNull();
      const wrongSchema = join(dir, 'schema.json');
      writeFileSync(wrongSchema, JSON.stringify({ schema: 2, enabled: true }), 'utf-8');
      expect(readGpuPolicy(wrongSchema).enabled).toBeNull();
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  it('write/read 往返保留 enabled / reason / lastBoot', () => {
    const dir = mkdtempSync(join(tmpdir(), 'sage-gpu-'));
    try {
      const file = join(dir, 'nested', 'gpu-policy.json');
      const p = recordGpuBoot(
        {
          ...defaultGpuPolicyFile('2026-12-23T00:00:00Z'),
          enabled: true,
          reason: 'user setting',
        },
        true,
        '2026-12-23T01:00:00Z',
      );
      writeGpuPolicy(file, p);
      const raw = JSON.parse(readFileSync(file, 'utf-8')) as GpuPolicyFile;
      expect(raw.enabled).toBe(true);
      expect(raw.lastBoot?.hardwareAcceleration).toBe(true);
      const back = readGpuPolicy(file);
      expect(back).toEqual(p);
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  it('markGpuAutoFallback 置 enabled=false 并保留 lastBoot', () => {
    const p = policy({
      enabled: true,
      lastBoot: { hardwareAcceleration: true, at: '2026-12-23T00:00:00Z' },
    });
    const next = markGpuAutoFallback(p, '2026-12-23T02:00:00Z');
    expect(next.enabled).toBe(false);
    expect(next.reason).toBe(AUTO_FALLBACK_REASON);
    expect(next.lastBoot?.hardwareAcceleration).toBe(true);
    expect(next.updatedAt).toBe('2026-12-23T02:00:00Z');
  });

  it('格式异常的 lastBoot 被规整为 null', () => {
    const dir = mkdtempSync(join(tmpdir(), 'sage-gpu-'));
    try {
      const file = join(dir, 'weird.json');
      writeFileSync(
        file,
        JSON.stringify({ schema: 1, enabled: null, reason: '', updatedAt: 'x', lastBoot: 'oops' }),
        'utf-8',
      );
      expect(readGpuPolicy(file).lastBoot).toBeNull();
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });
});

describe('initGpuPolicyAtBoot', () => {
  it('决策并记录 lastBoot；autoFallback 持久化 enabled:false', () => {
    const dir = mkdtempSync(join(tmpdir(), 'sage-gpu-boot-'));
    try {
      const file = join(dir, 'gpu-policy.json');
      writeGpuPolicy(file, recordGpuBoot(policy({ enabled: true }), true, '2026-12-23T00:00:00Z'));

      const decision = initGpuPolicyAtBoot({
        policyFile: file,
        legacyWindows: true,
        previousRunUnclean: true,
        isPackaged: true,
      });
      expect(decision.hardwareAcceleration).toBe(false);
      expect(decision.autoFailed).toBe(true);

      const after = readGpuPolicy(file);
      expect(after.enabled).toBe(false);
      expect(after.reason).toBe(AUTO_FALLBACK_REASON);
      expect(after.lastBoot?.hardwareAcceleration).toBe(false);

      // 下一次正常启动：持久化 enabled:false → 软件路径，不重复 autoFallback
      const next = initGpuPolicyAtBoot({
        policyFile: file,
        legacyWindows: true,
        previousRunUnclean: false,
        isPackaged: true,
      });
      expect(next.hardwareAcceleration).toBe(false);
      expect(next.autoFailed).toBe(false);
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  it('写盘失败 fail-open：回调 onWriteError 且仍返回决策', () => {
    const dir = mkdtempSync(join(tmpdir(), 'sage-gpu-boot-'));
    try {
      // policyFile 指向一个已存在目录 → writeGpuPolicy rename 失败
      const brokenPath = join(dir, 'as-dir');
      mkdirSync(brokenPath);
      const onWriteError = vi.fn();
      const decision = initGpuPolicyAtBoot({
        policyFile: brokenPath,
        legacyWindows: false,
        onWriteError,
      });
      expect(decision.hardwareAcceleration).toBe(true);
      expect(onWriteError).toHaveBeenCalledTimes(1);
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });
});
