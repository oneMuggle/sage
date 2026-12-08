/**
 * LaneBoardStore - Zustand store for multi-agent orchestration board.
 *
 * Manages the three-column lane board view (active / blocked / finished)
 * with immutable updates and immutable state transitions.
 */
import { create } from 'zustand';

import type { RunEvent } from '../../shared/api/orchEvents';
import { orchestrationClient, type LaneDecisionResult } from '../../shared/api/orchestrationClient';
import type {
  CreateLanesResponse,
  FreshnessSummaryInfo,
  Lane,
  LaneBoardGroup,
  LaneEvent,
  LaneStatus,
} from '../../shared/api/types';

import { projectRunPlanUpdated, type PlanRevisionInfo } from './planRevisionProjection';

export type { PlanRevisionInfo } from './planRevisionProjection';

interface LaneBoardState {
  lanes: Lane[];
  /** P2-5: board 快照的整体新鲜度摘要；board 拉取失败时置 null（不阻塞 lanes 渲染）。 */
  boardSummary: FreshnessSummaryInfo | null;
  /** 2026-12-05（B7）：run.plan.updated → 每 run 的最新计划修订（lane 卡徽章）。 */
  planRevisionsByRun: Record<string, PlanRevisionInfo>;
  /** 2026-12-05（B5）：task.step.* → 每 lane 最近步骤时间线（卡片末条展示）。 */
  stepByLane: Record<string, LaneStepView[]>;
  /** 2026-12-08：lane.stalled 心跳外显（只展示，不改变 lane 状态机）。 */
  healthByLane: Record<string, LaneHealthView>;
  loading: boolean;
  error: string | null;
  teamIdFilter: string | null;
  load: (teamId?: string) => Promise<void>;
  refresh: () => Promise<void>;
  /** M5: planner decomposition → tasks + lanes, then refresh the board. */
  createLane: (goal: string, agent?: string) => Promise<CreateLanesResponse>;
  cancel: (laneId: string, reason?: string) => Promise<void>;
  /**
   * A4: delivery-package verdict — accept merges the retained worktree,
   * reject archives it. Returns the full decision result (merged/warning)
   * so the drawer can render the outcome; the updated lane is merged
   * into state like cancel().
   */
  decide: (
    laneId: string,
    decision: 'accept' | 'reject',
    reason?: string,
  ) => Promise<LaneDecisionResult>;
  applyEvent: (event: LaneEvent) => void;
  /**
   * live-events P2 (2026-09-07): canonical RunEvent → lane 卡片状态投影。
   * ChatDispatcher 派发的子任务 lane 键为 ``lane-<task_id>``（task_id 为
   * 聊天级 t1..tN）,与 canonical 事件 entity.task_id 一致 —— 只更新
   * 现存卡片,未知 lane 忽略（不触发 refresh 防风暴）。
   */
  applyCanonicalEvent: (event: RunEvent) => void;
  computeBoard: () => LaneBoardGroup;
}

/** canonical task.* 事件 → LaneStatus 投影表 */
const CANONICAL_TASK_STATUS: Record<string, LaneStatus> = {
  'task.queued': 'ready',
  'task.started': 'running',
  'task.retrying': 'ready',
  'task.waiting_approval': 'blocked',
  'task.waiting_input': 'blocked',
  'task.paused': 'blocked',
  'task.resumed': 'running',
  'task.succeeded': 'succeeded',
  'task.completed': 'succeeded',
  'task.failed': 'failed',
  'task.cancelled': 'cancelled',
  'task.skipped': 'cancelled',
};

/** 2026-12-08：lane.* canonical 事件 → LaneStatus 投影表。 */
const CANONICAL_LANE_STATUS: Record<string, LaneStatus> = {
  'lane.ready': 'ready',
  'lane.running': 'running',
  'lane.retrying': 'ready',
  'lane.succeeded': 'succeeded',
  'lane.failed': 'failed',
  'lane.stopped': 'stopped',
};

/** 2026-12-05（B5）：`task.step.*` 投影出的 lane 步骤视图（每 lane 保留最近 5 条）。 */
export interface LaneStepView {
  step_id: string;
  name: string;
  status: 'running' | 'done' | 'failed';
  started_at: number;
  duration_ms?: number;
  preview?: string;
}

export const MAX_STEPS_PER_LANE = 5;

