/**
 * RunControlStore — independent Zustand store for orchestration run/task state.
 *
 * Separated from chatStreamStore so users can view run status after leaving
 * the chat page. Consumes RunEvent objects from the NDJSON stream and
 * maintains per-run snapshots with dedup (event_id / seq) and gap detection.
 */

import { create } from 'zustand';

import type {
  ConnectionStatus,
  RunEvent,
  RunSnapshot,
  TaskSummary,
} from '../../shared/api/orchEvents';

import { projectRunPlanUpdated, type PlanRevisionInfo } from './planRevisionProjection';

// ---------------------------------------------------------------------------
// P2-Q: 子代理实时输出（task.step.output_delta）缓冲
// ---------------------------------------------------------------------------

export type LiveOutputStream = 'content' | 'reasoning';

/** 实时输出增量块（canonical task.step.output_delta 事件载荷投影）。 */
export interface LiveOutputChunk {
  seq: number;
  stream: LiveOutputStream;
  delta: string;
}

/** 每任务实时输出缓冲上限（块数 / 总字符）—— 尾截断，仅用于实时尾块展示。 */
export const MAX_LIVE_OUTPUT_CHUNKS = 200;
export const MAX_LIVE_OUTPUT_CHARS = 32_000;

/**
 * P2-Q：可安全裁剪在飞输出段的边界事件白名单。
 *
 * 仅限 sink 在 flush 输出之后发布的事件（ACTING/OBSERVING/审批/提问/恢复）
 * 与任务终态事件。`task.paused`/`task.resumed`、`run.plan.updated`、
 * `lane.stalled` 等虽可能带 task_id，但与输出段无关 —— 若当作边界会误裁
 * 正在流式输出的实时块。
 */
const OUTPUT_BOUNDARY_EVENT_TYPES: ReadonlySet<string> = new Set([
  'task.started',
  'task.succeeded',
  'task.completed',
  'task.failed',
  'task.cancelled',
  'task.skipped',
  'task.waiting_input',
  'task.waiting_approval',
  'task.approval_requested',
  'task.approval_resolved',
  'task.step.started',
  'task.step.completed',
  'task.step.failed',
]);

function trimLiveOutputChunks(chunks: LiveOutputChunk[]): LiveOutputChunk[] {
  let next =
    chunks.length > MAX_LIVE_OUTPUT_CHUNKS
      ? chunks.slice(chunks.length - MAX_LIVE_OUTPUT_CHUNKS)
      : chunks;
  let total = next.reduce((n, c) => n + c.delta.length, 0);
  if (total <= MAX_LIVE_OUTPUT_CHARS) return next;
  let start = 0;
  while (start < next.length - 1 && total > MAX_LIVE_OUTPUT_CHARS) {
    total -= next[start].delta.length;
    start += 1;
  }
  next = next.slice(start);
  if (next.length === 1 && next[0].delta.length > MAX_LIVE_OUTPUT_CHARS) {
    const last = next[0];
    next = [{ ...last, delta: last.delta.slice(-MAX_LIVE_OUTPUT_CHARS) }];
  }
  return next;
}

/**
 * 裁剪某 task 已固化段的实时块（边界事件 seq 之前）。
 *
 * P2-Q：子代理输出段在任意非 output_delta 任务事件（step.started/completed、
 * waiting、终态等）之前已由 sink flush 完毕 —— 该边界事件到达时，seq 更小的
 * 实时块即为「已完成段」，删除后 live 缓冲只保留当前在飞段的增量。
 * 返回新 Map；无需改动返回 null（调用方复用旧引用）。
 */
export function pruneLiveOutputBefore(
  byTask: Map<string, LiveOutputChunk[]>,
  taskId: string,
  seq: number,
): Map<string, LiveOutputChunk[]> | null {
  const existing = byTask.get(taskId);
  if (!existing || !existing.some((c) => c.seq < seq)) return null;
  const remaining = existing.filter((c) => c.seq >= seq);
  const next = new Map(byTask);
  if (remaining.length > 0) next.set(taskId, remaining);
  else next.delete(taskId);
  return next;
}

