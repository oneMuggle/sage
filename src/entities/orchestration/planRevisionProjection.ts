/**
 * run.plan.updated 投影 —— 单一来源（2026-12-06，半接线收口 M3）。
 *
 * 同一个 canonical 事件此前只在 laneBoardStore 内联投影；runControlStore 不消费，
 * 两处若有差异行为无法对拍。本模块把「事件 → 计划修订摘要」的语义集中到一处，
 * 由 laneBoardStore / runControlStore 共用，PlanRevisionPanel 也复用同一类型。
 */
import type { RunEvent } from '../../shared/api/orchEvents';

/** run 级计划修订摘要（lane 卡徽章 + 修订面板共用）。 */
export interface PlanRevisionInfo {
  revision: number;
  action?: string;
  updatedAt: number;
}

export interface RunPlanUpdatedProjection {
  runId: string;
  info: PlanRevisionInfo;
}

type PlanEvent = Pick<RunEvent, 'event_type' | 'run_id' | 'payload' | 'occurred_at'>;

/**
 * 将 `run.plan.updated` 投影为 run 级修订摘要。
 *
 * 非目标事件返回 null（调用方直接忽略）；payload 形状异常时 revision 兜底为 0，
 * 与旧 laneBoardStore 内联实现完全一致。
 */
export function projectRunPlanUpdated(event: PlanEvent): RunPlanUpdatedProjection | null {
  if (event.event_type !== 'run.plan.updated') return null;
  const payload = (event.payload ?? {}) as Record<string, unknown>;
  const change = (payload.plan_change ?? {}) as Record<string, unknown>;
  const revision = typeof payload.revision === 'number' ? payload.revision : 0;
  return {
    runId: event.run_id,
    info: {
      revision,
      action: typeof change.action === 'string' ? change.action : undefined,
      updatedAt: event.occurred_at,
    },
  };
}