/** 2026-12-08：lane.stalled 观测视图（健康徽章数据源）。 */
export interface LaneHealthView {
  status: 'stalled' | 'dead';
  at: number;
}

/**
 * 2026-12-05（v30）：canonical 事件的 lane 键解析。
 *
 * 聊天子任务的 lane_id 为 `lane-<run_id>-<task_id>`（并发 run 隔离）；
 * API 直建/旧数据可能是 `lane-<task_id>`。run 前缀优先，旧格式回退，
 * 两者都不命中返回 null（未知 lane 忽略，不触发 refresh 防风暴）。
 */
export function resolveLaneId(
  lanes: readonly Lane[],
  event: Pick<RunEvent, 'run_id' | 'entity'>,
): string | null {
  const taskId = event.entity?.task_id;
  if (!taskId) return null;
  const scoped = `lane-${event.run_id}-${taskId}`;
  if (lanes.some((lane) => lane.lane_id === scoped)) return scoped;
  const legacy = `lane-${taskId}`;
  if (lanes.some((lane) => lane.lane_id === legacy)) return legacy;
  return null;
}

const ACTIVE_STATUSES: ReadonlySet<LaneStatus> = new Set(['created', 'ready', 'running']);

const BLOCKED_STATUSES: ReadonlySet<LaneStatus> = new Set(['blocked']);

const FINISHED_STATUSES: ReadonlySet<LaneStatus> = new Set([
  'succeeded',
  'failed',
  'stopped',
  'cancelled',
]);

function getErrorMessage(error: unknown): string {
  if (error instanceof Error) return error.message;
  return String(error);
}

/**
 * 2026-12-05（B5）：`task.step.*` → lane 步骤时间线。
 *
 * started 追加/重置同 step_id；completed/failed 就地更新（迟到订阅时补一条
 * 终态记录，避免时间线丢事件）；每 lane 保留最近 MAX_STEPS_PER_LANE 条。
 */
function applyStepEvent(
  set: (partial: Partial<LaneBoardState>) => void,
  get: () => LaneBoardState,
  laneId: string,
  event: RunEvent,
): void {
  const payload = (event.payload ?? {}) as Record<string, unknown>;
  const stepId = String(event.entity?.step_id ?? payload.step_id ?? '');
  if (!stepId) return;
  const name = String(event.entity?.step_name ?? payload.step_name ?? 'step');
  const current = get().stepByLane[laneId] ?? [];

  if (event.event_type === 'task.step.started') {
    const view: LaneStepView = {
      step_id: stepId,
      name,
      status: 'running',
      started_at: event.occurred_at,
    };
    const next = [...current.filter((step) => step.step_id !== stepId), view].slice(
      -MAX_STEPS_PER_LANE,
    );
    set({ stepByLane: { ...get().stepByLane, [laneId]: next } });
    return;
  }

  // 2026-12-08：只有 completed/failed 是终态；progress/output_delta/created/
  // waiting 只更新预览与保活，绝不把步骤置 done（此前 progress 会误判完成）。
  const terminal =
    event.event_type === 'task.step.completed' ||
    event.event_type === 'task.step.failed' ||
    payload.is_error === true;
  const duration = typeof payload.duration_ms === 'number' ? payload.duration_ms : undefined;
  const preview =
    typeof payload.preview === 'string'
      ? payload.preview
      : typeof payload.output_preview === 'string'
        ? payload.output_preview
        : typeof payload.error === 'string'
          ? payload.error
          : undefined;
  if (!terminal) {
    const existing = current.find((step) => step.step_id === stepId);
    const next = existing
      ? current.map((step) =>
          step.step_id === stepId ? { ...step, preview: preview ?? step.preview } : step,
        )
      : [
          ...current,
          {
            step_id: stepId,
            name,
            status: 'running' as const,
            started_at: event.occurred_at,
            preview,
          },
        ];
    set({
      stepByLane: {
        ...get().stepByLane,
        [laneId]: next.slice(-MAX_STEPS_PER_LANE),
      },
    });
    return;
  }

  const failed = event.event_type === 'task.step.failed' || payload.is_error === true;
  const nextStatus: LaneStepView['status'] = failed ? 'failed' : 'done';
  const existingIndex = current.findIndex((step) => step.step_id === stepId);
  let next = current.map((step) =>
    step.step_id === stepId
      ? {
          ...step,
          status: nextStatus,
          duration_ms: duration ?? step.duration_ms,
          preview: preview ?? step.preview,
        }
      : step,
  );
  if (existingIndex < 0) {
    next = [
      ...next,
      {
        step_id: stepId,
        name,
        status: nextStatus,
        started_at: event.occurred_at,
        duration_ms: duration,
        preview,
      },
    ];
  }
  set({
    stepByLane: {
      ...get().stepByLane,
      [laneId]: next.slice(-MAX_STEPS_PER_LANE),
    },
  });
}