/** 从 output_delta 事件构造实时输出 chunk（非法载荷 → null）。 */
export function projectOutputDeltaEvent(event: RunEvent): {
  runId: string;
  taskId: string;
  chunk: LiveOutputChunk;
} | null {
  if (event.event_type !== 'task.step.output_delta') return null;
  const taskId = event.entity?.task_id;
  if (!taskId) return null;
  const payload = (event.payload ?? {}) as Record<string, unknown>;
  const delta = payload.delta;
  if (typeof delta !== 'string' || delta.length === 0) return null;
  // 严格校验流类型：未知值直接丢弃（不静默归入 content）。
  const rawStream = payload.stream;
  if (rawStream !== 'content' && rawStream !== 'reasoning') return null;
  return {
    runId: event.run_id,
    taskId,
    chunk: { seq: event.seq, stream: rawStream, delta },
  };
}

// ---------------------------------------------------------------------------
// Store state shape
// ---------------------------------------------------------------------------

export interface RunControlState {
  /** Per-run snapshots keyed by run_id */
  runs: Map<string, RunSnapshot>;

  /** Last seen seq per run (for dedup / reconnection) */
  lastSeqByRunId: Map<string, number>;

  /** Seen event_ids per run (dedup) */
  seenEventIdsByRunId: Map<string, Set<string>>;

  /** Bounded event history used by the detail timeline */
  eventsByRunId: Map<string, RunEvent[]>;

  /**
   * P2-Q（2026-12-15）：子代理实时输出缓冲 —— run → task → 增量块（尾截断）。
   * 仅由 `task.step.output_delta` 事件写入；不写入 `eventsByRunId` 时间线历史。
   */
  liveOutputByRunId: Map<string, Map<string, LiveOutputChunk[]>>;

  /**
   * 2026-12-06（M3）：run.plan.updated → 每 run 的最新计划修订摘要。
   * 与 laneBoardStore 共用 planRevisionProjection 的同一投影语义。
   * 注意：当前无 UI 消费者（修订面板走 getPlanRevisions 懒加载）；
   * 字段为 Chat 时间线等后续消费端预留，勿按死状态清理。
   */
  planRevisionsByRun: Record<string, PlanRevisionInfo>;

  /** Runs that need snapshot resync after a sequence gap */
  resyncRequiredRunIds: Set<string>;

  /**
   * Runs whose terminal status was set explicitly by a run-level event
   * (run.completed / run.failed / run.cancelled). Explicit terminal status
   * is authoritative and cannot be overridden by subsequent task events.
   * Task-derived terminal statuses are NOT tracked here, so they may be
   * recomputed when new task events arrive.
   */
  explicitTerminalRunIds: Set<string>;

  /** NDJSON connection status */
  connectionStatus: ConnectionStatus;

  /** Currently selected run_id (for detail drawer) */
  selectedRunId: string | null;

  /** Currently selected task_id (for detail drawer) */
  selectedTaskId: string | null;
  // RD19 (round35): 选中任务的使用统计（来源：聊天任务板终态事件）。
  // M4.3b: used_cost_usd —— 已定价金额（USD 估算），未知定价为 undefined。
  selectedTaskMeta: {
    used_tokens?: number;
    duration_ms?: number;
    used_cost_usd?: number;
  } | null;

  /** Error messages for UI display */
  errors: string[];

  // -- Actions --

  /** Apply a single event to the store, updating snapshots as needed */
  applyEvent: (event: RunEvent) => void;

  /** Apply a batch of events (sorted by seq ascending) */
  applyEvents: (events: RunEvent[]) => void;

  /** Set a run snapshot directly (e.g., from REST snapshot fetch) */
  setRunSnapshot: (snapshot: RunSnapshot) => void;

  /** Mark a seq gap detected → trigger resync */
  markGapDetected: (runId: string, expectedSeq: number, actualSeq: number) => void;

