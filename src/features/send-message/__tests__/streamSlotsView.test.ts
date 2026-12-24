/**
 * 2026-12-24 (§249): Chat 页订阅拆分 —— 结构性切片 / 流式 overlay 切片 / overlay 构造。
 *
 * 关键契约：
 * - content/reasoning/drafts 热字段 flush 不改变结构性切片（shallow 相等 →
 *   useChat 零重渲染）；
 * - 不匹配的会话/消息返回共享 EMPTY_OVERLAY_SLICE（引用稳定 → 其它气泡不重渲染）；
 * - buildStreamingOverlayMessage 与拆分前 deriveStreamMessages 的覆盖同语义
 *   （content 恒覆盖、草稿拼在正式工具调用之后）。
 */
import { describe, expect, it } from 'vitest';
import { shallow } from 'zustand/shallow';

import { useChatStreamStore } from '../chatStreamStore';
import {
  buildStreamingOverlayMessage,
  EMPTY_OVERLAY_SLICE,
  selectStreamingOverlaySlice,
  selectStructuralSlots,
} from '../streamSlotsView';

const SESS = 'sess-1';
const MSG = 'msg-1';

describe('selectStructuralSlots（§249 订阅拆分）', () => {
  it('内容/推理/草稿热字段 flush 不改变结构性切片（shallow 相等）', () => {
    const store = useChatStreamStore;
    store.getState().resetAll();
    store.getState().startStream(SESS, MSG, { initialContent: '' });
    const before = selectStructuralSlots(store.getState(), SESS);

    store.getState().applyStreamDelta(SESS, MSG, { contentDelta: '正文', reasoningDelta: '思考' });
    store.getState().appendToolCallArgsDelta(SESS, {
      iteration: 1,
      index: 0,
      id: 't-draft',
      name: 'search',
      arguments_delta: '{"q":',
    });
    const after = selectStructuralSlots(store.getState(), SESS);

    expect(after.streamingMessageId).toBe(MSG);
    expect(shallow(before, after)).toBe(true);
  });

  it('结构性字段变化（state / iteration / toolCalls / messageId）会反映在切片上', () => {
    const store = useChatStreamStore;
    store.getState().resetAll();
    store.getState().startStream(SESS, MSG, { initialContent: '' });
    const before = selectStructuralSlots(store.getState(), SESS);

    store.getState().setStreamingMeta(SESS, MSG, {
      state: 'acting',
      iteration: 2,
      currentAgentId: 'writer',
    });
    store.getState().appendOrUpdateToolCall(SESS, { id: 't1', name: 'read_file', args: {} });
    const after = selectStructuralSlots(store.getState(), SESS);

    expect(shallow(before, after)).toBe(false);
    expect(after.streamingState).toBe('acting');
    expect(after.iteration).toBe(2);
    expect(after.currentAgentId).toBe('writer');
    expect(after.streamingToolCalls).toHaveLength(1);

    store.getState().finalizeStep(SESS, MSG, 'msg-2');
    const next = selectStructuralSlots(store.getState(), SESS);
    expect(next.streamingMessageId).toBe('msg-2');
  });

  it('无会话 / null sessionId 返回共享空槽位的结构性字段', () => {
    const store = useChatStreamStore;
    store.getState().resetAll();
    const empty = selectStructuralSlots(store.getState(), SESS);
    expect(empty.streamingMessageId).toBeNull();
    expect(empty.streamingState).toBeNull();
    expect(empty.iteration).toBe(0);
    expect(empty.streamingToolCalls).toEqual([]);
    expect(shallow(empty, selectStructuralSlots(store.getState(), null))).toBe(true);
  });
});

