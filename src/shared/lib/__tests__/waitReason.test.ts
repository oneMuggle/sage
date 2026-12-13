/** 等待原因标签测试（P1-3，2026-12-10）。 */
import { describe, expect, it } from 'vitest';

import { normalizeWaitReason, waitReasonLabel } from '../waitReason';

describe('waitReasonLabel', () => {
  it('maps all known wait reasons to Chinese labels', () => {
    expect(waitReasonLabel('approval')).toBe('等待审批');
    expect(waitReasonLabel('questionnaire')).toBe('等待用户回答');
    expect(waitReasonLabel('plan_confirm')).toBe('等待计划确认');
    expect(waitReasonLabel('dependency')).toBe('等待依赖');
    expect(waitReasonLabel('verification')).toBe('等待验证');
    expect(waitReasonLabel('infra')).toBe('等待基础设施恢复');
    expect(waitReasonLabel('owner_stop')).toBe('已暂停（用户停止）');
  });

  it('falls back to generic label for unknown strings and null for missing input', () => {
    expect(waitReasonLabel('something_new')).toBe('等待中');
    expect(waitReasonLabel(undefined)).toBeNull();
    expect(waitReasonLabel(42)).toBeNull();
    expect(waitReasonLabel('')).toBeNull();
  });
});

describe('normalizeWaitReason', () => {
  it('normalizes known, unknown and invalid values', () => {
    expect(normalizeWaitReason('approval')).toBe('approval');
    expect(normalizeWaitReason('brand_new_reason')).toBe('unknown');
    expect(normalizeWaitReason(null)).toBeUndefined();
  });
});
