// electron/__tests__/rendererPerfTier.test.ts
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

import {
  buildRendererAdditionalArguments,
  DEMO_MODE_ARG,
  PERF_TIER_SOFTWARE_ARG,
} from '../rendererPerfTier';

describe('buildRendererAdditionalArguments', () => {
  it('硬件加速 + 非 demo → 不设 additionalArguments', () => {
    expect(buildRendererAdditionalArguments(false, true)).toEqual({});
  });

  it('软件渲染 → 注入 --sage-perf-tier=software', () => {
    expect(buildRendererAdditionalArguments(false, false)).toEqual({
      additionalArguments: [PERF_TIER_SOFTWARE_ARG],
    });
  });

  it('demo + 软件渲染 → 两个标志同时注入', () => {
    expect(buildRendererAdditionalArguments(true, false)).toEqual({
      additionalArguments: [DEMO_MODE_ARG, PERF_TIER_SOFTWARE_ARG],
    });
  });

  it('demo + 硬件加速 → 仅 demo 标志', () => {
    expect(buildRendererAdditionalArguments(true, true)).toEqual({
      additionalArguments: [DEMO_MODE_ARG],
    });
  });
});

describe('preload 沙箱约束与字面量一致性', () => {
  // sandboxed preload 不支持相对 require：preload 必须内联 argv 字面量判断，
  // 且字面量要与 PERF_TIER_SOFTWARE_ARG 常量一致（防两处漂移）。
  const preloadSrc = readFileSync(join(process.cwd(), 'electron/preload.ts'), 'utf-8');

  it('preload 不运行时 import rendererPerfTier（sandboxed preload 无法相对 require）', () => {
    expect(preloadSrc).not.toMatch(/^import (?!type\b).*from '\.\/rendererPerfTier'/m);
  });

  it('preload 内联 perfTier argv 判断且字面量与常量一致', () => {
    expect(preloadSrc).toContain(`process.argv.includes('${PERF_TIER_SOFTWARE_ARG}')`);
    expect(preloadSrc).toMatch(
      /perfTier:\s*process\.argv\.includes\('--sage-perf-tier=software'\)/,
    );
    expect(preloadSrc).toMatch(/'software'\s*:\s*'hardware'/);
    // demoMode 仍走原字面量（不受影响）
    expect(preloadSrc).toContain(`process.argv.includes('${DEMO_MODE_ARG}')`);
  });
});
