import { describe, expect, it } from 'vitest';

import type { ToolCall } from '../store';
import {
  DEFAULT_RETRYABLE_CODES,
  TOOL_ERROR_CODES,
  inferToolErrorCodeFromMessage,
  isRetryableToolError,
  normalizeToolCallEnvelope,
  parseStructuredToolResult,
  parseToolCallEnvelope,
  parseToolDisplay,
  parseToolError,
  toolErrorLabelKey,
  toolErrorSummary,
} from '../toolCallEnvelope';

function makeTc(overrides: Partial<ToolCall> = {}): ToolCall {
  return { name: 'bash', args: {}, ...overrides };
}

describe('parseStructuredToolResult', () => {
  it('parses JSON object strings and passes objects through', () => {
    expect(parseStructuredToolResult('{"a":1}')).toEqual({ a: 1 });
    expect(parseStructuredToolResult({ exit_code: 0 })).toEqual({ exit_code: 0 });
  });

  it('rejects arrays, primitives and invalid JSON', () => {
    expect(parseStructuredToolResult('[1,2]')).toBeNull();
    expect(parseStructuredToolResult(42)).toBeNull();
    expect(parseStructuredToolResult('plain text')).toBeNull();
    expect(parseStructuredToolResult('{broken')).toBeNull();
  });
});

describe('parseToolDisplay', () => {
  it('accepts the whitelisted kinds with optional summary/details', () => {
    expect(
      parseToolDisplay({
        kind: 'terminal',
        summary: ' exit 0 ',
        details: { exit_code: 0 },
      }),
    ).toEqual({ kind: 'terminal', summary: 'exit 0', details: { exit_code: 0 } });
    expect(parseToolDisplay({ kind: 'read' })).toEqual({ kind: 'read' });
  });

  it('rejects unknown kinds and malformed payloads', () => {
    expect(parseToolDisplay(null)).toBeNull();
    expect(parseToolDisplay(['terminal'])).toBeNull();
    expect(parseToolDisplay({ kind: 'bogus' })).toBeNull();
    expect(parseToolDisplay({ summary: 'x' })).toBeNull();
  });

  it('drops blank summaries', () => {
    const display = parseToolDisplay({ kind: 'text', summary: '   ' });
    expect(display).toEqual({ kind: 'text' });
  });
});

describe('parseToolError — typed errors take precedence', () => {
  it('reads backend error_info envelope', () => {
    const error = parseToolError(
      makeTc({
        result: JSON.stringify({
          success: false,
          error: '命令执行超时（1 秒），子进程组已被终止',
          error_info: { code: 'timeout', retryable: true },
        }),
      }),
    );
    expect(error).toEqual({
      code: 'timeout',
      message: '命令执行超时（1 秒），子进程组已被终止',
      retryable: true,
    });
  });

  it('works even without success=false marker', () => {
    const error = parseToolError(
      makeTc({
        result: JSON.stringify({ error_info: { code: 'not_found', retryable: false } }),
      }),
    );
    expect(error).toEqual({ code: 'not_found', message: 'not_found', retryable: false });
  });

  it('reads deepseek-style error object {code, reason}', () => {
    const error = parseToolError(
      makeTc({
        result: JSON.stringify({
          success: false,
          error: { code: 'rate_limited', reason: 'quota' },
        }),
      }),
    );
    expect(error).toEqual({ code: 'rate_limited', message: 'quota', retryable: false });
  });

  it('reads top-level error_code + retryable fields', () => {
    const error = parseToolError(
      makeTc({
        result: JSON.stringify({
          success: false,
          error_code: 'invalid_args',
          message: 'bad args',
          retryable: true,
        }),
      }),
    );
    expect(error).toEqual({ code: 'invalid_args', message: 'bad args', retryable: true });
  });

  it('applies retryable defaults by code when payload omits it', () => {
    expect(
      parseToolError(makeTc({ result: JSON.stringify({ error_info: { code: 'timeout' } }) }))
        ?.retryable,
    ).toBe(true);
    expect(
      parseToolError(
        makeTc({ result: JSON.stringify({ error_info: { code: 'permission_denied' } }) }),
      )?.retryable,
    ).toBe(false);
  });

  it('keeps unknown codes verbatim and falls back i18n label to tool_error', () => {
    const error = parseToolError(
      makeTc({ result: JSON.stringify({ error_info: { code: 'quota_exceeded' } }) }),
    );
    expect(error?.code).toBe('quota_exceeded');
    expect(toolErrorLabelKey('quota_exceeded')).toBe('toolError.code.tool_error');
  });

  it('maps blockReason metadata to blocked_content', () => {
    const error = parseToolError(makeTc({ result: 'ok', metadata: { blockReason: 'login_wall' } }));
    expect(error).toEqual({ code: 'blocked_content', message: 'ok', retryable: false });
  });
});

