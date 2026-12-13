/**
 * 子代理活动中央投影（P2-1，2026-12-12）。
 *
 * 单一投影：把 ``subagent_event`` 镜像原始事件流（环形缓冲）折叠成交互式
 * 活动条目 —— tool_call ↔ tool_result 配对（状态/耗时）、审批生命周期、
 * 提问/失败/预算延长成条 —— 并派生回合相位。实时面板与任务树共用同一
 * 投影，避免各组件各自拼装展示逻辑漂移。
 *
 * 相位机参照 opencode turn-phase-machine：failed / waiting（等审批/等回答）
 * 不算 live，只有 acting / observing 才允许"进行中"的脉冲动画。
 */
import type { SubagentLiveEvent, SubagentLiveState } from '../../shared/api/types';

export type AgentActivityKind = 'tool' | 'approval' | 'question' | 'failed' | 'budget';

export type AgentActivityStatus = 'running' | 'completed' | 'error' | 'waiting' | 'info';

export interface AgentActivityItem {
  /** 稳定键：tool_call_id 或合成 `${phase}-${ts}`（不含滑动窗口下标）。 */
  id: string;
  kind: AgentActivityKind;
  status: AgentActivityStatus;
  /** 展示标题（工具名 / 审批 / 提问 / 失败 / 预算延长）。 */
  title: string;
  /** 参数或结果摘要（单行折叠 + 截断）。 */
  detail?: string;
  durationMs?: number;
  isError?: boolean;
  /** 事件时间戳（epoch ms；旧事件缺省 0）。 */
  ts: number;
  agentId: string;
  taskId: string;
}

export type AgentTurnPhase = 'idle' | 'acting' | 'observing' | 'waiting' | 'failed';

export interface LiveActivity {
  items: AgentActivityItem[];
  phase: AgentTurnPhase;
  /** 是否"真进行中"（acting / observing）——失败/等待不算 live。 */
  live: boolean;
}

/** 投影条目上限（前端环形缓冲 20 条对齐；防御性封顶）。 */
export const MAX_ACTIVITY_ITEMS = 20;

/** 摘要单行截断长度。 */
export const MAX_ACTIVITY_DETAIL_CHARS = 160;

function trimDetail(text?: string | null): string | undefined {
  const normalized = (text ?? '').replace(/\s+/g, ' ').trim();
  if (!normalized) return undefined;
  return normalized.length > MAX_ACTIVITY_DETAIL_CHARS
    ? `${normalized.slice(0, MAX_ACTIVITY_DETAIL_CHARS - 1)}…`
    : normalized;
}

function eventMeta(event: SubagentLiveEvent) {
  return {
    ts: typeof event.ts === 'number' ? event.ts : 0,
    agentId: event.agent_id || 'subagent',
    taskId: event.task_id || '',
  };
}

/**
 * 事件流 → 活动条目（保序；tool_call_id 配对；尾部保留上限条）。
 *
 * 环形缓冲可能先丢弃 tool_call 而保留 tool_result —— 孤立结果独立成条，
 * 不丢信息（id 用 tool_call_id 或合成键）。
 */
