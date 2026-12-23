import { beforeEach, describe, expect, it } from 'vitest';

import { selectSessionSlots, useChatStreamStore } from '../chatStreamStore';

const SESS = 'sess-1';
const MSG = 'msg-1';
const slots = () => selectSessionSlots(useChatStreamStore.getState(), SESS);

beforeEach(() => {
  useChatStreamStore.getState().resetAll();
});

describe('chatStreamStore.applyStreamDelta（2026-12-23 流式合批单次写入）', () => {
  it('一次 set 应用 content+reasoning+state+agentMeta+retry 清除，只通知一次订阅', () => {
    const store = useChatStreamStore;
    store.getState().startStream(SESS, MSG, { initialContent: '🤔 思考中…' });
    store.getState().setRetryInfo(SESS, MSG, { attempt: 1, max_attempts: 3 } as never);
    let calls = 0;
    const unsub = store.subscribe(() => {
      calls += 1;
    });
    store.getState().applyStreamDelta(SESS, MSG, {
      contentDelta: '正文',
      replaceContent: true,
      reasoningDelta: '想法',
      state: 'content_delta',
      currentAgentId: 'writer',
      iteration: 2,
    });
    unsub();
    expect(calls).toBe(1);
    const s = slots().streaming!;
    expect(s.content).toBe('正文');
    expect(s.reasoning).toBe('想法');
    expect(s.state).toBe('content_delta');
    expect(s.currentAgentId).toBe('writer');
    expect(s.iteration).toBe(2);
    expect(s.retryInfo).toBeNull();
    expect(typeof s.retryInfoClearedAt).toBe('number');
  });

  it('toolArgs 一次 set 折叠草稿；contentFull/reasoningFull 全量替换', () => {
    const store = useChatStreamStore;
    store.getState().startStream(SESS, MSG, { initialContent: '' });
    store.getState().applyStreamDelta(SESS, MSG, {
      contentFull: '全量正文',
      reasoningFull: '全量思考',
      toolArgs: [
        { iteration: 1, index: 0, id: 't1', name: 'search', arguments_delta: '{"q":' },
        { iteration: 1, index: 0, arguments_delta: '"x"}' },
      ],
    });
    const s = slots();
    expect(s.streaming!.content).toBe('全量正文');
    expect(s.streaming!.reasoning).toBe('全量思考');
    expect(s.streamingToolDrafts).toHaveLength(1);
    expect(s.streamingToolDrafts[0].argsLength).toBe(9);
  });

  it('messageId 不匹配 / 流不存在 → no-op，不通知订阅', () => {
    const store = useChatStreamStore;
    store.getState().startStream(SESS, MSG, { initialContent: 'X' });
    let calls = 0;
    const unsub = store.subscribe(() => {
      calls += 1;
    });
    store.getState().applyStreamDelta(SESS, 'msg-OTHER', { contentDelta: 'y' });
    store.getState().applyStreamDelta('sess-none', MSG, { contentDelta: 'y' });
    unsub();
    expect(calls).toBe(0);
    expect(slots().streaming!.content).toBe('X');
  });
});

describe('chatStreamStore.setStreamingMeta 相等守卫', () => {
  it('字段全等 → no-op，不产生新状态 / 不通知订阅', () => {
    const store = useChatStreamStore;
    store.getState().startStream(SESS, MSG, { initialContent: '' });
    const before = store.getState();
    let calls = 0;
    const unsub = store.subscribe(() => {
      calls += 1;
    });
    store.getState().setStreamingMeta(SESS, MSG, {
      state: 'thinking',
      currentAgentId: null,
      iteration: 0,
    });
    unsub();
    expect(calls).toBe(0);
    expect(store.getState()).toBe(before);
  });

  it('字段变化才写入', () => {
    const store = useChatStreamStore;
    store.getState().startStream(SESS, MSG, { initialContent: '' });
    store.getState().setStreamingMeta(SESS, MSG, { iteration: 4 });
    expect(slots().streaming!.iteration).toBe(4);
  });

  it('retryInfo 存在且收到非 retry 状态 → 即使 state 等值也写入并清 retryInfo', () => {
    const store = useChatStreamStore;
    store.getState().startStream(SESS, MSG, { initialContent: '' });
    store.getState().setRetryInfo(SESS, MSG, { attempt: 1, max_attempts: 3 } as never);
    store.getState().setStreamingMeta(SESS, MSG, { state: 'thinking' });
    const s = slots().streaming!;
    expect(s.retryInfo).toBeNull();
    expect(typeof s.retryInfoClearedAt).toBe('number');
  });
});