  /** Clear the resync marker after a fresh snapshot has been applied */
  clearResyncRequired: (runId: string) => void;

  /** Set connection status */
  setConnectionStatus: (status: ConnectionStatus) => void;

  /** Select a run/task for the detail drawer */
  selectTask: (
    runId: string | null,
    taskId: string | null,
    meta?: {
      used_tokens?: number;
      duration_ms?: number;
      used_cost_usd?: number;
    } | null,
  ) => void;

  /** Add an error message */
  addError: (message: string) => void;

  /** Clear all errors */
  clearErrors: () => void;

  /** Reset the entire store (for testing / app restart) */
  resetAll: () => void;
}

// ---------------------------------------------------------------------------
// Event reducer — translates a RunEvent into snapshot mutations
// ---------------------------------------------------------------------------

function applyEventToSnapshot(
  runs: Map<string, RunSnapshot>,
  event: RunEvent,
  explicitTerminalRunIds: Set<string>,
): { runs: Map<string, RunSnapshot>; explicitTerminalRunIds: Set<string> } {
  const { run_id, event_type, entity, payload } = event;

  // Ensure run exists
  let run = runs.get(run_id);
  if (!run) {
    run = {
      run_id,
      status: 'draft',
      summary: {},
      last_event_seq: 0,
      updated_at: event.occurred_at,
      tasks: [],
    };
  }

  // Update last_event_seq
  run = {
    ...run,
    last_event_seq: Math.max(run.last_event_seq, event.seq),
    updated_at: event.occurred_at,
  };

  // Handle run-level events
  if (event_type.startsWith('run.')) {
    const statusMap: Record<string, RunSnapshot['status']> = {
      'run.created': 'draft',
      'run.started': 'running',
      'run.completed': 'completed',
      'run.failed': 'failed',
      'run.cancelled': 'cancelled',
      'run.paused': 'paused',
      'run.resumed': 'running',
    };
    const terminalRunStatuses = new Set(['completed', 'failed', 'cancelled']);
    if (statusMap[event_type]) {
      run = { ...run, status: statusMap[event_type] };
    }
    // Explicit run-level terminal status is authoritative — record it so
    // subsequent task events cannot override it via derivation.
    const next = new Map(runs);
    next.set(run_id, run);
    const nextExplicit = new Set(explicitTerminalRunIds);
    if (terminalRunStatuses.has(statusMap[event_type])) {
      nextExplicit.add(run_id);
    }
    return { runs: next, explicitTerminalRunIds: nextExplicit };
  }

  // lane.* 是 lane 域事件（2026-12-07）：只推进 seq/时间，不投影任务状态——
  // 否则 entity.task_id 会把 lane 生命周期误认成任务事件，凭空造出「幽灵任务」。
  if (event_type.startsWith('lane.')) {
    const next = new Map(runs);
    next.set(run_id, run);
    return { runs: next, explicitTerminalRunIds };
  }

  // Handle task-level events
  const taskId = entity.task_id;
  if (!taskId) {
    const next = new Map(runs);
    next.set(run_id, run);
    return { runs: next, explicitTerminalRunIds };
  }

  const tasks = [...run.tasks];
  let taskIdx = tasks.findIndex((t) => t.task_id === taskId);

  // P2-S：task.reported 是观测型事件 —— 未知任务直接忽略（乱序/回放不造
  // 幽灵任务，与后端 snapshot_store 同口径）；只推进 run 级 seq/时间。
  // 2026-12-18：task.stalled（停滞分级守护）同款观测语义。
  if (taskIdx < 0 && (event_type === 'task.reported' || event_type === 'task.stalled')) {
    const next = new Map(runs);
    next.set(run_id, run);
    return { runs: next, explicitTerminalRunIds };
  }

  // Ensure task exists
  if (taskIdx < 0) {
    tasks.push({
      task_id: taskId,
      agent_id: entity.agent_id ?? null,
      status: 'pending',
      current_step_id: null,
      output_preview: null,
      error: null,
    });
    taskIdx = tasks.length - 1;
  }

  const task: TaskSummary = { ...tasks[taskIdx] };

  // Update agent_id if present
  if (entity.agent_id) {
    task.agent_id = entity.agent_id;
  }

  // Map task events to status transitions
  const taskStatusMap: Record<string, TaskSummary['status']> = {
    'task.planned': 'planned',
    'task.queued': 'queued',
    'task.started': 'running',
    'task.waiting_input': 'waiting_input',
    'task.waiting_approval': 'waiting_approval',
    'task.retrying': 'retrying',
    'task.succeeded': 'succeeded',
    'task.completed': 'completed',
    'task.failed': 'failed',
    'task.cancel_requested': 'cancelled',
    'task.cancelled': 'cancelled',
    'task.blocked': 'blocked',
    'task.skipped': 'skipped',
    'task.paused': 'paused',
    'task.resumed': 'running',
  };

  if (taskStatusMap[event_type]) {
    task.status = taskStatusMap[event_type];
  }

  // Update current_step_id from step events
  if (event_type.startsWith('task.step.') && entity.step_id) {
    task.current_step_id = entity.step_id;
  }

  // Update output_preview / error from payload
  if (payload.output_preview && typeof payload.output_preview === 'string') {
    task.output_preview = payload.output_preview as string;
  }
  if (payload.error && typeof payload.error === 'string') {
    task.error = payload.error as string;
  }
  // 2026-12-08：依赖/标签随生命周期 payload 透传（依赖图数据源）。
  if (Array.isArray(payload.blocked_by)) {
    task.blocked_by = (payload.blocked_by as unknown[]).map(String);
  }
  if (typeof payload.label === 'string' && payload.label) {
    task.label = payload.label;
  }
  // P1-3：等待原因随 waiting 事件写入；非 waiting 的任务事件离开等待态时
  // 清空（step 事件不改变等待语义；lane.* 已在上方短路）。
  const isWaitingEvent =
    event_type === 'task.waiting_input' || event_type === 'task.waiting_approval';
  const isStepLifecycle = event_type.startsWith('task.step.');
  // P2-S：task.reported 是观测型汇报事件，不改变任务态、不清 wait_reason
  // （与后端 snapshot_store 同口径）。2026-12-18：task.stalled 同款观测型。
  const isObservationalEvent = event_type === 'task.reported' || event_type === 'task.stalled';
  if (typeof payload.wait_reason === 'string' && payload.wait_reason) {
    task.wait_reason = payload.wait_reason;
  } else if (!isWaitingEvent && !isStepLifecycle && !isObservationalEvent) {
    task.wait_reason = null;
  }

  tasks[taskIdx] = task;

  // Update run summary counts
  const summary: Record<string, number> = {};
  for (const t of tasks) {
    summary[t.status] = (summary[t.status] ?? 0) + 1;
  }

  run = { ...run, tasks, summary };

  // Derive run-level status from terminal task states.
  // Priority: failed > cancelled > completed.
  //
  // Skip derivation when the run has an explicit terminal status set by
  // a run-level event (run.completed/run.failed/run.cancelled) — those
  // are authoritative and must not be overwritten by later task events.
  // Task-derived terminal statuses are NOT recorded in
  // `explicitTerminalRunIds`, so they remain recomputable: if a
  // one-task run was derived-completed by task.succeeded and then a
  // task.failed event arrives, the next derivation sees all-terminal
  // again and upgrades the status to 'failed'.
  //
  // Apply even when the run is not in 'running' state — some backends
  // may emit terminal task events without a preceding `run.started`
  // (e.g., crash recovery, synthetic test fixtures).
  const allTerminal = tasks.every(
    (t) =>
      t.status === 'succeeded' ||
      t.status === 'completed' ||
      t.status === 'failed' ||
      t.status === 'cancelled' ||
      t.status === 'skipped',
  );
  const isExplicitTerminal = explicitTerminalRunIds.has(run_id);
  if (allTerminal && tasks.length > 0 && !isExplicitTerminal) {
    const hasFailed = tasks.some((t) => t.status === 'failed');
    const hasCancelled = tasks.some((t) => t.status === 'cancelled');
    const derivedStatus: RunSnapshot['status'] = hasFailed
      ? 'failed'
      : hasCancelled
        ? 'cancelled'
        : 'completed';
    run = { ...run, status: derivedStatus };
  }

  const next = new Map(runs);
  next.set(run_id, run);
  return { runs: next, explicitTerminalRunIds };
}

