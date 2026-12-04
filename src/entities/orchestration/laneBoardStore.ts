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

interface LaneBoardState {
  lanes: Lane[];
  /** P2-5: board 快照的整体新鲜度摘要；board 拉取失败时置 null（不阻塞 lanes 渲染）。 */
  boardSummary: FreshnessSummaryInfo | null;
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
  'task.succeeded': 'succeeded',
  'task.completed': 'succeeded',
  'task.failed': 'failed',
  'task.cancelled': 'cancelled',
};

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
  loading: false,
  error: null,
  teamIdFilter: null,

  async load(teamId?: string) {
    set({ loading: true, error: null, teamIdFilter: teamId ?? null });
    try {
      const params: { team_id?: string } = {};
      if (teamId) params.team_id = teamId;
      const lanes = await orchestrationClient.listLanes(params);
      set({ lanes, loading: false });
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
      set({ lanes, error: null });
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
    const newStatus = CANONICAL_TASK_STATUS[event.event_type];
    if (!newStatus) return;
    const taskId = event.entity?.task_id;
    if (!taskId) return;
    const laneId = `lane-${taskId}`;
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
