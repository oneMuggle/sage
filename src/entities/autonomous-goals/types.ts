/**
 * 闲时自主目标执行系统 — TypeScript 类型定义
 *
 * 与后端 API (autonomous_goals_router.py) 的 Pydantic 模型对齐。
 */

// ---------- 枚举类型 ----------

export type GoalStatus =
  | 'pending'
  | 'running'
  | 'paused'
  | 'waiting'
  | 'blocked'
  | 'disarmed'
  | 'awaiting_acceptance'
  | 'completed'
  | 'failed'
  | 'cancelled'
  | 'usage_limited';

export interface GoalStatusReason {
  code: string;
  detail: string;
}

export type DegradationLevel = 'none' | 'model_downgrade' | 'task_simplify' | 'stopped';

export type CheckpointType = 'file' | 'command' | 'code' | 'custom';

// ---------- 闲时延迟执行 ----------

export type TriggerMode = 'immediate' | 'conditional';

export type ConditionType = 'idle' | 'time_window' | 'resource' | 'no_active' | 'manual';

export interface ExecutionCondition {
  type: ConditionType;
  params: Record<string, unknown>;
  // 示例: { type: 'idle', params: { min_idle_minutes: 15 } }
  // 示例: { type: 'time_window', params: { start: '02:00', end: '06:00' } }
}

// ---------- 值对象 ----------

export interface TimeWindow {
  off_peak_start: string; // "HH:MM"
  off_peak_end: string; // "HH:MM"
  weekends_off_peak: boolean;
  holidays: string[]; // "YYYY-MM-DD"
  min_pricing_tier: string;
  timezone: string;
}

export interface ExecutionBudget {
  max_rounds: number;
  max_hours: number;
  max_tokens: number;
  stop_on_failure: boolean;
}

export interface Checkpoint {
  id: string;
  type: CheckpointType;
  description: string;
  file_path: string | null;
  verification_command: string | null;
  expected_pattern: string | null;
  verified: boolean;
  /** 3D G13：完成度加权聚合权重（缺省 1.0） */
  weight?: number;
}

// ---------- 批次 2D（G8/G9）----------

/** 确定性质量门禁（G8）：每轮在 LLM verifier 前执行。 */
export interface QualityGate {
  command: string;
  max_attempts?: number;
  timeout_s?: number;
  description?: string;
  /** v56：门禁命令的执行目录（缺省用目标会话绑定工作区） */
  cwd?: string;
}

/** v56：完成契约五字段（对标 hermes Completion Contract）。 */
export interface GoalContract {
  outcome: string;
  verification: string;
  constraints: string;
  boundaries: string;
  stop_when: string;
}

export type WaitKind = 'job' | 'session' | 'pid' | 'seconds' | 'delegation';

/** WAITING 的等待屏障（G9）：kind + 目标 + 进入等待的时间。 */
export interface GoalWaitOn {
  kind: WaitKind;
  job_id?: string;
  session_id?: string;
  pid?: number;
  seconds?: number;
  /** ISO 8601 */
  since: string;
}

// ---------- 核心模型 ----------

export interface Goal {
  id: string;
  name: string;
  description: string;
  status: GoalStatus;
  session_id: string | null;
  time_window: TimeWindow;
  budget: ExecutionBudget;
  checkpoints: Checkpoint[];
  current_round: number;
  created_at: string; // ISO 8601
  started_at: string | null;
  completed_at: string | null;
  total_tokens_used: number;
  completion_percentage: number;
  degradation_level: DegradationLevel;
  last_error: string | null;
  trigger_mode: TriggerMode;
  execution_conditions: ExecutionCondition[];
  /** v36：写回 CAS 版本 */
  revision: number;
  /** v36：执行进程世代（重启后不自动续跑） */
  boot_id: string | null;
  /** v36：PAUSED/BLOCKED 的机器可读原因 */
  status_reason: GoalStatusReason | null;
  /** 2D G9：WAITING 的等待屏障 */
  wait_on: GoalWaitOn | null;
  /** 2D G8：确定性质量门禁 */
  quality_gates: QualityGate[];
  /** 3D G12：USAGE_LIMITED 的自动恢复时刻（ISO 8601） */
  recoverable_at?: string | null;
  /** 3D G13：完成度最近一次变化的时刻（ISO 8601） */
  progress_updated_at?: string | null;
  /** 3D G14：fresh-context 模式（每轮只带目标 + 上轮结构化交接） */
  fresh_context?: boolean;
  /** v56：完成契约五字段 */
  contract?: GoalContract | null;
  /** v56：完成后是否进入待验收（false = 自动完成） */
  require_acceptance?: boolean;
  /** v56：待验收交付摘要（确定性汇编的 markdown） */
  delivery_summary?: string | null;
  /** v56：最近一次验收驳回反馈 */
  acceptance_feedback?: string | null;
  /** v56：已确认目标定义的指纹 */
  approved_digest?: string | null;
}

