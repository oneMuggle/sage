// electron/__tests__/rendererPerfTier.test.ts
import { describe, expect, it } from 'vitest';

import {
  buildRendererAdditionalArguments,
  DEMO_MODE_ARG,
  parseRendererPerfTier,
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

describe('parseRendererPerfTier', () => {
  it('含 --sage-perf-tier=software → software，其余 → hardware', () => {
    expect(parseRendererPerfTier([])).toBe('hardware');
    expect(parseRendererPerfTier(['electron', '--no-sandbox'])).toBe('hardware');
    expect(parseRendererPerfTier(['--sage-demo-mode=1'])).toBe('hardware');
    expect(parseRendererPerfTier([PERF_TIER_SOFTWARE_ARG])).toBe('software');
    expect(parseRendererPerfTier(['electron', DEMO_MODE_ARG, PERF_TIER_SOFTWARE_ARG])).toBe(
      'software',
    );
  });
});
