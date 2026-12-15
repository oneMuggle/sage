// src/features/send-message/toolCallDraft.ts
/**
 * P2-O (2026-12-15): 流式工具参数草稿（`tool_call_delta` 事件）纯逻辑。
 *
 * 草稿切片 `streamingToolDrafts` 只活在 chatStreamStore 内存里（ACTING 之前
 * 的中间态）：`tool_call_delta` 驱动追加/更新，`acting` 到达时消费，
 * step_done / startStream / finishStream 清空 —— 永不落库。
 */
import type { ToolCall } from '../../shared/lib/store';

/**
 * 流式工具参数草稿 —— `tool_call_delta` 事件的中间态。
 * - `key`: `${iteration}:${index}`（同一响应内按 index 区分并发调用）；
 * - `argsTail`: 只保留末尾 `TOOL_DRAFT_TAIL_LIMIT` 字符（预览用）；
 * - `argsLength`: 累计参数字符数（展示"已生成 N 字符"）。
 */
export interface StreamingToolDraft {
  key: string;
  iteration: number;
  index: number;
  id: string;
  name: string;
  /** 产生该增量的智能体 ID（多智能体消息按 agent 分组时不落入 __unassigned__）。 */
  agentId?: string;
  argsTail: string;
  argsLength: number;
  updatedAt: number;
}

/** 草稿参数尾部保留上限（字符）—— 预览只需尾部，避免大参数常驻内存。 */
export const TOOL_DRAFT_TAIL_LIMIT = 2000;

/** tool_call_delta 增量输入形状（runtime 校验后传入 store 动作）。 */
export interface ToolCallArgsDelta {
  iteration: number;
  index: number;
  id?: string;
  name?: string;
  agentId?: string;
  arguments_delta?: string;
}

function tailOf(text: string): string {
  return text.length > TOOL_DRAFT_TAIL_LIMIT
    ? text.slice(text.length - TOOL_DRAFT_TAIL_LIMIT)
    : text;
}

/** 按 `${iteration}:${index}` upsert 一条草稿（id/name 只增补不覆盖）。 */
export function applyToolCallArgsDelta(
  drafts: StreamingToolDraft[],
  delta: ToolCallArgsDelta,
  now: number = Date.now(),
): StreamingToolDraft[] {
  const key = `${delta.iteration}:${delta.index}`;
  const piece = typeof delta.arguments_delta === 'string' ? delta.arguments_delta : '';
  const id = typeof delta.id === 'string' ? delta.id : '';
  const name = typeof delta.name === 'string' ? delta.name : '';
  const agentId = typeof delta.agentId === 'string' ? delta.agentId : '';
  const existing = drafts.find((d) => d.key === key);
  if (existing) {
    const next: StreamingToolDraft = {
      ...existing,
      id: existing.id || id,
      name: existing.name || name,
      agentId: existing.agentId || agentId || undefined,
      argsTail: tailOf(existing.argsTail + piece),
      argsLength: existing.argsLength + piece.length,
      updatedAt: now,
    };
    return drafts.map((d) => (d.key === key ? next : d));
  }
  return [
    ...drafts,
    {
      key,
      iteration: delta.iteration,
      index: delta.index,
      id,
      name,
      ...(agentId ? { agentId } : {}),
      argsTail: tailOf(piece),
      argsLength: piece.length,
      updatedAt: now,
    },
  ];
}

/**
 * 消费一条草稿（ACTING 到达）：同 iteration 内 id 精确匹配优先 →
 * 同名草稿 → 空名草稿（同名多个候选按最小 index 消费，对齐后端
 * `build()` 的 index 升序）；都不命中返回 null（调用方 noop）。
 */
export function consumeDraft(
  drafts: StreamingToolDraft[],
  match: { iteration: number; id?: string; name?: string },
): StreamingToolDraft[] | null {
  if (drafts.length === 0) return null;
  let idx = match.id
    ? drafts.findIndex((d) => d.iteration === match.iteration && d.id === match.id)
    : -1;
  if (idx < 0 && match.name) {
    idx = pickLowestIndex(drafts, match.iteration, match.name);
  }
  if (idx < 0 && match.name) {
    idx = pickLowestIndex(drafts, match.iteration, '');
  }
  if (idx < 0) return null;
  return drafts.filter((_, i) => i !== idx);
}

/** 同 iteration 同 name 候选中取最小 index 的下标（-1 = 无候选）。 */
function pickLowestIndex(drafts: StreamingToolDraft[], iteration: number, name: string): number {
  let best = -1;
  for (let i = 0; i < drafts.length; i += 1) {
    const d = drafts[i];
    if (d.iteration !== iteration || d.name !== name) continue;
    if (best < 0 || d.index < drafts[best].index) best = i;
  }
  return best;
}

/** 草稿 → 流式 overlay 的 ToolCall 形状（`streamingArgs` 标记草稿）。 */
export function draftsToToolCalls(drafts: StreamingToolDraft[]): ToolCall[] {
  return drafts.map((d) => ({
    id: d.id || `draft:${d.key}`,
    name: d.name || '…',
    args: {},
    ...(d.agentId ? { agentId: d.agentId } : {}),
    streamingArgs: d.argsTail,
    streamingArgsLength: d.argsLength,
  }));
}