export interface GoalListResponse {
  items: Goal[];
  total: number;
  limit: number;
  offset: number;
}

// ---------- G21/G23：目标结果收件箱 ----------

/** G23：收件箱条目可执行的确定性动作（与既有端点一一对应）。 */
export type GoalInboxAction = 'accept' | 'reject' | 'resume' | 'cancel';

export interface GoalInboxItem {
  goal_id: string;
  name: string;
  status: GoalStatus;
  reason_code: string | null;
  reason_detail: string;
  summary: string;
  updated_at: string | null; // ISO 8601
  completed_at: string | null; // ISO 8601
  needs_action: boolean;
  actions: GoalInboxAction[];
}

export interface GoalInboxCounts {
  awaiting_acceptance: number;
  needs_attention: number;
  recovered: number;
  recent_completed: number;
  total: number;
}

export interface GoalInboxRecoveryEntry {
  goal_id: string;
  reason: string;
  settled_rounds: number;
}

/** G21：最近一次启动期恢复报告（收件箱 recovery 字段）。 */
export interface GoalInboxRecoveryReport {
  recovered_at: string; // ISO 8601
  goals: GoalInboxRecoveryEntry[];
  orphaned_rounds: Array<{ goal_id: string; settled_rounds: number }>;
}

export interface GoalInboxResponse {
  generated_at: string; // ISO 8601
  counts: GoalInboxCounts;
  awaiting_acceptance: GoalInboxItem[];
  needs_attention: GoalInboxItem[];
  recovered: GoalInboxItem[];
  recent_completed: GoalInboxItem[];
  recovery: GoalInboxRecoveryReport | null;
}

export interface ExecutionReport {
  goal_id: string;
  goal_name: string;
  status: string;
  total_rounds: number;
  total_tasks: number;
  tasks_succeeded: number;
  tasks_failed: number;
  total_tokens_used: number;
  completion_percentage: number;
  duration_hours: number;
  degradation_level: string;
  last_error: string | null;
  /** v56：轮次明细（后端 ExecutionReportOut.rounds） */
  rounds?: Array<Record<string, unknown>>;
}

export interface GenerateCheckpointsResponse {
  goal_id: string;
  generated_count: number;
  checkpoints: Checkpoint[];
}

// ---------- 会话续跑（TEC M1）----------

export type ContinuationPhase = 'active' | 'paused' | 'blocked' | 'complete';

export interface ContinuationStatus {
  goal_id: string;
  session_id: string | null;
  phase: ContinuationPhase | null;
  armed: boolean;
  halted: boolean;
  inflight: boolean;
  consecutive_blocked: number;
  blocked_threshold: number;
  last_continued_at: string | null; // ISO 8601
}

// ---------- 目标计划版本（G10）----------

/** 计划中的一个步骤 —— 当前只固化 task_id 与描述，其余字段按原样透传。 */
export interface GoalPlanStep {
  task_id?: string;
  description?: string;
  [key: string]: unknown;
}

/** 一次计划版本记录（`goal_plan_revisions` 表的一行）。 */
export interface GoalPlanRevision {
  goal_id: string;
  /** 目标内递增版本号，从 1 开始。 */
  revision: number;
  plan: GoalPlanStep[];
  reason: string | null;
  created_at: string; // ISO 8601
}

export interface GoalPlanRevisionsResponse {
  goal_id: string;
  revisions: GoalPlanRevision[];
  count: number;
}

// ---------- 请求体 ----------

export interface CreateGoalInput {
  name: string;
  description: string;
  session_id?: string;
  time_window?: Partial<TimeWindow>;
  budget?: Partial<ExecutionBudget>;
  auto_generate_checkpoints?: boolean;
  trigger_mode?: TriggerMode;
  execution_conditions?: ExecutionCondition[];
  quality_gates?: QualityGate[];
  /** 3D G14：fresh-context 模式 */
  fresh_context?: boolean;
  /** v56：立项即定的检查点（验收标准） */
  checkpoints?: CheckpointInput[];
  /** v56：完成契约五字段 */
  contract?: Partial<GoalContract>;
  /** v56：完成后是否进入待验收 */
  require_acceptance?: boolean;
}