export function projectAgentActivity(
  events: readonly SubagentLiveEvent[] | null | undefined,
): AgentActivityItem[] {
  const items: AgentActivityItem[] = [];
  if (!events || events.length === 0) return items;
  const byToolCall = new Map<string, AgentActivityItem>();

  events.forEach((event) => {
    const meta = eventMeta(event);
    switch (event.phase) {
      case 'tool_call': {
        // 重复 tool_call_id（重试/复用同一 id）：复用已有条目就地刷新，
        // 避免配对 map 覆盖导致前一条调用永久停在 running（假进行中）。
        const existing = event.tool_call_id ? byToolCall.get(event.tool_call_id) : undefined;
        if (existing) {
          existing.status = 'running';
          existing.isError = false;
          existing.title = event.tool_name ?? existing.title;
          existing.detail = trimDetail(event.args_summary) ?? existing.detail;
          existing.ts = meta.ts;
          break;
        }
        const id = event.tool_call_id ?? `tool-${meta.ts}`;
        const item: AgentActivityItem = {
          id,
          kind: 'tool',
          status: 'running',
          title: event.tool_name ?? 'tool',
          detail: trimDetail(event.args_summary),
          ts: meta.ts,
          agentId: meta.agentId,
          taskId: meta.taskId,
        };
        items.push(item);
        if (event.tool_call_id) byToolCall.set(event.tool_call_id, item);
        break;
      }
      case 'tool_result': {
        const matched = event.tool_call_id ? byToolCall.get(event.tool_call_id) : undefined;
        const isError = Boolean(event.is_error);
        if (matched) {
          matched.status = isError ? 'error' : 'completed';
          matched.isError = isError;
          if (typeof event.duration_ms === 'number') {
            matched.durationMs = event.duration_ms;
          }
          const detail = trimDetail(event.preview);
          if (detail) matched.detail = detail;
        } else {
          items.push({
            id: event.tool_call_id ?? `result-${meta.ts}`,
            kind: 'tool',
            status: isError ? 'error' : 'completed',
            title: event.tool_name ?? 'tool',
            detail: trimDetail(event.preview),
            durationMs: typeof event.duration_ms === 'number' ? event.duration_ms : undefined,
            isError,
            ts: meta.ts,
            agentId: meta.agentId,
            taskId: meta.taskId,
          });
        }
        break;
      }
      case 'approval_requested': {
        items.push({
          id: `approval-${meta.ts}`,
          kind: 'approval',
          status: 'waiting',
          title: event.tool_name ?? 'tool',
          detail: '等待审批',
          ts: meta.ts,
          agentId: meta.agentId,
          taskId: meta.taskId,
        });
        break;
      }
      case 'approval_resolved': {
        // 标记最近一条等待中的审批条目（resolved 事件不带 tool_call_id）。
        const waiting = [...items]
          .reverse()
          .find((item) => item.kind === 'approval' && item.status === 'waiting');
        if (waiting) {
          const denied = event.approved === false;
          waiting.status = denied ? 'error' : 'completed';
          waiting.isError = denied;
          waiting.detail = denied ? '审批被拒绝' : '审批通过';
        }
        break;
      }
      case 'question': {
        items.push({
          id: `question-${meta.ts}`,
          kind: 'question',
          status: 'waiting',
          title: '等待用户回答',
          detail: trimDetail(event.live_step),
          ts: meta.ts,
          agentId: meta.agentId,
          taskId: meta.taskId,
        });
        break;
      }
      case 'failed': {
        items.push({
          id: `failed-${meta.ts}`,
          kind: 'failed',
          status: 'error',
          title: '子任务失败',
          detail: trimDetail(event.preview ?? event.live_step),
          isError: true,
          ts: meta.ts,
          agentId: meta.agentId,
          taskId: meta.taskId,
        });
        break;
      }
      case 'budget_extended': {
        items.push({
          id: `budget-${meta.ts}`,
          kind: 'budget',
          status: 'info',
          title: '迭代预算已延长',
          detail: trimDetail(event.live_step),
          ts: meta.ts,
          agentId: meta.agentId,
          taskId: meta.taskId,
        });
        break;
      }
      default:
        break;
    }
  });

  return items.slice(-MAX_ACTIVITY_ITEMS);
}

/**
 * 回合相位：从尾向前找最近一条可定相事件。
 *
 * - failed → failed（不算 live）
 * - approval_requested / question → waiting（人在等，不算 live）
 * - tool_call → acting；tool_result / 通过的 approval_resolved → observing
 * - 被拒绝的 approval_resolved → waiting（拒绝后并未恢复执行，不脉冲）
 * - budget_extended 跳过继续向前看；无事件 → idle
 *
 * 注：failed 不粘滞 —— 其后若出现真实活动（工具调用/结果），相位按
 * 恢复执行处理（当前子代理 failed 为终止态，生产路径其后再无事件）。
 */
export function deriveTurnPhase(
  events: readonly SubagentLiveEvent[] | null | undefined,
): AgentTurnPhase {
  if (!events || events.length === 0) return 'idle';
  for (let index = events.length - 1; index >= 0; index -= 1) {
    switch (events[index].phase) {
      case 'failed':
        return 'failed';
      case 'approval_requested':
      case 'question':
        return 'waiting';
      case 'tool_call':
        return 'acting';
      case 'tool_result':
        return 'observing';
      case 'approval_resolved':
        return events[index].approved === false ? 'waiting' : 'observing';
      default:
        break; // budget_extended：不改变相位，继续向前看
    }
  }
  return 'idle';
}

/** 是否"真进行中"——只有 acting / observing 允许脉冲动画。 */
export function isActivityLive(phase: AgentTurnPhase): boolean {
  return phase === 'acting' || phase === 'observing';
}

/** 任务板 live 态 → 投影汇总（面板/任务树共用入口）。 */
export function projectLiveActivity(live: SubagentLiveState | null | undefined): LiveActivity {
  const events = live?.events ?? [];
  const items = projectAgentActivity(events);
  const phase = deriveTurnPhase(events);
  return {
    items,
    phase,
    live: isActivityLive(phase),
  };
}
