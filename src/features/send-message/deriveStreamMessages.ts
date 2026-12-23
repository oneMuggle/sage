// src/features/send-message/deriveStreamMessages.ts
/**
 * `useChat().messages` 的派生纯函数（2026-12-23 从 useChat.ts 抽出）。
 *
 * 派生规则：当 streaming 时，替换 store.messages 中对应 id 的 content /
 * reasoning_content / tool_calls —— widget 看到的最后一条 assistant 消息
 * 会"长出"内容。多步 run（step-by-step）时把 completedSteps 拼在
 * store.messages 之后，并按 id / step_index 与服务端行去重。
 *
 * 抽出的动机：useChat.ts 触达架构基线行数红线（baseline 1295），流式合批
 * 需要在其内新增接线代码；本模块为纯函数，无副作用，便于单测。
 */
import type { Message, ToolCall } from '../../shared/lib/store';

import type { StreamingState } from './chatStreamStore';
import { draftsToToolCalls, type StreamingToolDraft } from './toolCallDraft';

export interface DeriveStreamMessagesInput {
  messages: Message[];
  completedSteps: Message[];
  streamingMessageId: string | null;
  streamingContent: string;
  streamingReasoning: string;
  streamingToolCalls: ToolCall[];
  streamingToolDrafts: StreamingToolDraft[];
  streaming: StreamingState | null;
  currentSessionId: string | null;
}

export function deriveStreamMessages(input: DeriveStreamMessagesInput): Message[] {
  const {
    messages,
    completedSteps,
    streamingMessageId,
    streamingContent,
    streamingReasoning,
    streamingToolCalls,
    streamingToolDrafts,
    streaming,
    currentSessionId,
  } = input;

  // 2026-09 step-by-step: 多步 run 时把已完成的步骤消息拼接在 store.messages 之后。
  // 拼接顺序:store.messages(持久化/加载) → completedSteps(本 run 已完成步骤快照)
  // → 流式覆盖层(若 streaming.messageId 不在 store.messages / completedSteps 中,
  //   说明当前正在流的是新一步,需要追加一个虚拟消息承载流式内容)
  //
  // 2026-10-21 dedup: loadMessages 落库服务端行后, completedSteps 里的本地
  // 快照会与服务端行 (step_index 相同) 叠加导致重复渲染. 以 step_index 去重:
  // 服务端行优先, completedSteps 中同 step_index 的条目丢弃.
  const persistedStepIndexes = new Set<number>(
    messages.filter((m) => m.step_index != null).map((m) => m.step_index as number),
  );
  // 2026-11-04: step_done 会把已完成步骤实体化进 store.messages（同一 id，
  // completedSteps 仍保留一份用于服务端回读前的兜底）。渲染时按 id 去重，
  // 否则同一个气泡会出现两次；服务端行落库后仍按 step_index 兜底去重。
  const storeMessageIds = new Set<string>(messages.map((m) => m.id));
  const visibleSteps = completedSteps.filter(
    (m) =>
      !storeMessageIds.has(m.id) &&
      (m.step_index == null || !persistedStepIndexes.has(m.step_index)),
  );

  if (!streamingMessageId) {
    return visibleSteps.length > 0 ? [...messages, ...visibleSteps] : messages;
  }
  // P2-O: 参数草稿（tool_call_delta）附在正式工具调用之后，以 streamingArgs 标记渲染草稿卡
  const overlayToolCalls =
    streamingToolDrafts.length > 0
      ? [...streamingToolCalls, ...draftsToToolCalls(streamingToolDrafts)]
      : streamingToolCalls;
  const overlay: Partial<Message> = {
    content: streamingContent,
    reasoning_content: streamingReasoning || null,
    tool_calls: overlayToolCalls.length > 0 ? overlayToolCalls : undefined,
  };
  const overlayInStore = messages.some((m) => m.id === streamingMessageId);
  const overlayInCompleted = visibleSteps.some((m) => m.id === streamingMessageId);
  let next = messages.map((m) => (m.id === streamingMessageId ? { ...m, ...overlay } : m));
  if (visibleSteps.length > 0) {
    next = [
      ...next,
      ...visibleSteps.map((m) => (m.id === streamingMessageId ? { ...m, ...overlay } : m)),
    ];
  }
  if (!overlayInStore && !overlayInCompleted && streaming) {
    // 当前流式 messageId 不在 store.messages 也不在 completedSteps(说明是
    // 刚切到下一步,还没序列化到 store),追加一个虚拟消息承载流式内容
    next.push({
      id: streamingMessageId,
      session_id: currentSessionId ?? '',
      role: 'assistant',
      content: streamingContent,
      reasoning_content: streamingReasoning || null,
      tool_calls: overlayToolCalls.length > 0 ? overlayToolCalls : undefined,
      created_at: Date.now(),
    });
  }
  return next;
}
