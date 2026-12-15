// src/features/send-message/__tests__/chatStreamRuntime.toolDraft.test.ts
// P2-O: applyTransparencyAndToolEvents 对 tool_call_delta / acting 的分发。
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { AgentEvent } from '../../../shared/api';

import { selectSessionSlots, useChatStreamStore } from '../chatStreamStore';
import { applyTransparencyAndToolEvents } from '../chatStreamRuntime';
import { draftsToToolCalls } from '../toolCallDraft';

const SESS = 'sess-rt';
const slots = () => selectSessionSlots(useChatStreamStore.getState(), SESS);

function ctx() {
  return {
    sid: SESS,
    assistantId: 'msg-1',
    clientMessageId: 'cm-1',
    requestId: 'req-1',
    addMessage: vi.fn(),
    updateMessage: vi.fn(),
  };
}

function deltaEvent(over: Partial<AgentEvent> = {}): AgentEvent {
  return {
    state: 'tool_call_delta',
    iteration: 0,
    tool_call_delta: {
      index: 0,
      id: 'call_1',
      name: 'write_file',
      arguments_delta: '{"path":',
    },
    ...over,
  } as AgentEvent;
}

beforeEach(() => {
  useChatStreamStore.getState().resetAll();
  useChatStreamStore.getState().startStream(SESS, 'msg-1', { initialContent: '' });
});

describe('applyTransparencyAndToolEvents — tool_call_delta (P2-O)', () => {
  it('writes drafts to store and sets streaming state', () => {
    applyTransparencyAndToolEvents(deltaEvent(), ctx());
    const s = slots();
    expect(s.streamingToolDrafts).toHaveLength(1);
    expect(s.streamingToolDrafts[0]).toMatchObject({
      key: '0:0',
      id: 'call_1',
      name: 'write_file',
      argsTail: '{"path":',
      argsLength: 8,
    });
    expect(s.streaming?.state).toBe('tool_call_delta');
  });

  it('ignores malformed payload without index', () => {
    applyTransparencyAndToolEvents(
      {
        state: 'tool_call_delta',
        iteration: 0,
        tool_call_delta: { index: 'x' },
      } as unknown as AgentEvent,
      ctx(),
    );
    expect(slots().streamingToolDrafts).toEqual([]);
  });

  it('acting consumes matching draft and appends the real tool call', () => {
    applyTransparencyAndToolEvents(deltaEvent(), ctx());
    applyTransparencyAndToolEvents(
      {
        state: 'acting',
        iteration: 0,
        tool_call: {
          id: 'call_1',
          type: 'function',
          function: { name: 'write_file', arguments: '{"path":"a.md"}' },
        },
      } as AgentEvent,
      ctx(),
    );
    const s = slots();
    expect(s.streamingToolDrafts).toEqual([]);
    expect(s.streamingToolCalls).toEqual([
      expect.objectContaining({ id: 'call_1', name: 'write_file', args: { path: 'a.md' } }),
    ]);
  });

  it('carries agent_id into draft so multi-agent grouping sees it', () => {
    applyTransparencyAndToolEvents(deltaEvent({ agent_id: 'researcher' }), ctx());
    const drafts = slots().streamingToolDrafts;
    expect(drafts[0].agentId).toBe('researcher');
    expect(draftsToToolCalls(drafts)[0].agentId).toBe('researcher');
  });

  it('acting without drafts works unchanged (legacy backend)', () => {
    applyTransparencyAndToolEvents(
      {
        state: 'acting',
        iteration: 0,
        tool_call: {
          id: 'call_2',
          type: 'function',
          function: { name: 'read_file', arguments: '{"path":"x"}' },
        },
      } as AgentEvent,
      ctx(),
    );
    expect(slots().streamingToolCalls).toHaveLength(1);
    expect(slots().streamingToolDrafts).toEqual([]);
  });
});
