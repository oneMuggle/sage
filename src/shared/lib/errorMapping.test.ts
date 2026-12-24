import { describe, it, expect } from 'vitest';

import {
  AGENT_RUNTIME_MESSAGES,
  mapAgentErrorToText,
  mapLLMErrorToText,
  parseAgentErrorLimit,
  type LLMErrorResponse,
} from './errorMapping';

describe('mapAgentErrorToText', () => {
  it('maps max_iterations_exceeded to actionable Chinese text', () => {
    const text = mapAgentErrorToText('max_iterations_exceeded');

    expect(text).toBeTruthy();
    // 必须是中文（而非后端裸码），且指出可调整的去处
    expect(text).toMatch(/迭代/);
    expect(text).not.toMatch(/max_iterations_exceeded/);
  });

  it('maps the other agent runtime codes', () => {
    expect(mapAgentErrorToText('tool_budget_exceeded')).toBeTruthy();
    expect(mapAgentErrorToText('subagent_loop_failed')).toBeTruthy();
  });

  it('returns null for unknown codes so callers keep original behaviour', () => {
    expect(mapAgentErrorToText('some_future_code')).toBeNull();
    expect(mapAgentErrorToText('')).toBeNull();
  });

  it('does not treat inherited Object properties as known codes', () => {
    // 防御原型链：'constructor' / 'toString' 不是合法错误码
    expect(mapAgentErrorToText('constructor')).toBeNull();
    expect(mapAgentErrorToText('toString')).toBeNull();
  });

  it('every message in the table is non-empty Chinese text', () => {
    const entries = Object.entries(AGENT_RUNTIME_MESSAGES);
    expect(entries.length).toBeGreaterThan(0);
    for (const [code, msg] of entries) {
      expect(msg.length, code).toBeGreaterThan(0);
      expect(msg, code).toMatch(/[一-龥]/);
    }
  });
});

describe('parseAgentErrorLimit', () => {
  it('splits the wire format into code and limit', () => {
    const parsed = parseAgentErrorLimit('max_iterations_exceeded (limit=25)');

    expect(parsed).not.toBeNull();
    expect(parsed?.code).toBe('max_iterations_exceeded');
    expect(parsed?.value).toBe(25);
    expect(parsed?.text).toBe('25');
  });

  it('parses the tool budget ceiling', () => {
    const parsed = parseAgentErrorLimit('tool_budget_exceeded (limit=100)');

    expect(parsed?.code).toBe('tool_budget_exceeded');
    expect(parsed?.value).toBe(100);
  });

  it('keeps the decimal precision of money limits', () => {
    const parsed = parseAgentErrorLimit('spend_limit_exceeded (limit=50.00)');

    expect(parsed?.value).toBe(50);
    // 原始文本保留两位小数，渲染时不被截成 "50"
    expect(parsed?.text).toBe('50.00');
  });

  it('returns null for a bare code without limit decoration', () => {
    expect(parseAgentErrorLimit('max_iterations_exceeded')).toBeNull();
  });

  it('returns null for non-wire text', () => {
    expect(parseAgentErrorLimit('今日花费已达限额')).toBeNull();
    expect(parseAgentErrorLimit('some error (code=1)')).toBeNull();
  });

  it('returns null for empty input', () => {
    expect(parseAgentErrorLimit('')).toBeNull();
  });
});

describe('mapAgentErrorToText — limit rendering', () => {
  it('renders the iteration ceiling with its unit', () => {
    const text = mapAgentErrorToText('max_iterations_exceeded (limit=25)');

    expect(text).toContain('25');
    expect(text).toContain('次');
    expect(text).not.toContain('{limit}');
    expect(text).not.toContain('max_iterations_exceeded');
  });

  it('renders the tool budget ceiling', () => {
    const text = mapAgentErrorToText('tool_budget_exceeded (limit=100)');

    expect(text).toContain('100');
    expect(text).not.toContain('{limit}');
  });

  it('renders the subagent iteration ceiling', () => {
    const text = mapAgentErrorToText('subagent_exhausted_iterations (limit=6)');

    expect(text).toContain('6');
    expect(text).not.toContain('{limit}');
  });

  it('renders the llm_total_timeout ceiling in seconds', () => {
    const text = mapAgentErrorToText('llm_total_timeout (limit=1800)');

    expect(text).toContain('1800');
    expect(text).toContain('秒');
    expect(text).toContain('整轮任务总耗时');
    expect(text).toContain('与网络或端点连通性无关');
    expect(text).not.toContain('{limit}');
    expect(text).not.toContain('llm_total_timeout');
  });

  it('strips the placeholder for bare codes so it never leaks to users', () => {
    const text = mapAgentErrorToText('max_iterations_exceeded');

    expect(text).toBeTruthy();
    expect(text).not.toContain('{limit}');
  });

  it('does not treat inherited Object properties as known codes', () => {
    // 装饰后的畸形码同样必须返回 null，不能拿到 Object 构造函数
    expect(mapAgentErrorToText('constructor (limit=1)')).toBeNull();
    expect(mapAgentErrorToText('toString (limit=1)')).toBeNull();
  });

  it('returns null for an unknown decorated code', () => {
    expect(mapAgentErrorToText('some_future_code (limit=1)')).toBeNull();
  });
});

