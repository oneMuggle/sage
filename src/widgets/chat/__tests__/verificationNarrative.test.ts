/**
 * 负证据二态：验证叙事归一化的纯函数单测（2026-12-07）。
 *
 * 重点覆盖「缺 reason 的版本偏斜记录」——必须按后端 build_plan_verification
 * 的优先级（failed > not_checked > verdict）兜底，未检查 ≠ 失败。
 */
import { describe, expect, it } from 'vitest';

import {
  normalizeVerification,
  verificationReasonText,
  type NormalizedVerification,
} from '../verificationNarrative';

function makeNormalized(overrides: Partial<NormalizedVerification>): NormalizedVerification {
  return {
    status: 'PASS',
    reason: 'passed',
    failedCount: null,
    notCheckedCount: null,
    assertionCount: 0,
    evidence: [],
    ...overrides,
  };
}

describe('normalizeVerification — 缺 reason 的版本偏斜兜底', () => {
  it('failed_count > 0 时归一化为 assertions_failed', () => {
    const v = normalizeVerification({
      status: 'FAIL',
      verdict: 'fail',
      failed_count: 2,
      assertion_count: 5,
    });
    expect(v.reason).toBe('assertions_failed');
    expect(v.status).toBe('FAIL');
    expect(v.failedCount).toBe(2);
  });

  it('not_checked_count > 0 时归一化为 not_checked，而不是误报失败', () => {
    const v = normalizeVerification({
      status: 'PARTIAL',
      verdict: 'pass',
      not_checked_count: 2,
      assertion_count: 4,
    });
    expect(v.reason).toBe('not_checked');
    expect(v.status).toBe('PARTIAL');
    expect(v.notCheckedCount).toBe(2);
  });

  it('failed_count 与 not_checked_count 并存时失败优先', () => {
    const v = normalizeVerification({
      status: 'FAIL',
      verdict: 'fail',
      failed_count: 1,
      not_checked_count: 3,
    });
    expect(v.reason).toBe('assertions_failed');
  });

  it('新记录显式 reason 优先于计数兜底', () => {
    const v = normalizeVerification({
      status: 'PARTIAL',
      verdict: 'pass',
      reason: 'not_checked',
      failed_count: 0,
      not_checked_count: 1,
      assertion_count: 2,
    });
    expect(v.reason).toBe('not_checked');
  });

  it('旧记录（无计数无 reason）语义保持：fail + 断言 → FAIL', () => {
    const v = normalizeVerification({ status: 'PARTIAL', verdict: 'fail', assertion_count: 1 });
    expect(v.reason).toBe('assertions_failed');
    expect(v.status).toBe('FAIL');
  });
});

describe('verificationReasonText — not_checked 文案', () => {
  it('带未检查数时展示条数', () => {
    const text = verificationReasonText(
      makeNormalized({ status: 'PARTIAL', reason: 'not_checked', notCheckedCount: 2 }),
    );
    expect(text).toContain('2 项未检查');
    expect(text).not.toContain('未通过');
  });

  it('缺计数时用中性措辞', () => {
    const text = verificationReasonText(
      makeNormalized({ status: 'PARTIAL', reason: 'not_checked', notCheckedCount: null }),
    );
    expect(text).toContain('结论不完整');
    expect(text).not.toContain('未通过');
  });
});

describe('P1-6 确定性门禁原因', () => {
  it('tasks_failed → FAIL + 任务失败文案', () => {
    const v = normalizeVerification({
      status: 'FAIL',
      verdict: 'fail',
      reason: 'tasks_failed',
      failed_count: 2,
    });
    expect(v.status).toBe('FAIL');
    expect(v.reason).toBe('tasks_failed');
    expect(verificationReasonText(v)).toContain('2 个任务失败/取消');
  });

  it('no_deliverables → FAIL + 无产出文案', () => {
    const v = normalizeVerification({ status: 'FAIL', reason: 'no_deliverables' });
    expect(v.status).toBe('FAIL');
    expect(verificationReasonText(v)).toBe('任务无有效产出');
  });

  it('gate 标记透传', () => {
    const v = normalizeVerification({
      status: 'FAIL',
      reason: 'tasks_failed',
      gate: 'deterministic',
    });
    expect(v.gate).toBe('deterministic');
  });
});