describe('selectStreamingOverlaySlice + buildStreamingOverlayMessage', () => {
  it('不匹配（无流 / 不同 messageId / 错会话）返回共享 EMPTY_OVERLAY_SLICE；缺 session_id 按 messageId 兜底', () => {
    const store = useChatStreamStore;
    store.getState().resetAll();
    expect(selectStreamingOverlaySlice(store.getState(), SESS, MSG)).toBe(EMPTY_OVERLAY_SLICE);

    store.getState().startStream(SESS, MSG, { initialContent: '' });
    expect(selectStreamingOverlaySlice(store.getState(), SESS, 'other-msg')).toBe(
      EMPTY_OVERLAY_SLICE,
    );
    expect(selectStreamingOverlaySlice(store.getState(), 'other-sess', MSG)).toBe(
      EMPTY_OVERLAY_SLICE,
    );
    expect(selectStreamingOverlaySlice(store.getState(), SESS, null)).toBe(EMPTY_OVERLAY_SLICE);
    expect(selectStreamingOverlaySlice(store.getState(), null, null)).toBe(EMPTY_OVERLAY_SLICE);

    // 缺 session_id（测试构造 / 历史行字段缺失）：沿用旧 derive 的按 messageId 匹配语义
    const fallback = selectStreamingOverlaySlice(store.getState(), null, MSG);
    expect(fallback.matched).toBe(true);
    expect(fallback.toolCalls).toEqual([]);
    expect(fallback.toolDrafts).toEqual([]);

    store.getState().clearStream(SESS, MSG);
    expect(selectStreamingOverlaySlice(store.getState(), SESS, MSG)).toBe(EMPTY_OVERLAY_SLICE);
    expect(selectStreamingOverlaySlice(store.getState(), null, MSG)).toBe(EMPTY_OVERLAY_SLICE);
  });

  it('匹配时返回热字段，内容 flush 后 shallow 不等（触发该气泡重渲染）', () => {
    const store = useChatStreamStore;
    store.getState().resetAll();
    store.getState().startStream(SESS, MSG, { initialContent: '' });
    const before = selectStreamingOverlaySlice(store.getState(), SESS, MSG);
    expect(before.matched).toBe(true);
    expect(shallow(before, EMPTY_OVERLAY_SLICE)).toBe(false);

    store.getState().applyStreamDelta(SESS, MSG, { contentDelta: '正文', reasoningDelta: '想' });
    const after = selectStreamingOverlaySlice(store.getState(), SESS, MSG);
    expect(after.content).toBe('正文');
    expect(after.reasoning).toBe('想');
    expect(shallow(before, after)).toBe(false);
  });

  it('buildStreamingOverlayMessage: 未匹配返回 null；空 reasoning / tool_calls 归一化', () => {
    expect(buildStreamingOverlayMessage(EMPTY_OVERLAY_SLICE)).toBeNull();
    const overlay = buildStreamingOverlayMessage({
      matched: true,
      content: '正文',
      reasoning: '',
      toolCalls: [],
      toolDrafts: [],
    });
    expect(overlay).toEqual({
      content: '正文',
      reasoning_content: null,
      tool_calls: undefined,
    });
  });

  it('草稿合并：正式工具调用之后拼 draftsToToolCalls 草稿卡（streamingArgs）', () => {
    const store = useChatStreamStore;
    store.getState().resetAll();
    store.getState().startStream(SESS, MSG, { initialContent: '' });
    store.getState().setStreamingMeta(SESS, MSG, { iteration: 1 });
    store.getState().appendOrUpdateToolCall(SESS, { id: 't1', name: 'read_file', args: {} });
    store.getState().appendToolCallArgsDelta(SESS, {
      iteration: 1,
      index: 0,
      id: 't2',
      name: 'search',
      arguments_delta: '{"q":"x"}',
    });
    const slice = selectStreamingOverlaySlice(store.getState(), SESS, MSG);
    const overlay = buildStreamingOverlayMessage(slice);
    expect(overlay).not.toBeNull();
    expect(overlay!.tool_calls).toHaveLength(2);
    expect(overlay!.tool_calls![0]).toMatchObject({ id: 't1', name: 'read_file' });
    expect(overlay!.tool_calls![1]).toMatchObject({
      id: 't2',
      name: 'search',
      streamingArgs: '{"q":"x"}',
    });
  });
});