describe('parseToolError — legacy signals and message prefixes', () => {
  it('infers codes from loop-generated failure prefixes (is_error metadata)', () => {
    const err = (result: string): ToolCall => makeTc({ result, metadata: { isError: true } });
    expect(parseToolError(err('权限拒绝: 用户拒绝'))?.code).toBe('permission_denied');
    expect(parseToolError(err('[参数错误] ask: x'))?.code).toBe('invalid_args');
    expect(parseToolError(err('[拦截] 工具 x 重复调用'))?.code).toBe('blocked');
    expect(parseToolError(err('[中断] 工具执行被用户取消'))?.code).toBe('aborted');
    expect(parseToolError(err('tool_timeout: exceeded 30s'))?.code).toBe('timeout');
    expect(parseToolError(err('命令执行超时（1 秒）'))?.code).toBe('timeout');
    expect(parseToolError(err('文件不存在: /tmp/x'))?.code).toBe('not_found');
    expect(parseToolError(err('error: boom'))?.code).toBe('tool_error');
  });

  it('marks [参数错误]/timeout as retryable', () => {
    const err = (result: string): ToolCall => makeTc({ result, metadata: { isError: true } });
    expect(parseToolError(err('[参数错误] x'))?.retryable).toBe(true);
    expect(parseToolError(err('tool_timeout: exceeded 30s'))?.retryable).toBe(true);
    expect(parseToolError(err('权限拒绝: x'))?.retryable).toBe(false);
  });

  it('detects structured failures (exit code / success=false / error string)', () => {
    expect(
      parseToolError(
        makeTc({ result: JSON.stringify({ exit_code: 1, stderr: 'assertion failed' }) }),
      ),
    ).toEqual({ code: 'tool_error', message: 'assertion failed', retryable: false });
    expect(parseToolError(makeTc({ result: '{"success":false}' }))?.code).toBe('tool_error');
    expect(parseToolError(makeTc({ result: '{"is_error":true}' }))?.code).toBe('tool_error');
  });

  it('treats exit code 0 as success even when output mentions "failed"', () => {
    expect(
      parseToolError(makeTc({ result: '{"exit_code":0,"stdout":"0 failed, 42 passed"}' })),
    ).toBeNull();
  });

  it('returns null for successful and non-string results', () => {
    expect(parseToolError(makeTc({ result: 'all good' }))).toBeNull();
    expect(parseToolError(makeTc({ result: '{"success":true}' }))).toBeNull();
    expect(parseToolError(makeTc())).toBeNull();
  });

  it('honours metadata.isError', () => {
    expect(parseToolError(makeTc({ result: 'ok', metadata: { isError: true } }))?.code).toBe(
      'tool_error',
    );
  });
});

describe('parseToolCallEnvelope', () => {
  it('combines display and typed error from one result', () => {
    const envelope = parseToolCallEnvelope(
      makeTc({
        result: JSON.stringify({
          exit_code: 1,
          stdout: 'x',
          display: { kind: 'terminal', summary: 'exit 1' },
          error_info: { code: 'tool_error', retryable: false },
        }),
      }),
    );
    expect(envelope.display).toEqual({ kind: 'terminal', summary: 'exit 1' });
    expect(envelope.error?.code).toBe('tool_error');
    expect(envelope.structured?.exit_code).toBe(1);
  });

  it('returns null display/error for plain success output', () => {
    const envelope = parseToolCallEnvelope(makeTc({ result: 'ok' }));
    expect(envelope.display).toBeNull();
    expect(envelope.error).toBeNull();
  });
});