/** 2026-12-08：保留仍存在的 lane 的健康标记（load/refresh 后清理孤儿）。 */
function pruneHealth(
  map: Record<string, LaneHealthView>,
  lanes: readonly Lane[],
): Record<string, LaneHealthView> {
  const ids = new Set(lanes.map((lane) => lane.lane_id));
  const out: Record<string, LaneHealthView> = {};
  for (const [laneId, view] of Object.entries(map)) {
    if (ids.has(laneId)) out[laneId] = view;
  }
  return out;
}

/**
 * 2026-12-08：lane.* canonical 事件 → 看板投影。
 *
 * lane.stalled 只写 healthByLane（健康徽章），**不改变 lane 状态机**；
 * 其余生命周期事件按 entity.lane_id 精确命中现存卡片，未知 lane 忽略。
 */
function applyLaneEvent(
  set: (partial: Partial<LaneBoardState>) => void,
  get: () => LaneBoardState,
  laneId: string,
  event: RunEvent,
): void {
  const payload = (event.payload ?? {}) as Record<string, unknown>;
  if (event.event_type === 'lane.stalled') {
    const status: LaneHealthView['status'] = payload.status === 'dead' ? 'dead' : 'stalled';
    set({
      healthByLane: {
        ...get().healthByLane,
        [laneId]: { status, at: event.occurred_at },
      },
    });
    return;
  }
  const newStatus = CANONICAL_LANE_STATUS[event.event_type];
  if (!newStatus) return;
  const { lanes } = get();
  const index = lanes.findIndex((lane) => lane.lane_id === laneId);
  if (index === -1) return;
  const existing = lanes[index] as Lane;
  const terminal = newStatus === 'succeeded' || newStatus === 'failed' || newStatus === 'stopped';
  const updated: Lane = {
    ...existing,
    status: newStatus,
    completed_at: terminal ? event.occurred_at : existing.completed_at,
    started_at:
      newStatus === 'running' && existing.started_at == null
        ? event.occurred_at
        : existing.started_at,
  };
  const nextHealth = { ...get().healthByLane };
  delete nextHealth[laneId];
  set({
    lanes: lanes.map((lane, i) => (i === index ? updated : lane)),
    healthByLane: nextHealth,
  });
}

function groupLanes(lanes: readonly Lane[]): LaneBoardGroup {
  const active: Lane[] = [];
  const blocked: Lane[] = [];
  const finished: Lane[] = [];

  for (const lane of lanes) {
    if (ACTIVE_STATUSES.has(lane.status)) {
      active.push(lane);
    } else if (BLOCKED_STATUSES.has(lane.status)) {
      blocked.push(lane);
    } else if (FINISHED_STATUSES.has(lane.status)) {
      finished.push(lane);
    }
  }

  return { active, blocked, finished };
}

