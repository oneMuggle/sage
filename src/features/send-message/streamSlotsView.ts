// src/features/send-message/streamSlotsView.ts
/**
 * §249 (2026-12-24) Chat 页订阅拆分的两个选择器 + overlay 构造（纯函数）。
 *
 * 背景：useChat 此前订阅整个 SessionStreamSlots —— 50ms 合批 flush 出的
 * content/reasoning/drafts 变化都会重建 derivedMessages（新数组）→ Chat 页
 * / MessageList / 全部 Message 重渲染。拆分后：
 * - useChat 只订阅结构性字段（selectStructuralSlots + shallow）—— 内容 flush
 *   不改任何字段 → useChat 不重渲染、messages 数组引用稳定；
 * - 流式气泡叶子（Message 内）自订阅热字段（selectStreamingOverlaySlice +
 *   shallow）—— 只有正在流式的那个气泡随内容重渲染。
 *
 * 两个选择器均返回新对象，调用方必须用 zustand `useShallow(selector)` 包装
 * （浅等时返回旧引用 → 零重渲染）；非匹配路径返回共享常量
 * （EMPTY_OVERLAY_SLICE）保证引用稳定。
 */
import type { Message, ToolCall } from '../../shared/lib/store';

import {
  selectSessionSlots,
  type SessionStreamSlots,
  type StreamingState,
} from './chatStreamStore';
import { draftsToToolCalls, type StreamingToolDraft } from './toolCallDraft';

/** useChat / 侧边栏会话项关心的结构性切片（不含 content/reasoning/drafts 热字段）。 */
export interface StructuralSlots {
  streamingMessageId: string | null;
  streamingState: StreamingState['state'];
  currentAgentId: string | null;
  iteration: number;
  streamingToolCalls: ToolCall[];
  taskBoard: SessionStreamSlots['taskBoard'];
  completedSteps: SessionStreamSlots['completedSteps'];
  preflightPhase: SessionStreamSlots['preflightPhase'];
  executionModeRecommendation: SessionStreamSlots['executionModeRecommendation'];
  pendingQueue: SessionStreamSlots['pendingQueue'];
  queuePaused: boolean;
  pendingSteer: SessionStreamSlots['pendingSteer'];
  todos: SessionStreamSlots['todos'];
  retryInfo: NonNullable<StreamingState['retryInfo']> | null;
}

export function selectStructuralSlots(
  state: { sessions: Record<string, SessionStreamSlots> },
  sessionId: string | null | undefined,
): StructuralSlots {
  const slots = selectSessionSlots(state, sessionId);
  const streaming = slots.streaming;
  return {
    streamingMessageId: streaming?.messageId ?? null,
    streamingState: streaming?.state ?? null,
    currentAgentId: streaming?.currentAgentId ?? null,
    iteration: streaming?.iteration ?? 0,
    streamingToolCalls: slots.streamingToolCalls,
    taskBoard: slots.taskBoard,
    completedSteps: slots.completedSteps,
    preflightPhase: slots.preflightPhase,
    executionModeRecommendation: slots.executionModeRecommendation,
    pendingQueue: slots.pendingQueue,
    queuePaused: slots.queuePaused,
    pendingSteer: slots.pendingSteer,
    todos: slots.todos,
    retryInfo: streaming?.retryInfo ?? null,
  };
}

/** 流式气泡热字段切片；matched=false 表示该消息当前不在流（或无会话/无流）。 */
export interface StreamingOverlaySlice {
  matched: boolean;
  content: string;
  reasoning: string;
  toolCalls: ToolCall[];
  toolDrafts: StreamingToolDraft[];
}

const EMPTY_TOOL_CALLS: ToolCall[] = [];
const EMPTY_DRAFTS: StreamingToolDraft[] = [];

export const EMPTY_OVERLAY_SLICE: StreamingOverlaySlice = {
  matched: false,
  content: '',
  reasoning: '',
  toolCalls: EMPTY_TOOL_CALLS,
  toolDrafts: EMPTY_DRAFTS,
};

export function selectStreamingOverlaySlice(
  state: { sessions: Record<string, SessionStreamSlots> },
  sessionId: string | null | undefined,
  messageId: string | null | undefined,
): StreamingOverlaySlice {
  if (!messageId) return EMPTY_OVERLAY_SLICE;
  let slots: SessionStreamSlots | undefined;
  if (sessionId) {
    // 快路径：常规消息都带 session_id。
    slots = state.sessions[sessionId];
    if (!slots?.streaming || slots.streaming.messageId !== messageId) return EMPTY_OVERLAY_SLICE;
  } else {
    // 兼容旧 deriveStreamMessages 的按 id 匹配语义：message 缺 session_id
    // （测试构造 / 历史行字段缺失）时在全部会话里找该 streaming 消息。
    slots = Object.values(state.sessions).find((s) => s.streaming?.messageId === messageId);
    if (!slots) return EMPTY_OVERLAY_SLICE;
  }
  return {
    matched: true,
    content: slots.streaming?.content ?? '',
    reasoning: slots.streaming?.reasoning ?? '',
    toolCalls: slots.streamingToolCalls ?? EMPTY_TOOL_CALLS,
    toolDrafts: slots.streamingToolDrafts ?? EMPTY_DRAFTS,
  };
}

/** overlay 覆盖的 Message 字段（与拆分前 deriveStreamMessages 的覆盖同语义）。 */
export type StreamingOverlayMessage = Pick<Message, 'content' | 'reasoning_content' | 'tool_calls'>;

/**
 * 把热字段切片构建为 Message 覆盖对象：
 * - content 始终以流式 content 覆盖（含空串 —— 与会话初始占位一致）；
 * - reasoning_content: reasoning || null；
 * - tool_calls: 正式工具调用 + 参数草稿（streamingArgs 草稿卡）合并，空则 undefined。
 * 不匹配返回 null（气泡直接用 base message）。
 */
export function buildStreamingOverlayMessage(
  slice: StreamingOverlaySlice,
): StreamingOverlayMessage | null {
  if (!slice.matched) return null;
  const overlayToolCalls =
    slice.toolDrafts.length > 0
      ? [...slice.toolCalls, ...draftsToToolCalls(slice.toolDrafts)]
      : slice.toolCalls;
  return {
    content: slice.content,
    reasoning_content: slice.reasoning || null,
    tool_calls: overlayToolCalls.length > 0 ? overlayToolCalls : undefined,
  };
}
