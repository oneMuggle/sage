// src/features/send-message/streamDeltaApply.ts
/**
 * 流式增量合批的纯状态迁移（2026-12-23 UI 流式渲染性能优化）。
 *
 * 合批器（streamDeltaCoalescer.ts）每窗口 flush 一批后，由 chatStreamStore 的
 * `applyStreamDelta` action 一次 `set` 完成：content / reasoning / toolArgs /
 * state / agentMeta / retry 自动清除。本模块为纯函数，store 只做薄委托。
 *
 * 同时提供 `hasStreamingMetaChange` —— `setStreamingMeta` 的「无变化即 no-op」
 * 守卫：guard 只拦截所有 patch 字段与现值 Object.is 全等、且没有 retry 自动
 * 清除要做的写入，消除每事件冗余 set 造成的无谓订阅通知。
 */
import type { AgentEvent } from '../../shared/api';

import type { SessionStreamSlots, StreamingState } from './chatStreamStore';
import { applyToolCallArgsDelta, type ToolCallArgsDelta } from './toolCallDraft';

/** 一批增量在 store 里的应用补丁（字段均可选，至少一个）。 */
export interface StreamDeltaPatch {
  /** 追加到 streaming.content（默认追加；replaceContent=true 时视为全量替换）。 */
  contentDelta?: string;
  /** 整体替换 streaming.content（重接路径 acc 全量）。 */
  contentFull?: string;
  /** true → contentDelta 作为全量替换（首个真实 token 替换占位符）。 */
  replaceContent?: boolean;
  /** 追加到 streaming.reasoning。 */
  reasoningDelta?: string;
  /** 整体替换 streaming.reasoning。 */
  reasoningFull?: string;
  /** 顺序折叠进 streamingToolDrafts（applyToolCallArgsDelta）。 */
  toolArgs?: ToolCallArgsDelta[];
  /** streaming.state；非 retry 状态会触发 retryInfo 自动清除（同 setStreamingMeta）。 */
  state?: AgentEvent['state'] | null;
  /** 阶段 4：当前 agent id（主路径 if (agent_id || iteration) 语义）。 */
  currentAgentId?: string | null;
  /** P2：当前迭代轮次。 */
  iteration?: number;
}

/**
 * 在给定 `sessions` 表中应用一批增量，返回新表；无变化（messageId 不匹配 /
 * 字段全等）返回 null，调用方保持原 state 引用（不触发订阅通知）。
 */
export function applyStreamDeltaToSessions(
  sessions: Record<string, SessionStreamSlots>,
  sessionId: string,
  messageId: string,
  patch: StreamDeltaPatch,
): Record<string, SessionStreamSlots> | null {
  const slots = sessions[sessionId];
  const streaming = slots?.streaming;
  if (!slots || !streaming || streaming.messageId !== messageId) return null;
  let next: StreamingState = streaming;

  if (patch.contentFull !== undefined) {
    if (patch.contentFull !== next.content) next = { ...next, content: patch.contentFull };
  } else if (patch.contentDelta !== undefined && patch.contentDelta.length > 0) {
    next = {
      ...next,
      content: patch.replaceContent ? patch.contentDelta : next.content + patch.contentDelta,
    };
  }

  if (patch.reasoningFull !== undefined) {
    if (patch.reasoningFull !== next.reasoning) next = { ...next, reasoning: patch.reasoningFull };
  } else if (patch.reasoningDelta !== undefined && patch.reasoningDelta.length > 0) {
    next = { ...next, reasoning: next.reasoning + patch.reasoningDelta };
  }

  if (patch.currentAgentId !== undefined && patch.currentAgentId !== next.currentAgentId) {
    next = { ...next, currentAgentId: patch.currentAgentId };
  }
  if (patch.iteration !== undefined && patch.iteration !== next.iteration) {
    next = { ...next, iteration: patch.iteration };
  }
  if (patch.state !== undefined && patch.state !== next.state) {
    next = { ...next, state: patch.state };
  }
  // 2026-10-20 retry 自动清除 —— 语义对齐 setStreamingMeta：非 retry 状态到达
  // 即清 retryInfo 并记 retryInfoClearedAt（供 useChat 判定"本轮曾重试过"）。
  if (patch.state !== undefined && patch.state !== 'retry' && next.retryInfo != null) {
    if (next._retryHideTimer) clearTimeout(next._retryHideTimer);
    next = {
      ...next,
      retryInfo: null,
      retryInfoClearedAt: Date.now(),
      _retryHideTimer: undefined,
    };
  }

  let drafts = slots.streamingToolDrafts;
  if (patch.toolArgs !== undefined && patch.toolArgs.length > 0) {
    for (const delta of patch.toolArgs) {
      drafts = applyToolCallArgsDelta(drafts, delta);
    }
  }

  if (next === streaming && drafts === slots.streamingToolDrafts) return null;
  return {
    ...sessions,
    [sessionId]: { ...slots, streaming: next, streamingToolDrafts: drafts },
  };
}

/** setStreamingMeta 可写字段（与 StreamingState 对齐）。 */
const META_KEYS = ['state', 'currentAgentId', 'iteration', 'memory_refs', 'rag_citations'] as const;

export type StreamingMetaPatch = Partial<Pick<StreamingState, (typeof META_KEYS)[number]>>;

/**
 * `setStreamingMeta` 是否需要真正写入。patch 每个给定字段都与现值 Object.is
 * 相等、且没有 retryInfo 自动清除要做 → false（no-op，保持 state 引用）。
 */
export function hasStreamingMetaChange(
  streaming: StreamingState,
  patch: StreamingMetaPatch,
): boolean {
  if (patch.state !== undefined && patch.state !== 'retry' && streaming.retryInfo != null) {
    return true;
  }
  for (const key of META_KEYS) {
    const value = patch[key];
    if (value === undefined) continue;
    if (!Object.is(streaming[key], value)) return true;
  }
  return false;
}