export const useLaneBoardStore = create<LaneBoardState>((set, get) => ({
  lanes: [],
  boardSummary: null,
  planRevisionsByRun: {},
  stepByLane: {},
  healthByLane: {},
  loading: false,
  error: null,
  teamIdFilter: null,

  async load(teamId?: string) {
    set({ loading: true, error: null, teamIdFilter: teamId ?? null });
    try {
      const params: { team_id?: string } = {};
      if (teamId) params.team_id = teamId;
      const lanes = await orchestrationClient.listLanes(params);
      set({
        lanes,
        loading: false,
        healthByLane: pruneHealth(get().healthByLane, lanes),
      });
      // P2-5: board 快照独立拉取 —— 失败只降级摘要（置 null），
      // 不影响 lanes 渲染（降级铁律的前端对应物）。
      try {
        const snapshot = await orchestrationClient.getBoard('ops_full');
        set({ boardSummary: snapshot.freshness_summary });
      } catch {
        set({ boardSummary: null });
      }
    } catch (error: unknown) {
      set({ lanes: [], loading: false, error: getErrorMessage(error) });
    }
  },

  async refresh() {
    const { teamIdFilter } = get();
    const params: { team_id?: string } = {};
    if (teamIdFilter) params.team_id = teamIdFilter;
    try {
      const lanes = await orchestrationClient.listLanes(params);
      set({
        lanes,
        error: null,
        healthByLane: pruneHealth(get().healthByLane, lanes),
      });
      // 与 load() 同构：board 摘要失败静默降级，不阻塞 lanes。
      try {
        const snapshot = await orchestrationClient.getBoard('ops_full');
        set({ boardSummary: snapshot.freshness_summary });
      } catch {
        set({ boardSummary: null });
      }
    } catch (error: unknown) {
      set({ error: getErrorMessage(error) });
    }
  },

  async createLane(goal: string, agent?: string) {
    try {
      const created = await orchestrationClient.createLane(agent ? { goal, agent } : { goal });
      // Refresh so the board reflects the planner-created lanes (their
      // state/agent bindings are authoritative server-side).
      await get().refresh();
      return created;
    } catch (error: unknown) {
      set({ error: getErrorMessage(error) });
      throw error;
    }
  },

  async cancel(laneId: string, reason: string = 'user_cancelled') {
    try {
      const updated = await orchestrationClient.cancelLane(laneId, reason);
      set({
        lanes: get().lanes.map((l) => (l.lane_id === laneId ? updated : l)),
      });
    } catch (error: unknown) {
      set({ error: getErrorMessage(error) });
      throw error;
    }
  },

  async decide(laneId: string, decision: 'accept' | 'reject', reason: string = '') {
    try {
      const result = await orchestrationClient.decideLane(laneId, decision, reason);
      set({
        lanes: get().lanes.map((l) => (l.lane_id === laneId ? result.lane : l)),
      });
      return result;
    } catch (error: unknown) {
      set({ error: getErrorMessage(error) });
      throw error;
    }
  },

  applyEvent(event: LaneEvent) {
    const { lanes } = get();
    const index = lanes.findIndex((l) => l.lane_id === event.lane_id);
    if (index === -1) {
      void get().refresh();
      return;
    }

    const existing = lanes[index];
    if (!existing) return;

    const statusFromEvent: Partial<Record<LaneEvent['event_type'], LaneStatus>> = {
      'lane.started': 'created',
      'lane.ready': 'ready',
      'lane.running': 'running',
      'lane.blocked': 'blocked',
      'lane.succeeded': 'succeeded',
      'lane.failed': 'failed',
      'lane.stopped': 'stopped',
    };

    const newStatus = statusFromEvent[event.event_type];
    if (!newStatus) return;

    const updated: Lane = {
      ...existing,
      status: newStatus,
      completed_at:
        newStatus === 'succeeded' || newStatus === 'failed' || newStatus === 'stopped'
          ? event.timestamp
          : existing.completed_at,
      started_at:
        newStatus === 'running' && existing.started_at == null
          ? event.timestamp
          : existing.started_at,
    };

    set({
      lanes: lanes.map((l) => (l.lane_id === event.lane_id ? updated : l)),
    });
  },

  applyCanonicalEvent(event: RunEvent) {
    // 2026-12-05（B7）：run 级计划演进 —— 写入每 run 的修订摘要，
    // LaneCard 按 lane.run_id 展示徽章；不参与任务状态投影。
    // 2026-12-06（M3）：投影逻辑收敛到 planRevisionProjection（runControlStore
    // 共用同一来源）。
    const planProjection = projectRunPlanUpdated(event);
    if (planProjection) {
      const { runId, info } = planProjection;
      set({
        planRevisionsByRun: {
          ...get().planRevisionsByRun,
          [runId]: info,
        },
      });
      return;
    }
    const newStatus = CANONICAL_TASK_STATUS[event.event_type];
    const isStepEvent = event.event_type.startsWith('task.step.');
    // 2026-12-08：lane.* 域事件（含 lane.stalled）按 entity.lane_id 投影。
    if (event.event_type.startsWith('lane.')) {
      const laneId = event.entity?.lane_id;
      if (laneId && get().lanes.some((lane) => lane.lane_id === laneId)) {
        applyLaneEvent(set, get, laneId, event);
      }
      return;
    }
    if (!isStepEvent && !newStatus) return;
    const laneId = resolveLaneId(get().lanes, event);
    if (!laneId) return; // 未知 lane（API 直建/已清理/其他 run）—— 忽略

    // 2026-12-05（B5）：task.step.* → lane 步骤时间线（不参与状态投影）。
    if (isStepEvent) {
      applyStepEvent(set, get, laneId, event);
      return;
    }

    const { lanes } = get();
    const index = lanes.findIndex((l) => l.lane_id === laneId);
    if (index === -1) return; // 未知 lane（API 直建/已清理）—— 忽略

    const existing = lanes[index] as Lane;
    const terminal =
      newStatus === 'succeeded' || newStatus === 'failed' || newStatus === 'cancelled';
    // M6（2026-12-04）：从 canonical payload 读取可观测性字段。
    // 终态事件携带 used_tokens / duration_ms / model；所有事件携带 retry_count / parent_task_id。
    const p = (event.payload ?? {}) as Record<string, unknown>;
    const updated: Lane = {
      ...existing,
      status: newStatus,
      error:
        event.event_type === 'task.failed'
          ? String(p.error ?? existing.error ?? '')
          : existing.error,
      completed_at: terminal ? event.occurred_at : existing.completed_at,
      started_at:
        newStatus === 'running' && existing.started_at == null
          ? event.occurred_at
          : existing.started_at,
      // M6 可观测性扩展：payload 有值则覆盖，否则保留既有（running 期间旧值）。
      used_tokens: typeof p.used_tokens === 'number' ? p.used_tokens : existing.used_tokens,
      model: typeof p.model === 'string' ? p.model : existing.model,
      duration_ms: typeof p.duration_ms === 'number' ? p.duration_ms : existing.duration_ms,
      parent_task_id:
        p.parent_task_id !== undefined
          ? (p.parent_task_id as string | null)
          : existing.parent_task_id,
      retry_count: typeof p.retry_count === 'number' ? p.retry_count : existing.retry_count,
    };
    set({ lanes: lanes.map((l, i) => (i === index ? updated : l)) });
  },

  computeBoard(): LaneBoardGroup {
    return groupLanes(get().lanes);
  },
}));