// ---------------------------------------------------------------------------
// Store creation
// ---------------------------------------------------------------------------

export const useRunControlStore = create<RunControlState>((set, get) => ({
  runs: new Map<string, RunSnapshot>(),
  lastSeqByRunId: new Map<string, number>(),
  seenEventIdsByRunId: new Map<string, Set<string>>(),
  eventsByRunId: new Map<string, RunEvent[]>(),
  liveOutputByRunId: new Map<string, Map<string, LiveOutputChunk[]>>(),
  planRevisionsByRun: {} as Record<string, PlanRevisionInfo>,
  resyncRequiredRunIds: new Set<string>(),
  explicitTerminalRunIds: new Set<string>(),
  connectionStatus: 'disconnected' as ConnectionStatus,
  selectedRunId: null as string | null,
  selectedTaskId: null as string | null,
  selectedTaskMeta: null as {
    used_tokens?: number;
    duration_ms?: number;
    used_cost_usd?: number;
  } | null,
  errors: [] as string[],

  applyEvent: (event: RunEvent) => {
    set((prev) => {
      const { run_id, seq, event_id } = event;

      // Dedup by event_id and reject sequence regressions.
      const seen = prev.seenEventIdsByRunId.get(run_id) ?? new Set<string>();
      const lastSeq = prev.lastSeqByRunId.get(run_id) ?? 0;
      if (seen.has(event_id) || (lastSeq > 0 && seq <= lastSeq)) {
        return prev;
      }

      // Apply event to snapshots
      const { runs: newRuns, explicitTerminalRunIds: newExplicit } = applyEventToSnapshot(
        prev.runs,
        event,
        prev.explicitTerminalRunIds,
      );

      // 2026-12-06（M3）：run.plan.updated → 计划修订摘要（与 laneBoardStore
      // 共用 planRevisionProjection；非目标事件为 null）。
      const planProjection = projectRunPlanUpdated(event);
      const newPlanRevisions = planProjection
        ? {
            ...prev.planRevisionsByRun,
            [planProjection.runId]: planProjection.info,
          }
        : prev.planRevisionsByRun;

      // P2-Q：task.step.output_delta → 实时输出缓冲（不进时间线历史，
      // 防事件洪泛挤掉状态事件；展示由 TaskTranscriptPanel 实时尾块消费）。
      // 任意非 output_delta 的任务事件 = 边界：sink 已在该边界前 flush 完
      // 输出段 → 裁剪 seq 更小的实时块（只留当前在飞段；终态/等待事件同时
      // 完成缓冲回收）。
      const isOutputDelta = event.event_type === 'task.step.output_delta';
      const deltaProjection = isOutputDelta ? projectOutputDeltaEvent(event) : null;
      let newLiveOutput = prev.liveOutputByRunId;
      if (deltaProjection) {
        const byTask = new Map(prev.liveOutputByRunId.get(run_id) ?? []);
        const existing = byTask.get(deltaProjection.taskId) ?? [];
        byTask.set(
          deltaProjection.taskId,
          trimLiveOutputChunks([...existing, deltaProjection.chunk]),
        );
        newLiveOutput = new Map(prev.liveOutputByRunId);
        newLiveOutput.set(run_id, byTask);
      } else if (
        !isOutputDelta &&
        event.entity?.task_id &&
        OUTPUT_BOUNDARY_EVENT_TYPES.has(event.event_type)
      ) {
        // 畸形 output_delta / 非边界事件（pause/plan 修订/lane.stalled 等）
        // 不裁剪 —— 避免误删仍在流式输出的在飞段。
        const byTask = prev.liveOutputByRunId.get(run_id);
        if (byTask) {
          const pruned = pruneLiveOutputBefore(byTask, event.entity.task_id, seq);
          if (pruned) {
            newLiveOutput = new Map(prev.liveOutputByRunId);
            if (pruned.size > 0) newLiveOutput.set(run_id, pruned);
            else newLiveOutput.delete(run_id);
          }
        }
      }

      // Keep a bounded immutable event history for the timeline.
      // delta 事件（含畸形 output_delta）不进历史：已有 run 历史时复用同一
      // Map/数组引用，避免每次 output_delta 触发 Map 克隆与整页重渲染。
      let newEvents = prev.eventsByRunId;
      if (!isOutputDelta) {
        newEvents = new Map(prev.eventsByRunId);
        const history = [...(newEvents.get(run_id) ?? []), event];
        newEvents.set(run_id, history.slice(-1000));
      } else if (!newEvents.has(run_id)) {
        newEvents = new Map(prev.eventsByRunId);
        newEvents.set(run_id, []);
      }

      // Update seen + lastSeq
      const newSeen = new Map(prev.seenEventIdsByRunId);
      newSeen.set(run_id, new Set([...seen, event_id]));

      const newLastSeq = new Map(prev.lastSeqByRunId);
      newLastSeq.set(run_id, seq);

      return {
        runs: newRuns,
        explicitTerminalRunIds: newExplicit,
        eventsByRunId: newEvents,
        liveOutputByRunId: newLiveOutput,
        planRevisionsByRun: newPlanRevisions,
        seenEventIdsByRunId: newSeen,
        lastSeqByRunId: newLastSeq,
      };
    });
  },

  applyEvents: (events: RunEvent[]) => {
    // Sort by seq ascending to ensure correct ordering
    const sorted = [...events].sort((a, b) => a.seq - b.seq);
    for (const event of sorted) {
      get().applyEvent(event);
    }
  },

  setRunSnapshot: (snapshot: RunSnapshot) => {
    set((prev) => {
      const newRuns = new Map(prev.runs);
      newRuns.set(snapshot.run_id, snapshot);
      const newLastSeq = new Map(prev.lastSeqByRunId);
      newLastSeq.set(snapshot.run_id, snapshot.last_event_seq);
      const newResync = new Set(prev.resyncRequiredRunIds);
      newResync.delete(snapshot.run_id);
      // P2-Q：快照中已不存在的 task 的实时输出缓冲一并回收；
      // 快照可能滞后于已应用的 SSE 事件 —— seq 高于快照水位线的在飞块保留
      // （只在块 seq ≤ snapshot.last_event_seq 即快照确实已覆盖时裁剪）。
      let newLiveOutput = prev.liveOutputByRunId;
      const liveByTask = prev.liveOutputByRunId.get(snapshot.run_id);
      if (liveByTask && liveByTask.size > 0) {
        const snapshotTaskIds = new Set(snapshot.tasks.map((t) => t.task_id));
        const pruned = new Map(
          [...liveByTask.entries()].filter(
            ([taskId, chunks]) =>
              snapshotTaskIds.has(taskId) || chunks.some((c) => c.seq > snapshot.last_event_seq),
          ),
        );
        if (pruned.size !== liveByTask.size) {
          newLiveOutput = new Map(prev.liveOutputByRunId);
          if (pruned.size > 0) newLiveOutput.set(snapshot.run_id, pruned);
          else newLiveOutput.delete(snapshot.run_id);
        }
      }
      return {
        runs: newRuns,
        lastSeqByRunId: newLastSeq,
        resyncRequiredRunIds: newResync,
        liveOutputByRunId: newLiveOutput,
      };
    });
  },

  markGapDetected: (runId: string, expectedSeq: number, actualSeq: number) => {
    set((prev) => {
      const next = new Set(prev.resyncRequiredRunIds);
      next.add(runId);
      return { resyncRequiredRunIds: next };
    });
    get().addError(`Seq gap detected for run ${runId}: expected ${expectedSeq}, got ${actualSeq}`);
  },

  clearResyncRequired: (runId: string) => {
    set((prev) => {
      const next = new Set(prev.resyncRequiredRunIds);
      next.delete(runId);
      return { resyncRequiredRunIds: next };
    });
  },

  setConnectionStatus: (status: ConnectionStatus) => {
    set({ connectionStatus: status });
  },

  selectTask: (
    runId: string | null,
    taskId: string | null,
    meta?: {
      used_tokens?: number;
      duration_ms?: number;
      used_cost_usd?: number;
    } | null,
  ) => {
    set({ selectedRunId: runId, selectedTaskId: taskId, selectedTaskMeta: meta ?? null });
  },

  addError: (message: string) => {
    set((prev) => ({ errors: [...prev.errors, message] }));
  },

  clearErrors: () => {
    set({ errors: [] });
  },

  resetAll: () => {
    set({
      runs: new Map<string, RunSnapshot>(),
      lastSeqByRunId: new Map<string, number>(),
      seenEventIdsByRunId: new Map<string, Set<string>>(),
      eventsByRunId: new Map<string, RunEvent[]>(),
      liveOutputByRunId: new Map<string, Map<string, LiveOutputChunk[]>>(),
      planRevisionsByRun: {},
      resyncRequiredRunIds: new Set<string>(),
      explicitTerminalRunIds: new Set<string>(),
      connectionStatus: 'disconnected',
      selectedRunId: null,
      selectedTaskId: null,
      errors: [],
    });
  },
}));

