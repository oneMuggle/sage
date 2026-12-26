/**
 * Canonical orchestration event types — mirrors backend/domain/orch_events.py
 *
 * Phase 2 of the subagent realtime monitoring plan. These types define the
 * frontend representation of the unified RunEvent envelope, RunSnapshot, and
 * TaskSummary that the backend publishes via NDJSON.
 *
 * The backend assigns `seq` (per-run monotonic), `event_id`, and `occurred_at`.
 * The frontend consumes these events in order, deduplicates by `event_id`, and
 * detects gaps via `seq`.
 */

// ---------------------------------------------------------------------------
// Event type enumerations — kept in sync with Python TaskEventType / etc.
// ---------------------------------------------------------------------------

export type TaskEventType =
  | 'task.planned'
  | 'task.queued'
  | 'task.started'
  | 'task.waiting_input'
  | 'task.waiting_approval'
  | 'task.retrying'
  | 'task.succeeded'
  | 'task.failed'
  | 'task.cancel_requested'
  | 'task.cancelled'
  | 'task.blocked'
  | 'task.skipped'
  | 'task.paused'
  | 'task.resumed'
  | 'task.progress'
  // P2-S（2026-12-16）：子代理运行中 report 汇报（子→父，观测型不改任务态）
  | 'task.reported'
  // 2026-12-18：停滞分级守护观测事件（idle/in-tool 超阈提醒，观测型不改任务态）
  | 'task.stalled'
  // Agent Hive P0（2026-12-26）：子代理对等消息 / 升级提问（观测型不改任务态）
  | 'task.peer_message'
  | 'task.escalated';

export type StepEventType =
  | 'task.step.started'
  | 'task.step.completed'
  | 'task.step.failed'
  | 'task.step.progress'
  // P2-Q（2026-12-15）：子代理输出增量（{stream, delta, iteration}）
  | 'task.step.output_delta';

export type ControlEventType =
  | 'task.context.append_requested'
  | 'task.context.appended'
  | 'task.context.delivered'
  | 'task.context.acknowledged'
  | 'task.run_requested'
  | 'task.approval_requested'
  | 'task.approval_resolved';

/**
 * 2026-12-07：Lane 域事件（lane-executor 生命周期）。
 * 与 task 域解耦 —— dispatcher 已发 task 域生命周期，lane.* 不得再投影成任务。
 */
export type LaneEventType =
  | 'lane.ready'
  | 'lane.running'
  | 'lane.retrying'
  | 'lane.succeeded'
  | 'lane.failed'
  | 'lane.stopped'
  | 'lane.progress'
  | 'lane.stalled';

export type RunEventType =
  | TaskEventType
  | StepEventType
  | ControlEventType
  | LaneEventType
  | 'run.created'
  | 'run.started'
  | 'run.completed'
  | 'run.failed'
  | 'run.cancelled'
  | 'run.paused'
  | 'run.resumed'
  | 'run.plan.updated'
  | 'plan.drift';

// ---------------------------------------------------------------------------
// RunEvent — the unified envelope
// ---------------------------------------------------------------------------

export interface RunEvent {
  /** Unique event identifier (backend-generated UUID) */
  event_id: string;
  /** Run this event belongs to */
  run_id: string;
  /** Per-run monotonic sequence number (backend-assigned) */
  seq: number;
  /** Event type (see TaskEventType / StepEventType / ControlEventType) */
  event_type: RunEventType;
  /** Unix timestamp in milliseconds when the event occurred */
  occurred_at: number;
  /** Producer identifier (e.g., "lane-executor", "chat-dispatcher") */
  producer: string;
  /** Producer generation — newer generations supersede older ones */
  producer_generation: number;
  /** Entity identifiers (task_id, lane_id, step_id, agent_id — whichever apply) */
  entity: RunEventEntity;
  /** Event payload — structure depends on event_type */
  payload: Record<string, unknown>;
  /** Visibility: "user" (shown to user) or "internal" (debug only) */
  visibility: 'user' | 'internal';
  /** Schema version for forward compatibility */
  schema_version: string;
  /** Optional idempotency key for commands */
  command_id?: string;
}

export interface RunEventEntity {
  task_id?: string;
  lane_id?: string;
  step_id?: string;
  /** 2026-12-05：子代理 step 事件带的人类可读步骤名（后端 _entity_step）。 */
  step_name?: string;
  agent_id?: string;
}

// ---------------------------------------------------------------------------
// RunSnapshot — aggregated view of a run's current state
// ---------------------------------------------------------------------------

