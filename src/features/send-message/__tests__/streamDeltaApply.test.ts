import { describe, expect, it } from 'vitest';

import {
  emptySessionSlots,
  type SessionStreamSlots,
  type StreamingState,
} from '../chatStreamStore';
import {
  applyStreamDeltaToSessions,
  hasStreamingMetaChange,
  type StreamDeltaPatch,
} from '../streamDeltaApply';

const SESS = 'sess-1';
const MSG = 'msg-1';

function sessionsWith(
  streaming: Partial<StreamingState> | null = {},
): Record<string, SessionStreamSlots> {
  const base = emptySessionSlots();
  const merged: StreamingState | null =
    streaming === null
      ? null
      : {
          messageId: MSG,
          content: '',
          reasoning: '',
          state: 'thinking',
          currentAgentId: null,
          iteration: 0,
          ...streaming,
        };
  return { [SESS]: { ...base, streaming: merged } };
}

function apply(
  sessions: Record<string, SessionStreamSlots>,
  patch: StreamDeltaPatch,
  messageId: string = MSG,
): Record<string, SessionStreamSlots> | null {
  return applyStreamDeltaToSessions(sessions, SESS, messageId, patch);
}

describe('applyStreamDeltaToSessions', () => {
  it('contentDelta 追加，reasoningDelta 追加', () => {
    const sessions = sessionsWith({ content: '你好', reasoning: '想' });
    const next = apply(sessions, { contentDelta: '，世界', reasoningDelta: '一想' });
    expect(next).not.toBeNull();
    const s = next![SESS].streaming!;
    expect(s.content).toBe('你好，世界');
    expect(s.reasoning).toBe('想一想');
  });

  it('replaceContent=true 时 contentDelta 作为全量替换（首 token 替换占位符）', () => {
    const sessions = sessionsWith({ content: '🤔 思考中…' });
    const next = apply(sessions, { contentDelta: '正文', replaceContent: true });
    expect(next![SESS].streaming!.content).toBe('正文');
  });

  it('contentFull / reasoningFull 整体替换（重接路径全量 acc）', () => {
    const sessions = sessionsWith({ content: 'abc', reasoning: 'xyz' });
    const next = apply(sessions, { contentFull: 'abcdef', reasoningFull: 'xyz12' });
    expect(next![SESS].streaming!.content).toBe('abcdef');
    expect(next![SESS].streaming!.reasoning).toBe('xyz12');
  });

  it('toolArgs 顺序折叠进 streamingToolDrafts', () => {
    const sessions = sessionsWith({});
    const next = apply(sessions, {
      toolArgs: [
        { iteration: 1, index: 0, id: 't1', name: 'search', arguments_delta: '{"q":' },
        { iteration: 1, index: 0, arguments_delta: '"x"}' },
      ],
    });
    const drafts = next![SESS].streamingToolDrafts;
    expect(drafts).toHaveLength(1);
    expect(drafts[0].name).toBe('search');
    expect(drafts[0].argsTail).toBe('{"q":"x"}');
    expect(drafts[0].argsLength).toBe(9);
  });

  it('state / currentAgentId / iteration 一并写入；同批一次产出', () => {
    const sessions = sessionsWith({});
    const next = apply(sessions, {
      contentDelta: 'hi',
      state: 'content_delta',
      currentAgentId: 'writer',
      iteration: 3,
    });
    const s = next![SESS].streaming!;
    expect(s.content).toBe('hi');
    expect(s.state).toBe('content_delta');
    expect(s.currentAgentId).toBe('writer');
    expect(s.iteration).toBe(3);
  });

  it('非 retry 状态到达时自动清除 retryInfo 并记 retryInfoClearedAt', () => {
    const sessions = sessionsWith({
      retryInfo: { attempt: 1, max_attempts: 3 } as StreamingState['retryInfo'],
    });
    const next = apply(sessions, { state: 'content_delta' });
    const s = next![SESS].streaming!;
    expect(s.retryInfo).toBeNull();
    expect(typeof s.retryInfoClearedAt).toBe('number');
  });

  it('state=retry 不清除 retryInfo', () => {
    const retryInfo = { attempt: 1, max_attempts: 3 } as StreamingState['retryInfo'];
    const sessions = sessionsWith({ state: 'retry', retryInfo });
    const next = apply(sessions, { state: 'retry' });
    expect(next).toBeNull(); // state 已等值且无内容变化 → no-op
  });

  it('messageId 不匹配 或 streaming 为空 → null（不触碰其它会话流）', () => {
    const sessions = sessionsWith({ content: 'keep' });
    expect(apply(sessions, { contentDelta: 'x' }, 'msg-OTHER')).toBeNull();
    expect(apply(sessionsWith(null), { contentDelta: 'x' })).toBeNull();
  });

  it('字段全等（无实际变化）返回 null，保持原引用', () => {
    const sessions = sessionsWith({ content: 'same', state: 'content_delta' });
    expect(apply(sessions, { contentFull: 'same', state: 'content_delta' })).toBeNull();
    expect(apply(sessions, { currentAgentId: null, iteration: 0 })).toBeNull();
  });
});

describe('hasStreamingMetaChange', () => {
  const base: StreamingState = {
    messageId: MSG,
    content: '',
    reasoning: '',
    state: 'thinking',
    currentAgentId: null,
    iteration: 0,
  };

  it('全部字段等值 → false（no-op）', () => {
    expect(hasStreamingMetaChange(base, { state: 'thinking', iteration: 0 })).toBe(false);
    expect(hasStreamingMetaChange(base, { currentAgentId: null })).toBe(false);
  });

  it('任一字段不同 → true', () => {
    expect(hasStreamingMetaChange(base, { state: 'acting' })).toBe(true);
    expect(hasStreamingMetaChange(base, { iteration: 1 })).toBe(true);
    expect(hasStreamingMetaChange(base, { currentAgentId: 'researcher' })).toBe(true);
  });

  it('存在 retryInfo 且 patch 带非 retry 状态 → true（需要自动清除）', () => {
    const withRetry: StreamingState = {
      ...base,
      state: 'retry',
      retryInfo: { attempt: 1, max_attempts: 3 } as StreamingState['retryInfo'],
    };
    expect(hasStreamingMetaChange(withRetry, { state: 'retry' })).toBe(false);
    expect(hasStreamingMetaChange(withRetry, { state: 'content_delta' })).toBe(true);
  });

  it('数组字段按引用比较（新数组即视为变化）', () => {
    const refs = [{ id: 'm1', memory_type: 'semantic', preview: 'p' }];
    const withRefs: StreamingState = { ...base, memory_refs: refs };
    expect(hasStreamingMetaChange(withRefs, { memory_refs: refs })).toBe(false);
    expect(hasStreamingMetaChange(withRefs, { memory_refs: [...refs] })).toBe(true);
  });
});
