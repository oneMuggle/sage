/**
 * jumpPlan 测试：向前跳转落点与强制阶段钳制（与后端 jump_to_stage 同规则）。
 */

import { describe, expect, it } from 'vitest';

import { computeJumpLanding } from '../jumpPlan';

describe('computeJumpLanding', () => {
  it('ideation → writing：跳过 literature/planning，不钳制', () => {
    const plan = computeJumpLanding('ideation', 'writing');
    expect(plan.landing).toBe('writing');
    expect(plan.skipped).toEqual(['literature', 'planning']);
    expect(plan.clamped).toBe(false);
    expect(plan.clampedBy).toBeNull();
  });

  it('ideation → revision：停在最早的强制阶段 pre_integrity', () => {
    const plan = computeJumpLanding('ideation', 'revision');
    expect(plan.landing).toBe('pre_integrity');
    expect(plan.skipped).toEqual(['literature', 'planning', 'writing']);
    expect(plan.clamped).toBe(true);
    expect(plan.clampedBy).toBe('pre_integrity');
  });

  it('review → finalize：停在 post_integrity（跳过 revision）', () => {
    const plan = computeJumpLanding('review', 'finalize');
    expect(plan.landing).toBe('post_integrity');
    expect(plan.skipped).toEqual(['revision']);
    expect(plan.clamped).toBe(true);
    expect(plan.clampedBy).toBe('post_integrity');
  });

  it('相邻前进：无跳过不钳制', () => {
    const plan = computeJumpLanding('writing', 'pre_integrity');
    expect(plan.landing).toBe('pre_integrity');
    expect(plan.skipped).toEqual([]);
    expect(plan.clamped).toBe(false);
  });
});