export interface RunSnapshot {
  run_id: string;
  status: 'draft' | 'running' | 'completed' | 'failed' | 'cancelled' | 'paused';
  summary: Record<string, number>;
  last_event_seq: number;
  updated_at: number;
  tasks: TaskSummary[];
}

export interface TaskSummary {
  task_id: string;
  agent_id: string | null;
  status:
    | 'pending'
    | 'planned'
    | 'queued'
    | 'running'
    | 'retrying'
    | 'succeeded'
    | 'completed'
    | 'failed'
    | 'cancelled'
    | 'skipped'
    | 'paused'
    | 'waiting_input'
    | 'waiting_approval'
    | 'blocked';
  current_step_id: string | null;
  output_preview: string | null;
  error: string | null;
  /** Monotonic counter bumped on every task event (CAS baseline for steer). */
  revision?: number;
  /** Planner-declared dependencies — task_ids that must complete before this one. */
  blocked_by?: string[];
  /** Human-readable task label (from planner decomposition). */
  label?: string;
  /** P1-3（2026-12-10）：等待原因枚举（approval/questionnaire/...）。 */
  wait_reason?: string | null;
}

// ---------------------------------------------------------------------------
// Connection status for the NDJSON subscription
// ---------------------------------------------------------------------------

export type ConnectionStatus = 'connecting' | 'connected' | 'disconnected' | 'resyncing';

// ---------------------------------------------------------------------------
// Type guards
// ---------------------------------------------------------------------------

export function isTaskEvent(event: RunEvent): boolean {
  return event.event_type.startsWith('task.') && !event.event_type.startsWith('task.step.');
}

export function isStepEvent(event: RunEvent): boolean {
  return event.event_type.startsWith('task.step.');
}

export function isControlEvent(event: RunEvent): boolean {
  return (
    event.event_type.startsWith('task.context.') ||
    event.event_type.startsWith('task.run_') ||
    event.event_type.startsWith('task.approval_')
  );
}

export function isRunEvent(event: RunEvent): boolean {
  return event.event_type.startsWith('run.');
}

/** 2026-12-07：lane 域事件守卫（lane-executor 生命周期，不投影任务状态）。 */
export function isLaneEvent(event: RunEvent): boolean {
  return event.event_type.startsWith('lane.');
}

export function isTerminalTaskStatus(status: TaskSummary['status']): boolean {
  return (
    status === 'succeeded' ||
    status === 'completed' ||
    status === 'failed' ||
    status === 'cancelled' ||
    status === 'skipped'
  );
}

export function auditOrchEventsGovernance(
  state: {
    connectionStatus?: ConnectionStatus;
    activeTaskCount?: number;
  } = {},
): {
  module: 'src/shared/api/orchEvents.ts';
  phase: 'P145';
  connectionStatus: ConnectionStatus;
  activeTaskCount: number;
  healthy: boolean;
} {
  const connectionStatus: ConnectionStatus =
    state.connectionStatus === 'connecting' ||
    state.connectionStatus === 'disconnected' ||
    state.connectionStatus === 'resyncing'
      ? state.connectionStatus
      : 'connected';
  const activeTaskCount =
    typeof state.activeTaskCount === 'number' && Number.isFinite(state.activeTaskCount)
      ? Math.max(0, Math.trunc(state.activeTaskCount))
      : 0;
  return {
    module: 'src/shared/api/orchEvents.ts',
    phase: 'P145',
    connectionStatus,
    activeTaskCount,
    healthy: connectionStatus !== 'disconnected' && activeTaskCount >= 0,
  };
}

// ---------------------------------------------------------------------------
// M1: task transcript — message-level subagent process records
// Mirrors backend/data/orch_transcript_repo.py TaskTranscriptMessage
// ---------------------------------------------------------------------------

export type TranscriptMessageRole = 'user' | 'assistant' | 'tool';

export type TranscriptMessageType =
  | 'goal'
  | 'reasoning'
  | 'assistant'
  | 'tool_call'
  | 'tool_result'
  | 'error';

export interface TaskTranscriptMessage {
  seq: number;
  role: TranscriptMessageRole;
  message_type: TranscriptMessageType;
  content: string | null;
  reasoning: string | null;
  tool_name: string | null;
  tool_call_id: string | null;
  /** 后端以 JSON 存储，API 返回时已解析为对象（解析失败时为原始字符串）。 */
  tool_args: unknown;
  tool_result: string | null;
  is_error: boolean;
  duration_ms: number | null;
  /** Unix epoch ms */
  created_at: number;
}

export interface TaskTranscriptResponse {
  run_id: string;
  task_id: string;
  messages: TaskTranscriptMessage[];
  /** 已返回页的最后 seq；请求方作为下一次 after_seq。 */
  next_seq: number;
  has_more: boolean;
}