describe('helpers', () => {
  it('toolErrorSummary keeps the first line and caps at 160 chars', () => {
    expect(
      toolErrorSummary({ code: 'x', message: 'first line\nsecond line', retryable: false }),
    ).toBe('first line');
    const long = toolErrorSummary({
      code: 'x',
      message: 'y'.repeat(400),
      retryable: false,
    });
    expect(long).not.toBeNull();
    expect(long!.length).toBeLessThanOrEqual(160);
    expect(toolErrorSummary(null)).toBeNull();
  });

  it('isRetryableToolError reflects the retryable flag', () => {
    expect(isRetryableToolError({ code: 'timeout', message: 'm', retryable: true })).toBe(true);
    expect(isRetryableToolError({ code: 'x', message: 'm', retryable: false })).toBe(false);
    expect(isRetryableToolError(null)).toBe(false);
  });

  it('exposes the documented constants and label keys', () => {
    expect(TOOL_ERROR_CODES).toContain('timeout');
    expect(TOOL_ERROR_CODES).toContain('permission_denied');
    expect(DEFAULT_RETRYABLE_CODES.has('timeout')).toBe(true);
    expect(DEFAULT_RETRYABLE_CODES.has('invalid_args')).toBe(true);
    expect(DEFAULT_RETRYABLE_CODES.has('blocked')).toBe(false);
    expect(toolErrorLabelKey('timeout')).toBe('toolError.code.timeout');
    expect(toolErrorLabelKey('blocked_content')).toBe('toolError.code.blocked_content');
    expect(inferToolErrorCodeFromMessage('[拦截] x')).toBe('blocked');
  });
});

const envelope = (payload: Record<string, unknown>) => JSON.stringify(payload);

function tc(result?: string): ToolCall {
  return { name: 'web_fetch', args: { url: 'https://example.com/x' }, result };
}

describe('normalizeToolCallEnvelope（R19-W1 拦截信封归一化）', () => {
  it('提取信封 content 作为 result，并提升 metadata 到 ToolCall.metadata', () => {
    const raw = envelope({
      content: '该页面需要登录后访问',
      metadata: {
        blockReason: 'login_wall',
        blockedUrl: 'https://example.com/private',
        suggestedActions: [{ action: 'configure_credentials', label: '配置登录凭据' }],
      },
    });

    const out = normalizeToolCallEnvelope(tc(raw));

    expect(out.result).toBe('该页面需要登录后访问');
    expect(out.metadata?.blockReason).toBe('login_wall');
    expect(out.metadata?.blockedUrl).toBe('https://example.com/private');
    expect(out.metadata?.suggestedActions).toEqual([
      { action: 'configure_credentials', label: '配置登录凭据' },
    ]);
  });

  it('保留既有 metadata（如 mediaRefs），信封字段合并而非替换', () => {
    const out = normalizeToolCallEnvelope({
      ...tc(envelope({ content: 'x', metadata: { blockReason: 'timeout' } })),
      metadata: { mediaRefs: [{ id: 'm1', kind: 'image', mime_type: 'image/png' }] },
    });

    expect(out.metadata?.blockReason).toBe('timeout');
    expect(out.metadata?.mediaRefs).toEqual([{ id: 'm1', kind: 'image', mime_type: 'image/png' }]);
  });

  it('普通字符串结果原样返回（引用不变，不产生额外开销）', () => {
    const plain = tc('抓取成功：正文……');
    expect(normalizeToolCallEnvelope(plain)).toBe(plain);
  });

  it('JSON 对象但无 blockReason 时原样返回（如 media_ref 信封）', () => {
    const media = tc(envelope({ media_ref: { id: 'm1' }, api_url: '/api/v1/media/m1' }));
    expect(normalizeToolCallEnvelope(media)).toBe(media);
  });

  it('非法 JSON 不抛异常且原样返回', () => {
    const broken = tc('{not json');
    expect(normalizeToolCallEnvelope(broken)).toBe(broken);
  });

  it('result 缺失或非字符串时原样返回', () => {
    const empty = tc(undefined);
    expect(normalizeToolCallEnvelope(empty)).toBe(empty);
  });

  it('信封 content 为空串时回退为原始 result（不丢信息）', () => {
    const raw = envelope({ content: '', metadata: { blockReason: 'antibot_cf' } });
    const out = normalizeToolCallEnvelope(tc(raw));
    expect(out.result).toBe(raw);
    expect(out.metadata?.blockReason).toBe('antibot_cf');
  });

  it('信封 content 非字符串时回退为原始 result', () => {
    const raw = envelope({ content: 42, metadata: { blockReason: 'http_5xx' } });
    const out = normalizeToolCallEnvelope(tc(raw));
    expect(out.result).toBe(raw);
    expect(out.metadata?.blockReason).toBe('http_5xx');
  });
});

