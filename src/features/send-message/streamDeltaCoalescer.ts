// src/features/send-message/streamDeltaCoalescer.ts
/**
 * 流式增量合批器（纯模块，无 React / store 依赖）。
 *
 * 2026-12-23 UI 流式渲染性能优化：后端每个 LLM token chunk 产一条
 * content_delta / reasoning_delta / tool_call_delta，逐条 IPC 到渲染层后
 * 每事件写 store + 重渲染整个 Chat 页。本模块把同一时间窗口内的增量事件
 * 合并为一批（默认 50ms，字符数超上限 4KB 提前 flush），由调用方一次性
 * 写 store。
 *
 * 顺序语义（barrier）：
 * - 「增量事件」（content_delta / reasoning_delta / reasoning / tool_call_delta）
 *   → accept 返回 true，事件进入缓冲；
 * - 其它任意事件 → accept 先 flushNow()（把缓冲里的增量落盘）再返回 false，
 *   调用方随后走既有处理逻辑。因此任何状态切换 / 终态（done / failed /
 *   step_done / acting / retry…）之前，之前的增量必然已经先行应用，
 *   与逐条投递的终态等价。
 *
 * 参考实现：
 * - ZCode `continuousStreamCoalescer`（16ms / 4KB / 128 事件 + barrier）
 * - deepseek-harness `createSnapshotStore({ flush: 'raf' })` + 3 帧发布
 * - openclaw `ChatRunPresentation.publish('animation-frame')` + 80ms tool 节流
 */
import type { AgentEvent } from '../../shared/api';

import type { ToolCallArgsDelta } from './toolCallDraft';

/** 合批窗口（ms）。50ms ≈ 20Hz，接近 deepseek-harness 的 3 帧发布节奏。 */
export const STREAM_DELTA_FLUSH_MS = 50;

/** 单批字符数上限（content + reasoning）。超过立即 flush，避免长增量憋在缓冲。 */
export const STREAM_DELTA_MAX_CHARS = 4096;

/** 一个合批窗口内累积的增量载荷。 */
export interface StreamDeltaBatch {
  /** 本窗口 content_delta 拼接结果（空串 = 本批无正文增量）。 */
  content: string;
  /** 本窗口 reasoning_delta / reasoning 拼接结果（空串 = 本批无推理增量）。 */
  reasoning: string;
  /** 本窗口 tool_call_delta 归一化结果（按到达顺序）。 */
  toolArgs: ToolCallArgsDelta[];
  /** 本批最后一条被合并事件的 state（用于 streaming.state 展示）。 */
  state: AgentEvent['state'] | null;
  /**
   * 本批内捕获到的 agent/iteration 元信息。语义对齐 useChat 主路径：
   * 事件满足 `evt.agent_id || evt.iteration` 时取 `{currentAgentId:
   * evt.agent_id ?? null, iteration: evt.iteration ?? 0}`；从未满足则为 null。
   */
  agentMeta: { currentAgentId: string | null; iteration: number } | null;
}

export interface StreamDeltaCoalescerOptions {
  /** 定时/超限/barrier flush 时回调（保证至少有一个增量字段非空）。 */
  onFlush: (batch: StreamDeltaBatch) => void;
  flushMs?: number;
  maxChars?: number;
}

export interface StreamDeltaCoalescer {
  /**
   * 尝试消费事件。增量事件返回 true（调用方直接 return）；
   * 非增量事件先 flush 缓冲再返回 false（barrier，调用方继续处理）。
   */
  accept(evt: AgentEvent): boolean;
  /** 同步 flush（顺序屏障 / 终态前调用）；缓冲为空时为 no-op。 */
  flushNow(): void;
  /** 清定时器并丢弃缓冲（流终止，不 flush）。 */
  dispose(): void;
  /** 是否有尚未 flush 的缓冲。 */
  hasPending(): boolean;
}

/** 归一化 tool_call_delta 事件（与 chatStreamRuntime.applyTransparencyAndToolEvents 同口径）。 */
function normalizeToolCallDelta(evt: AgentEvent): ToolCallArgsDelta | null {
  const delta = evt.tool_call_delta;
  if (!delta || typeof delta.index !== 'number' || !Number.isFinite(delta.index)) return null;
  return {
    iteration: evt.iteration,
    index: delta.index,
    id: typeof delta.id === 'string' ? delta.id : '',
    name: typeof delta.name === 'string' ? delta.name : '',
    agentId: typeof evt.agent_id === 'string' ? evt.agent_id : undefined,
    arguments_delta: typeof delta.arguments_delta === 'string' ? delta.arguments_delta : '',
  };
}

export function createStreamDeltaCoalescer(
  options: StreamDeltaCoalescerOptions,
): StreamDeltaCoalescer {
  const flushMs = options.flushMs ?? STREAM_DELTA_FLUSH_MS;
  const maxChars = options.maxChars ?? STREAM_DELTA_MAX_CHARS;

  let content = '';
  let reasoning = '';
  let toolArgs: ToolCallArgsDelta[] = [];
  let state: AgentEvent['state'] | null = null;
  let agentMeta: StreamDeltaBatch['agentMeta'] = null;
  let timer: ReturnType<typeof setTimeout> | null = null;

  const hasData = (): boolean => content.length > 0 || reasoning.length > 0 || toolArgs.length > 0;

  const clearTimer = (): void => {
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
  };

  const reset = (): void => {
    content = '';
    reasoning = '';
    toolArgs = [];
    state = null;
    agentMeta = null;
  };

  const flushNow = (): void => {
    clearTimer();
    if (!hasData()) {
      reset();
      return;
    }
    const batch: StreamDeltaBatch = { content, reasoning, toolArgs, state, agentMeta };
    reset();
    options.onFlush(batch);
  };

  const schedule = (): void => {
    if (timer !== null) return;
    timer = setTimeout(() => {
      timer = null;
      flushNow();
    }, flushMs);
  };

  const acceptDelta = (evt: AgentEvent): boolean => {
    if (evt.state === 'content_delta') {
      if (typeof evt.content !== 'string' || !evt.content) return false;
      content += evt.content;
    } else if (evt.state === 'reasoning_delta' || evt.state === 'reasoning') {
      if (typeof evt.reasoning !== 'string' || !evt.reasoning) return false;
      reasoning += evt.reasoning;
    } else if (evt.state === 'tool_call_delta') {
      const normalized = normalizeToolCallDelta(evt);
      if (!normalized) return false;
      toolArgs.push(normalized);
    } else {
      return false;
    }
    state = evt.state;
    if (evt.agent_id || evt.iteration) {
      agentMeta = {
        currentAgentId: evt.agent_id ?? null,
        iteration: evt.iteration ?? 0,
      };
    }
    if (content.length + reasoning.length >= maxChars) {
      flushNow();
    } else {
      schedule();
    }
    return true;
  };

  return {
    accept(evt: AgentEvent): boolean {
      if (acceptDelta(evt)) return true;
      // barrier：非增量事件到达前先把缓冲的增量落盘，保证顺序语义。
      flushNow();
      return false;
    },
    flushNow,
    dispose(): void {
      clearTimer();
      reset();
    },
    hasPending: hasData,
  };
}
