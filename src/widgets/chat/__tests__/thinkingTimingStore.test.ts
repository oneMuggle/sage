import { beforeEach, describe, expect, it } from 'vitest';

import {
  clearThinkingDurations,
  formatThinkingDurationMs,
  getThinkingDuration,
  recordThinkingDuration,
} from '../thinkingTimingStore';

describe('thinkingTimingStore', () => {
  beforeEach(() => {
    clearThinkingDurations();
  });

  it('formats durations at second granularity, hiding sub-second noise', () => {
    expect(formatThinkingDurationMs(0)).toBe('');
    expect(formatThinkingDurationMs(999)).toBe('');
    expect(formatThinkingDurationMs(1000)).toBe('1s');
    expect(formatThinkingDurationMs(1499)).toBe('1s');
    expect(formatThinkingDurationMs(1500)).toBe('2s');
  });

  it('records and reads final durations by content key', () => {
    expect(getThinkingDuration('k1')).toBeNull();
    recordThinkingDuration('k1', 4200);
    expect(getThinkingDuration('k1')).toBe(4200);
    recordThinkingDuration('k1', 0); // 非法值不覆盖
    expect(getThinkingDuration('k1')).toBe(4200);
  });

  it('clearThinkingDurations resets the cache', () => {
    recordThinkingDuration('k1', 1000);
    clearThinkingDurations();
    expect(getThinkingDuration('k1')).toBeNull();
  });
});