export interface LaneBoardStoreAuditInput {
  laneCount?: number;
  runningCount?: number;
  blockedCount?: number;
  loading?: boolean;
  hasError?: boolean;
  overallLevel?: string | null;
}

export function buildLaneBoardStoreAuditSnapshot(input: LaneBoardStoreAuditInput = {}): string {
  const laneCount = Math.max(0, input.laneCount ?? 0);
  const runningCount = Math.max(0, input.runningCount ?? 0);
  const blockedCount = Math.max(0, input.blockedCount ?? 0);
  const loading = Boolean(input.loading);
  const hasError = Boolean(input.hasError);
  const overallLevel = (input.overallLevel ?? '').trim() || 'none';
  return `lanes:${laneCount}|running:${runningCount}|blocked:${blockedCount}|loading:${loading ? 'yes' : 'no'}|err:${hasError ? 'yes' : 'no'}|freshness:${overallLevel}`;
}

export function buildLaneBoardStoreAuditJson(input: LaneBoardStoreAuditInput = {}): string {
  const laneCount = Math.max(0, input.laneCount ?? 0);
  const runningCount = Math.max(0, input.runningCount ?? 0);
  const blockedCount = Math.max(0, input.blockedCount ?? 0);
  const loading = Boolean(input.loading);
  const hasError = Boolean(input.hasError);
  const overallLevel = (input.overallLevel ?? '').trim() || 'none';
  return JSON.stringify({
    laneCount,
    runningCount,
    blockedCount,
    loading,
    hasError,
    overallLevel,
    snapshot: buildLaneBoardStoreAuditSnapshot(input),
  });
}

export function auditLaneBoardStoreGovernance(
  state: {
    laneCount?: number;
    hasError?: boolean;
  } = {},
): {
  module: 'src/entities/orchestration/laneBoardStore.ts';
  phase: 'P154';
  laneCount: number;
  hasError: boolean;
  healthy: boolean;
} {
  const laneCount =
    typeof state.laneCount === 'number' && Number.isFinite(state.laneCount)
      ? Math.max(0, Math.trunc(state.laneCount))
      : 0;
  const hasError = state.hasError === true;
  return {
    module: 'src/entities/orchestration/laneBoardStore.ts',
    phase: 'P154',
    laneCount,
    hasError,
    healthy: !hasError && laneCount <= 100,
  };
}
