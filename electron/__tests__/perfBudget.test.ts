/**
 * §252: 预算化性能 e2e 预算评估单测（electron/perfBudget.ts）。
 */
import { describe, expect, it } from 'vitest';

import {
  CPU_THROTTLE_RATE,
  evaluateStreamingPerfBudget,
  LONG_TASK_TARGET_MS,
  PERF_STREAM_CHUNKS,
  STREAM_PERF_BUDGET,
  summarizeStreamingPerfSample,
  type StreamingPerfSample,
} from '../perfBudget';

function sample(overrides: Partial<StreamingPerfSample> = {}): StreamingPerfSample {
  return {
    chunks: PERF_STREAM_CHUNKS,
    durationMs: 3000,
    mutationBatches: 60,
    mutationRecords: 400,
    longTaskSupported: true,
    longTaskCount: 2,
    longestTaskMs: 120,
    idleLongTaskCount: 0,
    idleLongestTaskMs: 0,
    completedContent: true,
    ...overrides,
  };
}

describe('perfBudget 常量与预算', () => {
  it('常量与 openclaw 口径一致（4x 降速 → 理想长任务目标 200ms；预算按实测放宽）', () => {
    expect(CPU_THROTTLE_RATE).toBe(4);
    expect(LONG_TASK_TARGET_MS).toBe(50);
    expect(LONG_TASK_TARGET_MS * CPU_THROTTLE_RATE).toBe(200);
    expect(STREAM_PERF_BUDGET.maxLongestTaskMs).toBeGreaterThanOrEqual(200);
    expect(STREAM_PERF_BUDGET.cpuThrottleRate).toBe(4);
    // 合批阈值必须显著小于 chunk 数（逐 chunk 渲染必然超支）
    expect(STREAM_PERF_BUDGET.maxMutationBatches).toBeLessThan(PERF_STREAM_CHUNKS);
  });

  it('合样本通过评估', () => {
    const result = evaluateStreamingPerfBudget(sample());
    expect(result.violations).toEqual([]);
    expect(result.pass).toBe(true);
  });
});

describe('evaluateStreamingPerfBudget 逐维违规', () => {
  it('内容不完整判失败', () => {
    const result = evaluateStreamingPerfBudget(sample({ completedContent: false }));
    expect(result.pass).toBe(false);
    expect(result.violations[0]).toContain('content incomplete');
  });

  it('流式墙钟时长超预算判失败（流延迟/卡死回归）', () => {
    const result = evaluateStreamingPerfBudget(
      sample({ durationMs: STREAM_PERF_BUDGET.maxDurationMs + 1 }),
    );
    expect(result.pass).toBe(false);
    expect(result.violations.some((v) => v.includes('durationMs'))).toBe(true);
  });

  it('mutation 批次超预算判失败', () => {
    const result = evaluateStreamingPerfBudget(
      sample({ mutationBatches: STREAM_PERF_BUDGET.maxMutationBatches + 1 }),
    );
    expect(result.pass).toBe(false);
    expect(result.violations.some((v) => v.includes('mutationBatches'))).toBe(true);
  });

  it('mutation 批次 ≥ chunk 数（合批回归）即使未超固定预算也判失败', () => {
    const result = evaluateStreamingPerfBudget(sample({ chunks: 100, mutationBatches: 100 }), {
      ...STREAM_PERF_BUDGET,
      maxMutationBatches: 500,
    });
    expect(result.pass).toBe(false);
    expect(result.violations.some((v) => v.includes('batching regressed'))).toBe(true);
  });

  it('MutationRecord 总数超预算判失败', () => {
    const result = evaluateStreamingPerfBudget(
      sample({ mutationRecords: STREAM_PERF_BUDGET.maxMutationRecords + 1 }),
    );
    expect(result.pass).toBe(false);
    expect(result.violations.some((v) => v.includes('mutationRecords'))).toBe(true);
  });

  it('长任务时长 / 数量超预算判失败', () => {
    const over = evaluateStreamingPerfBudget(
      sample({ longestTaskMs: STREAM_PERF_BUDGET.maxLongestTaskMs + 1 }),
    );
    expect(over.pass).toBe(false);
    expect(over.violations.some((v) => v.includes('longestTaskMs'))).toBe(true);

    const many = evaluateStreamingPerfBudget(
      sample({ longTaskCount: STREAM_PERF_BUDGET.maxLongTaskCount + 1 }),
    );
    expect(many.pass).toBe(false);
    expect(many.violations.some((v) => v.includes('longTaskCount'))).toBe(true);
  });

  it('longtask 不支持时跳过流式与空闲长任务维度（不伪造 0 也不误报）', () => {
    const result = evaluateStreamingPerfBudget(
      sample({
        longTaskSupported: false,
        longTaskCount: 999,
        longestTaskMs: 999,
        idleLongTaskCount: 999,
        idleLongestTaskMs: 999,
      }),
    );
    expect(result.pass).toBe(true);
  });

  it('chunks=0 时不触发「合批回归」比较（无对流可比）', () => {
    const result = evaluateStreamingPerfBudget(sample({ chunks: 0, mutationBatches: 3 }), {
      ...STREAM_PERF_BUDGET,
      maxMutationBatches: 500,
    });
    expect(result.pass).toBe(true);
  });

  it('空闲窗口长任务超预算判失败', () => {
    const slowIdle = evaluateStreamingPerfBudget(
      sample({ idleLongestTaskMs: STREAM_PERF_BUDGET.maxIdleLongestTaskMs + 1 }),
    );
    expect(slowIdle.pass).toBe(false);
    expect(slowIdle.violations.some((v) => v.includes('idleLongestTaskMs'))).toBe(true);

    const manyIdle = evaluateStreamingPerfBudget(
      sample({ idleLongTaskCount: STREAM_PERF_BUDGET.maxIdleLongTaskCount + 1 }),
    );
    expect(manyIdle.pass).toBe(false);
    expect(manyIdle.violations.some((v) => v.includes('idleLongTaskCount'))).toBe(true);
  });
});

describe('summarizeStreamingPerfSample', () => {
  it('输出单行 PERF_BUDGET 报告（含预算与实测）', () => {
    const line = summarizeStreamingPerfSample(sample());
    expect(line).toContain('PERF_BUDGET');
    expect(line).toContain('chunks=240');
    expect(line).toContain('durationMs=3000/10000');
    expect(line).toContain('mutationBatches=60/140');
    expect(line).toContain('longestTaskMs=120/800');
    expect(line).toContain('completed=1');
    expect(line).toContain('cpuThrottle=4x');
  });

  it('longtask 不支持时显示 n/a 而不是 0（流式与空闲维度）', () => {
    const line = summarizeStreamingPerfSample(
      sample({ longTaskSupported: false, longTaskCount: 0, longestTaskMs: 0 }),
    );
    expect(line).toContain('longTasks=n/a/25');
    expect(line).toContain('longestTaskMs=n/a/800');
    expect(line).toContain('idleLongTasks=n/a/2');
    expect(line).toContain('idleLongestTaskMs=n/a/150');
  });
});