describe('normalizeToolCallEnvelope（P1 富媒体信封归一化）', () => {
  it('lifts rich media envelope on history reload', () => {
    const raw = JSON.stringify({
      text: '渲染完成',
      metadata: {
        mediaRefs: [
          { id: 'm1', kind: 'diagram', mime_type: 'image/svg+xml', api_url: '/api/v1/media/m1' },
        ],
        richMedia: [
          {
            id: 'm1',
            kind: 'diagram',
            mime_type: 'image/svg+xml',
            api_url: '/api/v1/media/m1',
            interactive: true,
          },
        ],
      },
    });
    const out = normalizeToolCallEnvelope({
      id: 't1',
      name: 'mcp__drawio__render_diagram',
      args: {},
      result: raw,
    });
    expect(out.result).toBe('渲染完成');
    expect(out.metadata?.richMedia?.[0].api_url).toBe('/api/v1/media/m1');
    expect(out.metadata?.mediaRefs?.[0].id).toBe('m1');
  });

  it('falls back to raw result when envelope text is missing', () => {
    const raw = envelope({
      metadata: {
        richMedia: [
          { id: 'm1', kind: 'image', mime_type: 'image/png', api_url: '/api/v1/media/m1' },
        ],
      },
    });
    const out = normalizeToolCallEnvelope(tc(raw));
    expect(out.result).toBe(raw);
    expect(out.metadata?.richMedia?.[0].id).toBe('m1');
  });
});

describe('parseToolError — explicit success suppresses typed detection (review fixes)', () => {
  it('treats success=true / exit_code=0 results as success even with diagnostic codes', () => {
    expect(
      parseToolError(
        makeTc({ result: JSON.stringify({ success: true, exit_code: 0, error_code: 'NONE' }) }),
      ),
    ).toBeNull();
    expect(
      parseToolError(
        makeTc({ result: JSON.stringify({ success: true, error_info: { code: 'timeout' } }) }),
      ),
    ).toBeNull();
    expect(
      parseToolError(
        makeTc({ result: JSON.stringify({ exit_code: 0, error_info: { code: 'timeout' } }) }),
      ),
    ).toBeNull();
  });

  it('still reports typed errors when success marker is absent or false', () => {
    expect(
      parseToolError(
        makeTc({ result: JSON.stringify({ success: false, error_info: { code: 'timeout' } }) }),
      )?.code,
    ).toBe('timeout');
    expect(
      parseToolError(makeTc({ result: JSON.stringify({ error_info: { code: 'not_found' } }) }))
        ?.code,
    ).toBe('not_found');
  });

  it('caps display summaries at 200 chars (defense in depth)', () => {
    const display = parseToolDisplay({ kind: 'read', summary: 'x'.repeat(500) });
    expect(display?.summary).toHaveLength(200);
  });

  it('documents empty-string error fallbacks', () => {
    expect(parseToolError(makeTc({ result: '', metadata: { isError: true } }))).toEqual({
      code: 'tool_error',
      message: '工具执行失败',
      retryable: false,
    });
    expect(parseToolError(makeTc({ result: '', metadata: { blockReason: 'login_wall' } }))).toEqual(
      { code: 'blocked_content', message: 'login_wall', retryable: false },
    );
  });
});
