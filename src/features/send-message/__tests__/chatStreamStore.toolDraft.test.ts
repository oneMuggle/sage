// src/features/send-message/__tests__/chatStreamStore.toolDraft.test.ts
// P2-O: 流式工具参数草稿切片（streamingToolDrafts）与动作单测。
import { beforeEach, describe, expect, it } from 'vitest';

import { selectSessionSlots, useChatStreamStore } from '../chatStreamStore';
import { draftsToToolCalls, TOOL_DRAFT_TAIL_LIMIT } from '../toolCallDraft';

const SESS = 'sess-draft';
const slots = () => selectSessionSlots(useChatStreamStore.getState(), SESS);

beforeEach(() => {
  useChatStreamStore.getState().resetAll();
  useChatStreamStore.getState().startStream(SESS, 'msg-1', { initialContent: '' });
});

describe('streamingToolDrafts', () => {
  it('appendToolCallArgsDelta 按 iteration:index 建草稿并累积参数', () => {
    useChatStreamStore.getState().appendToolCallArgsDelta(SESS, {
      iteration: 0,
      index: 0,
      id: 'call_1',
      name: 'write_file',
      arguments_delta: '{"path":',
    });
    let drafts = slots().streamingToolDrafts;
    expect(drafts).toHaveLength(1);
    expect(drafts[0]).toMatchObject({
      key: '0:0',
      iteration: 0,
      index: 0,
      id: 'call_1',
      name: 'write_file',
      argsTail: '{"path":',
      argsLength: 8,
    });

    useChatStreamStore.getState().appendToolCallArgsDelta(SESS, {
      iteration: 0,
      index: 0,
      arguments_delta: ' "a.md"}',
    });
    drafts = slots().streamingToolDrafts;
    expect(drafts).toHaveLength(1);
    expect(drafts[0].argsTail).toBe('{"path": "a.md"}');
    expect(drafts[0].argsLength).toBe(16);
    // id/name 不被后续空值覆盖
    expect(drafts[0].id).toBe('call_1');
    expect(drafts[0].name).toBe('write_file');
  });

  it('不同 index 各自成草稿（同一响应并发调用）', () => {
    useChatStreamStore.getState().appendToolCallArgsDelta(SESS, {
      iteration: 1,
      index: 0,
      id: 'c0',
      name: 'read_file',
      arguments_delta: '{"p":1}',
    });
    useChatStreamStore.getState().appendToolCallArgsDelta(SESS, {
      iteration: 1,
      index: 1,
      id: 'c1',
      name: 'read_file',
      arguments_delta: '{"p":2}',
    });
    const drafts = slots().streamingToolDrafts;
    expect(drafts.map((d) => d.key)).toEqual(['1:0', '1:1']);
    expect(drafts.map((d) => d.argsTail)).toEqual(['{"p":1}', '{"p":2}']);
  });

  it('argsTail 只保留尾部 TOOL_DRAFT_TAIL_LIMIT 字符，argsLength 仍计全量', () => {
    const big = 'x'.repeat(TOOL_DRAFT_TAIL_LIMIT + 500);
    useChatStreamStore.getState().appendToolCallArgsDelta(SESS, {
      iteration: 0,
      index: 0,
      id: 'call_big',
      name: 'write_file',
      arguments_delta: big,
    });
    const draft = slots().streamingToolDrafts[0];
    expect(draft.argsTail).toHaveLength(TOOL_DRAFT_TAIL_LIMIT);
    expect(draft.argsTail).toBe(big.slice(-TOOL_DRAFT_TAIL_LIMIT));
    expect(draft.argsLength).toBe(big.length);
  });

  it('consumeToolCallDraft 按 (iteration,id) 精确匹配并移除一条', () => {
    useChatStreamStore.getState().appendToolCallArgsDelta(SESS, {
      iteration: 0,
      index: 0,
      id: 'call_a',
      name: 'read_file',
      arguments_delta: '{}',
    });
    useChatStreamStore.getState().appendToolCallArgsDelta(SESS, {
      iteration: 0,
      index: 1,
      id: 'call_b',
      name: 'read_file',
      arguments_delta: '{}',
    });
    useChatStreamStore.getState().consumeToolCallDraft(SESS, {
      iteration: 0,
      id: 'call_b',
      name: 'read_file',
    });
    const drafts = slots().streamingToolDrafts;
    expect(drafts.map((d) => d.id)).toEqual(['call_a']);
  });

  it('consumeToolCallDraft 无 id 命中时按 name 兜底（空名草稿也可收编）', () => {
    useChatStreamStore.getState().appendToolCallArgsDelta(SESS, {
      iteration: 0,
      index: 0,
      name: '',
      arguments_delta: '{"p":1}',
    });
    useChatStreamStore.getState().appendToolCallArgsDelta(SESS, {
      iteration: 0,
      index: 1,
      name: 'bash',
      arguments_delta: '{"cmd":"ls"}',
    });
    useChatStreamStore.getState().consumeToolCallDraft(SESS, {
      iteration: 1, // 不同 iteration 不匹配
      id: 'call_x',
      name: 'bash',
    });
    expect(slots().streamingToolDrafts).toHaveLength(2);
    useChatStreamStore.getState().consumeToolCallDraft(SESS, {
      iteration: 0,
      id: 'call_new',
      name: 'bash',
    });
    expect(slots().streamingToolDrafts.map((d) => d.index)).toEqual([0]);
    // 再次消费同名（已无同名）→ 空名草稿兜底被收编
    useChatStreamStore.getState().consumeToolCallDraft(SESS, {
      iteration: 0,
      id: 'call_new2',
      name: 'bash',
    });
    expect(slots().streamingToolDrafts).toEqual([]);
  });

  it('consumeToolCallDraft 同名多个候选时按最小 index 消费（对齐 build() 排序）', () => {
    // 乱序插入：index 1 在前、index 0 在后
    useChatStreamStore.getState().appendToolCallArgsDelta(SESS, {
      iteration: 0,
      index: 1,
      name: 'bash',
      arguments_delta: '{}',
    });
    useChatStreamStore.getState().appendToolCallArgsDelta(SESS, {
      iteration: 0,
      index: 0,
      name: 'bash',
      arguments_delta: '{}',
    });
    useChatStreamStore.getState().consumeToolCallDraft(SESS, {
      iteration: 0,
      id: 'call_new',
      name: 'bash',
    });
    expect(slots().streamingToolDrafts.map((d) => d.index)).toEqual([1]);
  });

  it('clearToolCallDrafts / startStream / finalizeStep 清空草稿', () => {
    const seed = () =>
      useChatStreamStore.getState().appendToolCallArgsDelta(SESS, {
        iteration: 0,
        index: 0,
        id: 'c',
        name: 'bash',
        arguments_delta: '{}',
      });
    seed();
    useChatStreamStore.getState().clearToolCallDrafts(SESS);
    expect(slots().streamingToolDrafts).toEqual([]);

    seed();
    useChatStreamStore.getState().startStream(SESS, 'msg-2', { initialContent: '' });
    expect(slots().streamingToolDrafts).toEqual([]);

    seed();
    useChatStreamStore.getState().finalizeStep(SESS, 'msg-2', 'msg-3');
    expect(slots().streamingToolDrafts).toEqual([]);
  });

  it('draftsToToolCalls 转成流式 overlay 形状（id/name 缺省兜底 + streamingArgs 标记）', () => {
    const calls = draftsToToolCalls([
      {
        key: '0:0',
        iteration: 0,
        index: 0,
        id: 'call_1',
        name: 'write_file',
        argsTail: '{"path":',
        argsLength: 8,
        updatedAt: 1,
      },
      {
        key: '0:1',
        iteration: 0,
        index: 1,
        id: '',
        name: '',
        argsTail: '',
        argsLength: 0,
        updatedAt: 2,
      },
    ]);
    expect(calls[0]).toEqual({
      id: 'call_1',
      name: 'write_file',
      args: {},
      streamingArgs: '{"path":',
      streamingArgsLength: 8,
    });
    expect(calls[1]).toEqual({
      id: 'draft:0:1',
      name: '…',
      args: {},
      streamingArgs: '',
      streamingArgsLength: 0,
    });
  });
});