export interface RunControlStoreAuditInput {
  runCount?: number;
  resyncCount?: number;
  connectionStatus?: ConnectionStatus;
  selectedRunId?: string | null;
  selectedTaskId?: string | null;
  errorCount?: number;
}

export function buildRunControlStoreAuditSnapshot(input: RunControlStoreAuditInput = {}): string {
  const runCount = Math.max(0, input.runCount ?? 0);
  const resyncCount = Math.max(0, input.resyncCount ?? 0);
  const connectionStatus = input.connectionStatus ?? 'disconnected';
  const selectedRunId = (input.selectedRunId ?? '').trim() || 'none';
  const selectedTaskId = (input.selectedTaskId ?? '').trim() || 'none';
  const errorCount = Math.max(0, input.errorCount ?? 0);
  return `runs:${runCount}|resync:${resyncCount}|conn:${connectionStatus}|run:${selectedRunId}|task:${selectedTaskId}|errs:${errorCount}`;
}

export function buildRunControlStoreAuditJson(input: RunControlStoreAuditInput = {}): string {
  const runCount = Math.max(0, input.runCount ?? 0);
  const resyncCount = Math.max(0, input.resyncCount ?? 0);
  const connectionStatus = input.connectionStatus ?? 'disconnected';
  const selectedRunId = (input.selectedRunId ?? '').trim() || 'none';
  const selectedTaskId = (input.selectedTaskId ?? '').trim() || 'none';
  const errorCount = Math.max(0, input.errorCount ?? 0);
  return JSON.stringify({
    runCount,
    resyncCount,
    connectionStatus,
    selectedRunId,
    selectedTaskId,
    errorCount,
    snapshot: buildRunControlStoreAuditSnapshot(input),
  });
}

export function auditRunControlStoreGovernance(
  state: {
    activeRunCount?: number;
    hasError?: boolean;
  } = {},
): {
  module: 'src/entities/orchestration/runControlStore.ts';
  phase: 'P154';
  activeRunCount: number;
  hasError: boolean;
  healthy: boolean;
} {
  const activeRunCount =
    typeof state.activeRunCount === 'number' && Number.isFinite(state.activeRunCount)
      ? Math.max(0, Math.trunc(state.activeRunCount))
      : 0;
  const hasError = state.hasError === true;
  return {
    module: 'src/entities/orchestration/runControlStore.ts',
    phase: 'P154',
    activeRunCount,
    hasError,
    healthy: !hasError && activeRunCount <= 50,
  };
}
