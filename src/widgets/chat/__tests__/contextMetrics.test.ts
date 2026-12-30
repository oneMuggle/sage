import { describe, expect, it } from 'vitest';

import { CONTEXT_ERROR_RATIO, CONTEXT_WARN_RATIO, formatTokens } from '../contextMetrics';

describe('contextMetrics', () => {
  it('formatTokens: 999 → 原样, 1500 → 1.5k, 2_000_000 → 2.0M', () => {
    expect(formatTokens(999)).toBe('999');
    expect(formatTokens(1500)).toBe('1.5k');
    expect(formatTokens(2_000_000)).toBe('2.0M');
  });

  it('阈值常量单一来源（0.7 / 0.9）', () => {
    expect(CONTEXT_WARN_RATIO).toBe(0.7);
    expect(CONTEXT_ERROR_RATIO).toBe(0.9);
  });
});
