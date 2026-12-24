// src/features/send-message/deriveStreamMessages.ts
/**
 * `useChat().messages` 的派生纯函数（2026-12-23 从 useChat.ts 抽出；
 * 2026-12-24 §249 订阅拆分后不再承载实时流式内容覆盖）。
 *
 * 规则：
 * - 多步 run（step-by-step）时把 completedSteps 拼在 store.messages 之后，按
 *   id / step_index 与服务端行去重；
 * - streaming 时若 streamingMessageId 不在 store.messages / completedSteps 中
 *   （刚切到新一步尚未落库），追加一条 content 留空的虚拟占位行 —— 实时
 *   content / reasoning / tool_calls 由流式气泡叶子（Message 内
 *   useShallow 订阅 selectStreamingOverlaySlice）合并渲染，本函数输出不随
 *   内容 flush 变化（数组引用稳定 → Chat 页零重渲染）。
 */
import type { Message } from '../../shared/lib/store';

export interface DeriveStreamMessagesInput {
  messages: Message[];
  completedSteps: Message[];
  streamingMessageId: string | null;
  currentSessionId: string | null;
}

export function deriveStreamMessages(input: DeriveStreamMessagesInput): Message[] {
  const { messages, completedSteps, streamingMessageId, currentSessionId } = input;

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
  const base = visibleSteps.length > 0 ? [...messages, ...visibleSteps] : messages;

  if (!streamingMessageId) return base;
  if (base.some((m) => m.id === streamingMessageId)) return base;
  // 当前流式 messageId 不在 store.messages 也不在 completedSteps(说明是
  // 刚切到下一步,还没序列化到 store),追加虚拟占位行；内容由叶子 overlay 填充。
  return [
    ...base,
    {
      id: streamingMessageId,
      session_id: currentSessionId ?? '',
      role: 'assistant',
      content: '',
      created_at: Date.now(),
    },
  ];
}
