// src/widgets/chat/toolRenderers/__tests__/toolStatus.test.ts
//
// 2026-12-06 工具卡展示重构 M2/M3：结构化失败判定 + 错误摘要 + 等待审批匹配。
import { describe, expect, it } from 'vitest';

import type { ToolCall } from '../../../../shared/lib/store';
import {
  errorSummary,
  inferToolStatus,
  isToolAwaitingApproval,
  parseStructuredResult,
} from '../toolStatus';

function makeTc(overrides: Partial<ToolCall> = {}): ToolCall {
  return { name: 'bash', args: {}, ...overrides };
}

describe('parseStructuredResult', () => {
  it('parses JSON object strings and passes objects through', () => {
    expect(parseStructuredResult('{"a":1}')).toEqual({ a: 1 });
    expect(parseStructuredResult({ exit_code: 0 })).toEqual({ exit_code: 0 });
  });

  it('rejects arrays, primitives and invalid JSON', () => {
    expect(parseStructuredResult('[1,2]')).toBeNull();
    expect(parseStructuredResult(42)).toBeNull();
    expect(parseStructuredResult('plain text')).toBeNull();
    expect(parseStructuredResult('{broken')).toBeNull();
  });
});

describe('inferToolStatus — structured signals', () => {
  it('marks non-zero exit code as error even without error text', () => {
    expect(inferToolStatus(makeTc({ result: '{"exit_code":1,"stdout":"boom"}' }))).toBe('error');
  });

  it('marks explicit is_error and success=false as error', () => {
    expect(inferToolStatus(makeTc({ result: '{"is_error":true}' }))).toBe('error');
    expect(inferToolStatus(makeTc({ result: '{"success":false}' }))).toBe('error');
  });

  it('treats exit code 0 as success even when output mentions "failed"', () => {
    expect(
      inferToolStatus(makeTc({ result: '{"exit_code":0,"stdout":"0 failed, 42 passed"}' })),
    ).toBe('success');
  });

  it('honours metadata.isError and blockReason', () => {
    expect(inferToolStatus(makeTc({ result: 'ok', metadata: { isError: true } }))).toBe('error');
    expect(inferToolStatus(makeTc({ result: 'ok', metadata: { blockReason: 'login_wall' } }))).toBe(
      'error',
    );
  });

  it('keeps the legacy string heuristics for plain results', () => {
    expect(inferToolStatus(makeTc({ result: 'error: boom' }))).toBe('error');
    expect(inferToolStatus(makeTc({ result: 'Traceback (most recent call last)' }))).toBe('error');
    expect(inferToolStatus(makeTc({ result: 'all good' }))).toBe('success');
  });

  it('returns running while no result has arrived', () => {
    expect(inferToolStatus(makeTc())).toBe('running');
  });

  it('marks metadata.aborted as aborted even without a result (2026-12-08)', () => {
    expect(inferToolStatus(makeTc({ metadata: { aborted: true } }))).toBe('aborted');
    // 有结果但被标记中止（防御）同样优先
    expect(inferToolStatus(makeTc({ result: 'ok', metadata: { aborted: true } }))).toBe('aborted');
  });
});

describe('errorSummary', () => {
  it('prefers structured error and truncates to one line', () => {
    const tc = makeTc({ result: '{"error":"permission denied\\nsecond line"}' });
    expect(errorSummary(tc)).toBe('permission denied');
  });

  it('falls back to the first line of a plain error result', () => {
    expect(errorSummary(makeTc({ result: 'error: nope\ndetails' }))).toBe('error: nope');
  });

  it('returns null for successful calls', () => {
    expect(errorSummary(makeTc({ result: 'ok' }))).toBeNull();
  });

  it('caps very long summaries', () => {
    const tc = makeTc({ result: `error: ${'x'.repeat(400)}` });
    const summary = errorSummary(tc);
    expect(summary).not.toBeNull();
    expect(summary!.length).toBeLessThanOrEqual(160);
  });
});

describe('isToolAwaitingApproval', () => {
  it('matches by tool_call_id across sessions', () => {
    const pending = {
      s1: { tool_call_id: 'call-1' },
      s2: undefined,
    };
    expect(isToolAwaitingApproval('call-1', pending)).toBe(true);
    expect(isToolAwaitingApproval('call-2', pending)).toBe(false);
  });

  it('never matches without a tool_call_id (old backend)', () => {
    expect(isToolAwaitingApproval(undefined, { s1: {} })).toBe(false);
    expect(isToolAwaitingApproval('call-1', { s1: {} })).toBe(false);
  });
});

describe('P1-1 typed error envelope integration', () => {
  it('keeps error status and uses the typed message for the summary', () => {
    const tc = makeTc({
      result: JSON.stringify({
        success: false,
        error: '命令执行超时（1 秒），子进程组已被终止',
        error_info: { code: 'timeout', retryable: true },
      }),
    });
    expect(inferToolStatus(tc)).toBe('error');
    expect(errorSummary(tc)).toBe('命令执行超时（1 秒），子进程组已被终止');
  });

  it('prefers error_info.message when present', () => {
    const tc = makeTc({
      result: JSON.stringify({
        success: false,
        error_info: { code: 'not_found', message: '文件不存在: /x' },
      }),
    });
    expect(inferToolStatus(tc)).toBe('error');
    expect(errorSummary(tc)).toBe('文件不存在: /x');
  });

  it('keeps explicit success even when diagnostic error_code is present', () => {
    const tc = makeTc({
      result: JSON.stringify({ success: true, exit_code: 0, error_code: 'NONE' }),
    });
    expect(inferToolStatus(tc)).toBe('success');
    expect(errorSummary(tc)).toBeNull();
  });

  it('summarises empty-string failures with documented fallbacks', () => {
    expect(errorSummary(makeTc({ result: '', metadata: { isError: true } }))).toBe('工具执行失败');
    expect(errorSummary(makeTc({ result: '', metadata: { blockReason: 'login_wall' } }))).toBe(
      'login_wall',
    );
  });
});
