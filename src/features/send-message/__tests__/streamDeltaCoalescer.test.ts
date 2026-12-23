import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { AgentEvent } from '../../../shared/api';
import {
  createStreamDeltaCoalescer,
  STREAM_DELTA_FLUSH_MS,
  STREAM_DELTA_MAX_CHARS,
  type StreamDeltaBatch,
} from '../streamDeltaCoalescer';

function ev(partial: Record<string, unknown>): AgentEvent {
  return { iteration: 1, ...partial } as unknown as AgentEvent;
}

describe('streamDeltaCoalescer', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('把窗口内多条 content_delta 合并为一次 flush', () => {
    const flushes: StreamDeltaBatch[] = [];
    const c = createStreamDeltaCoalescer({ onFlush: (b) => flushes.push(b) });

    expect(c.accept(ev({ state: 'content_delta', content: '你' }))).toBe(true);
    expect(c.accept(ev({ state: 'content_delta', content: '好' }))).toBe(true);
    expect(c.accept(ev({ state: 'content_delta', content: '！' }))).toBe(true);

    expect(flushes).toHaveLength(0);
    vi.advanceTimersByTime(STREAM_DELTA_FLUSH_MS);
    expect(flushes).toHaveLength(1);
    expect(flushes[0].content).toBe('你好！');
    expect(flushes[0].reasoning).toBe('');
    expect(flushes[0].state).toBe('content_delta');
  });

  it('reasoning_delta / reasoning 合并进 reasoning，content 与 reasoning 可同批', () => {
    const flushes: StreamDeltaBatch[] = [];
    const c = createStreamDeltaCoalescer({ onFlush: (b) => flushes.push(b) });

    c.accept(ev({ state: 'reasoning_delta', reasoning: '先想' }));
    c.accept(ev({ state: 'reasoning', reasoning: '一下' }));
    c.accept(ev({ state: 'content_delta', content: '答案' }));
    vi.advanceTimersByTime(STREAM_DELTA_FLUSH_MS);

    expect(flushes).toHaveLength(1);
    expect(flushes[0].reasoning).toBe('先想一下');
    expect(flushes[0].content).toBe('答案');
    expect(flushes[0].state).toBe('content_delta');
  });

  it('字符数达到上限立刻 flush（不等定时器）', () => {
    const flushes: StreamDeltaBatch[] = [];
    const c = createStreamDeltaCoalescer({ onFlush: (b) => flushes.push(b) });

    c.accept(ev({ state: 'content_delta', content: 'x'.repeat(STREAM_DELTA_MAX_CHARS) }));
    expect(flushes).toHaveLength(1);
    expect(flushes[0].content).toHaveLength(STREAM_DELTA_MAX_CHARS);
  });

  it('非增量事件作为 barrier：先 flush 再返回 false', () => {
    const order: string[] = [];
    const c = createStreamDeltaCoalescer({ onFlush: () => order.push('flush') });

    expect(c.accept(ev({ state: 'content_delta', content: 'a' }))).toBe(true);
    expect(c.accept(ev({ state: 'done', content: 'a' }))).toBe(false);
    expect(order).toEqual(['flush']);
    // 缓冲已清空，定时器不会再触发第二次 flush
    vi.advanceTimersByTime(STREAM_DELTA_FLUSH_MS * 2);
    expect(order).toEqual(['flush']);
  });

  it('缓冲为空时 barrier 不触发 onFlush', () => {
    const onFlush = vi.fn();
    const c = createStreamDeltaCoalescer({ onFlush });
    expect(c.accept(ev({ state: 'thinking' }))).toBe(false);
    expect(onFlush).not.toHaveBeenCalled();
  });

  it('dispose 丢弃缓冲并清定时器', () => {
    const onFlush = vi.fn();
    const c = createStreamDeltaCoalescer({ onFlush });
    c.accept(ev({ state: 'content_delta', content: 'a' }));
    expect(c.hasPending()).toBe(true);
    c.dispose();
    expect(c.hasPending()).toBe(false);
    vi.advanceTimersByTime(STREAM_DELTA_FLUSH_MS * 2);
    expect(onFlush).not.toHaveBeenCalled();
  });

  it('tool_call_delta 归一化并按序进入 toolArgs', () => {
    const flushes: StreamDeltaBatch[] = [];
    const c = createStreamDeltaCoalescer({ onFlush: (b) => flushes.push(b) });

    expect(
      c.accept(
        ev({
          state: 'tool_call_delta',
          iteration: 2,
          agent_id: 'researcher',
          tool_call_delta: { index: 0, id: 't1', name: 'search', arguments_delta: '{"q":' },
        }),
      ),
    ).toBe(true);
    expect(
      c.accept(
        ev({
          state: 'tool_call_delta',
          iteration: 2,
          tool_call_delta: { index: 0, arguments_delta: '"x"}' },
        }),
      ),
    ).toBe(true);
    vi.advanceTimersByTime(STREAM_DELTA_FLUSH_MS);

    expect(flushes).toHaveLength(1);
    expect(flushes[0].toolArgs).toEqual([
      {
        iteration: 2,
        index: 0,
        id: 't1',
        name: 'search',
        agentId: 'researcher',
        arguments_delta: '{"q":',
      },
      {
        iteration: 2,
        index: 0,
        id: '',
        name: '',
        agentId: undefined,
        arguments_delta: '"x"}',
      },
    ]);
    expect(flushes[0].state).toBe('tool_call_delta');
  });

  it('非法 tool_call_delta（index 缺失/非有限数）不消费，按 barrier 透传', () => {
    const onFlush = vi.fn();
    const c = createStreamDeltaCoalescer({ onFlush });
    expect(
      c.accept(ev({ state: 'tool_call_delta', tool_call_delta: { arguments_delta: 'x' } })),
    ).toBe(false);
    expect(
      c.accept(
        ev({
          state: 'tool_call_delta',
          tool_call_delta: { index: Number.NaN, arguments_delta: 'x' },
        }),
      ),
    ).toBe(false);
    expect(onFlush).not.toHaveBeenCalled();
  });

  it('agentMeta 捕获语义与主路径一致（agent_id || iteration 为真才捕获）', () => {
    const flushes: StreamDeltaBatch[] = [];
    const c = createStreamDeltaCoalescer({ onFlush: (b) => flushes.push(b) });

    // iteration=0 且无 agent_id → 不捕获
    c.accept(ev({ state: 'content_delta', iteration: 0, content: 'a' }));
    vi.advanceTimersByTime(STREAM_DELTA_FLUSH_MS);
    expect(flushes[0].agentMeta).toBeNull();

    // 有 agent_id → 捕获 currentAgentId + iteration
    c.accept(ev({ state: 'content_delta', iteration: 3, agent_id: 'writer', content: 'b' }));
    vi.advanceTimersByTime(STREAM_DELTA_FLUSH_MS);
    expect(flushes[1].agentMeta).toEqual({ currentAgentId: 'writer', iteration: 3 });

    // 后续无 agent_id 但有 iteration → currentAgentId 置 null（同 setStreamingMeta 原语义）
    c.accept(ev({ state: 'content_delta', iteration: 4, content: 'c' }));
    vi.advanceTimersByTime(STREAM_DELTA_FLUSH_MS);
    expect(flushes[2].agentMeta).toEqual({ currentAgentId: null, iteration: 4 });
  });

  it('空 content 的 content_delta 不算增量事件（交还调用方既有流程）', () => {
    const onFlush = vi.fn();
    const c = createStreamDeltaCoalescer({ onFlush });
    expect(c.accept(ev({ state: 'content_delta', content: '' }))).toBe(false);
    expect(onFlush).not.toHaveBeenCalled();
  });
});