describe('parseAgentErrorLimit — agent/source fields (2026-10-29)', () => {
  it('parses the new comma-separated wire format', () => {
    const parsed = parseAgentErrorLimit(
      'max_iterations_exceeded (limit=10, agent=writer, source=profile)',
    );
    expect(parsed?.code).toBe('max_iterations_exceeded');
    expect(parsed?.value).toBe(10);
    expect(parsed?.agent).toBe('writer');
    expect(parsed?.source).toBe('profile');
  });

  it('remains compatible with the old format (no agent/source)', () => {
    const parsed = parseAgentErrorLimit('max_iterations_exceeded (limit=25)');
    expect(parsed?.code).toBe('max_iterations_exceeded');
    expect(parsed?.value).toBe(25);
    expect(parsed?.agent).toBeUndefined();
    expect(parsed?.source).toBeUndefined();
  });

  it('ignores unknown fields in the decoration (forward-compat)', () => {
    const parsed = parseAgentErrorLimit(
      'max_iterations_exceeded (limit=10, agent=coder, source=orch.global, extra=foo)',
    );
    expect(parsed?.agent).toBe('coder');
    expect(parsed?.source).toBe('orch.global');
  });

  it('keeps decimal precision when new fields present', () => {
    const parsed = parseAgentErrorLimit('spend_limit_exceeded (limit=50.00, agent=primary)');
    expect(parsed?.value).toBe(50);
    expect(parsed?.text).toBe('50.00');
    expect(parsed?.agent).toBe('primary');
  });
});

describe('mapAgentErrorToText — differentiated agent/source messaging', () => {
  it('names the agent and the profile source in the rendered message', () => {
    const text = mapAgentErrorToText(
      'max_iterations_exceeded (limit=10, agent=writer, source=profile)',
    );
    expect(text).toContain('「写作助手」');
    expect(text).toContain('Agent 默认配置');
    expect(text).toContain('Agent 编辑面板');
    expect(text).not.toContain('max_iterations_exceeded');
  });

  it('points to orchestration settings when source=orch.global', () => {
    const text = mapAgentErrorToText(
      'max_iterations_exceeded (limit=25, agent=researcher, source=orch.global)',
    );
    expect(text).toContain('「研究员」');
    expect(text).toContain('编排全局设置');
    expect(text).toContain('设置 → 编排');
  });

  it('falls back to generic subject when agent missing but source present', () => {
    const text = mapAgentErrorToText('max_iterations_exceeded (limit=25, source=default)');
    expect(text).toContain('本次任务');
    expect(text).toContain('25');
    expect(text).toContain('系统默认值');
  });

  it('falls back to generic subject+hint for bare codes', () => {
    const text = mapAgentErrorToText('max_iterations_exceeded');
    expect(text).toContain('本次任务');
    expect(text).not.toContain('{subject}');
    expect(text).not.toContain('{limit}');
    expect(text).not.toContain('{source}');
    expect(text).not.toContain('{hint}');
  });
});

describe('mapLLMErrorToText (regression — agent codes must not leak in)', () => {
  const err = (over: Partial<LLMErrorResponse> = {}): LLMErrorResponse => ({
    type: 'auth_failed',
    message: 'raw',
    status_code: null,
    retry_after: null,
    ...over,
  });

  it('keeps existing LLM transport mappings intact', () => {
    expect(mapLLMErrorToText(err({ type: 'auth_failed' }))).toMatch(/API Key/);
    // 2026-12-24: network_error / timeout 优先展示后端 detail；message 为空时回落静态文案
    expect(mapLLMErrorToText(err({ type: 'network_error', message: '' }))).toMatch(/网络/);
    expect(mapLLMErrorToText(err({ type: 'timeout', message: '' }))).toMatch(/超时/);
  });

  it('prefers backend detail message for network/timeout/server/parsing/unknown', () => {
    const networkDetail =
      'LLM 连接中断: peer closed connection (incomplete chunked read)（流式响应被对端提前关闭…）';
    expect(mapLLMErrorToText(err({ type: 'network_error', message: networkDetail }))).toBe(
      networkDetail,
    );
    const timeoutDetail =
      'LLM 代理超时：上游长时间未返回任何数据。可在「设置 → 基础 → LLM 代理超时」中调大超时时间';
    expect(mapLLMErrorToText(err({ type: 'timeout', message: timeoutDetail }))).toBe(timeoutDetail);
    expect(
      mapLLMErrorToText(err({ type: 'server_error', message: 'LLM 服务端错误 (HTTP 502)' })),
    ).toBe('LLM 服务端错误 (HTTP 502)');
    expect(
      mapLLMErrorToText(err({ type: 'parsing_error', message: 'LLM 响应格式异常: bad json' })),
    ).toBe('LLM 响应格式异常: bad json');
    const imageHint = '该模型可能不支持图片输入。请更换支持视觉的对话模型';
    expect(mapLLMErrorToText(err({ type: 'unknown', message: imageHint }))).toBe(imageHint);
  });

  it('trims detail and keeps static text for auth_failed / rate_limited', () => {
    expect(mapLLMErrorToText(err({ type: 'network_error', message: '  详情  ' }))).toBe('详情');
    expect(mapLLMErrorToText(err({ type: 'auth_failed', message: 'raw' }))).toMatch(/API Key/);
    expect(
      mapLLMErrorToText(err({ type: 'rate_limited', message: 'raw', retry_after: 30 })),
    ).toMatch(/30/);
  });

  it('still appends retry_after hint for rate_limited', () => {
    const text = mapLLMErrorToText(err({ type: 'rate_limited', retry_after: 30 }));
    expect(text).toMatch(/30/);
  });

  it('formats LLM error summary and JSON (Phase P118)', async () => {
    const { formatLLMErrorSummary, formatLLMErrorJson } = await import('./errorMapping');
    const sample = err({ type: 'rate_limited', status_code: 429, retry_after: 15 });
    expect(formatLLMErrorSummary(sample)).toContain('rate_limited · status=429 · retry=15');
    const parsed = JSON.parse(formatLLMErrorJson(sample));
    expect(parsed.type).toBe('rate_limited');
    expect(parsed.statusCode).toBe(429);
    expect(parsed.retryAfter).toBe(15);
  });
});