/** v56：创建目标时的检查点输入（id/verified 由后端生成/维护） */
export interface CheckpointInput {
  id?: string;
  type: CheckpointType;
  description: string;
  verification_command?: string | null;
  file_path?: string | null;
  expected_pattern?: string | null;
  weight?: number;
}

// ---------- v56：立项提案 ----------

export interface GoalProposalPayload {
  name: string;
  description: string;
  contract: GoalContract | null;
  checkpoints: Checkpoint[];
  quality_gates: QualityGate[];
  budget: ExecutionBudget;
  time_window: TimeWindow;
  trigger_mode: TriggerMode;
  execution_conditions: ExecutionCondition[];
  fresh_context: boolean;
  require_acceptance: boolean;
  session_id: string | null;
  plan?: Array<{ task_id: string; description: string }>;
}

export interface GoalProposal {
  id: string;
  session_id: string | null;
  status: 'pending' | 'confirmed' | 'dismissed';
  payload: GoalProposalPayload;
  created_goal_id: string | null;
  created_at: string;
  updated_at?: string | null;
}

export interface ProposalPreviewInput extends CreateGoalInput {
  generate_plan?: boolean;
  generate_checkpoints?: boolean;
}

export interface ProposalPreviewResponse {
  warnings: string[];
  checkpoints: Checkpoint[];
  quality_gates: QualityGate[];
  plan: Array<{ task_id: string; description: string }>;
  within_window_now: boolean;
  next_window_start: string | null;
  trigger_mode: TriggerMode;
  require_acceptance: boolean;
}

export interface ConfirmProposalResponse {
  proposal_id: string;
  goal: Goal;
}

export interface UpdateGoalInput {
  name?: string;
  description?: string;
  time_window?: Partial<TimeWindow>;
  budget?: Partial<ExecutionBudget>;
  status?: GoalStatus;
  quality_gates?: QualityGate[];
  /** 3D G14：切换 fresh-context 模式 */
  fresh_context?: boolean;
}

export function formatGoalAuditSummary(
  goal: Pick<
    Goal,
    'id' | 'name' | 'status' | 'completion_percentage' | 'degradation_level' | 'checkpoints'
  >,
): string {
  const verifiedCount = goal.checkpoints.filter((c) => c.verified).length;
  return `${goal.id} · status=${goal.status} · progress=${goal.completion_percentage}% · checkpoints=${verifiedCount}/${goal.checkpoints.length} · deg=${goal.degradation_level}`;
}

export function formatGoalAuditJson(
  goal: Pick<
    Goal,
    'id' | 'name' | 'status' | 'completion_percentage' | 'degradation_level' | 'checkpoints'
  >,
): string {
  return JSON.stringify(
    {
      id: goal.id,
      name: goal.name,
      status: goal.status,
      completionPercentage: goal.completion_percentage,
      verifiedCheckpoints: goal.checkpoints.filter((c) => c.verified).length,
      totalCheckpoints: goal.checkpoints.length,
      degradationLevel: goal.degradation_level,
    },
    null,
    2,
  );
}

export function auditAutonomousGoalsTypesGovernance(
  state: {
    status?: GoalStatus | string;
    degradationLevel?: DegradationLevel | string;
  } = {},
): {
  module: 'src/entities/autonomous-goals/types.ts';
  phase: 'P153';
  status: GoalStatus;
  degradationLevel: DegradationLevel;
  healthy: boolean;
} {
  const status: GoalStatus =
    state.status === 'pending' ||
    state.status === 'running' ||
    state.status === 'paused' ||
    state.status === 'waiting' ||
    state.status === 'blocked' ||
    state.status === 'disarmed' ||
    state.status === 'awaiting_acceptance' ||
    state.status === 'failed' ||
    state.status === 'cancelled' ||
    state.status === 'usage_limited'
      ? state.status
      : 'completed';
  const degradationLevel: DegradationLevel =
    state.degradationLevel === 'model_downgrade' ||
    state.degradationLevel === 'task_simplify' ||
    state.degradationLevel === 'stopped'
      ? state.degradationLevel
      : 'none';
  return {
    module: 'src/entities/autonomous-goals/types.ts',
    phase: 'P153',
    status,
    degradationLevel,
    healthy: status !== 'failed' && degradationLevel !== 'stopped',
  };
}
