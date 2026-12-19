/**
 * 解析 NDJSON 流式响应
 */

export type AgentState =
  | 'idle'
  | 'thinking'
  | 'reasoning'
  | 'reasoning_delta'
  | 'reasoning_final' // 2026-09-02: 后端 reasoning 流末尾发的全量事件,前端必须 replace 而非 append
  | 'acting'
  | 'observing'
  | 'content_delta'
  // 2026-12-15 (P2-O): 工具参数流式增量（与 types/chatAndEventTypes.ts 同步）
  | 'tool_call_delta'
  // 2026-10-13: LLM 重试事件（与 types/chatAndEventTypes.ts 同步）
  | 'retry'
  | 'done'
  | 'failed'
  // Multi-Agent Orchestration (2026-08-11)
  | 'task_plan'
  | 'task_status'
  // 进度可视化 P0-2 (2026-08-12): 整盘概览,见 types.ts TaskProgressEvent。
  | 'task_progress'
  // Wave 2 (2026-08-14): reviewer 复核结论事件,见 types.ts TaskReviewEvent。
  | 'task_review'
  // P1 todo 接线 (2026-08-21): agent 任务清单全量快照。
  | 'todo_snapshot'
  // live-events P0/P1 (2026-09-06): 子代理实时镜像 + 审批模式回显。
  | 'subagent_event'
  | 'approval_mode'
  // Task 10 (2026-09-17): 自动话题检测 — 切换 segment 时由 producer 推送。
  | 'topic_shifted'
  // 2026-10-31: 动态迭代预算检查点（与 types/chatAndEventTypes.ts 同步）。
  | 'iteration_checkpoint'
  // 2026-11-07: 插话消费回执（与 types/chatAndEventTypes.ts 同步）。
  | 'steer_consumed'
  // 编排闭环 M13 (2026-12-04): LLM 动态调整计划后的演进事件。
  | 'plan_updated';

// 窄类型事件接口 —— useChat taskBoard 状态机的数据类型。
// AgentState / AgentEvent（宽松字段）见 types.ts —— 双处保持一致。
export interface TaskPlanItem {
  task_id: string;
  agent_id: string;
  goal: string;
  // P1-6 (2026-08-14): 依赖透传 —— 与 types.ts 双处一致。
  depends_on?: string[];
  parent_task_id?: string | null;
  depth?: number;
  // P1-5（2026-12-11）：写范围与同波重叠告警（与 types.ts 双处一致）。
  writes?: string[];
  write_overlap_with?: string[];
  // P2（2026-12-18）：验收标准（与 types.ts 双处一致）。
  acceptance?: string;
}

export interface TaskPlanEvent {
  state: 'task_plan';
  run_id: string;
  plan: TaskPlanItem[];
  // 编排计划卡片 UX (2026-10-26): 与 types/chatAndEventTypes.ts 双处一致。
  reasoning?: string;
}

export type TaskStatusValue = 'queued' | 'running' | 'done' | 'failed' | 'cancelled' | 'skipped';

export interface TaskStatusEvent {
  state: 'task_status';
  run_id: string;
  task_id: string;
  status: TaskStatusValue;
  agent_id: string;
  goal: string;
  error: string | null;
  output_preview: string | null;
  // P0-7 (2026-08-20): 重试次数 —— 后端 _emit_task_status 一直携带,此前前端未声明被静默丢弃。
  retry_count?: number;
  // RD13+ (round15): 重派来源任务 ID —— retry_of 重派时携带，任务树渲染"重派"徽章。
  retry_of?: string;
  // BU9 (round20): 终态任务附带的 run 窗口累计用量（tokens）—— 预算开启时携带。
  used_tokens?: number;
  // 任务层级（spec 2026-09-19，与 types.ts 同形）。
  parent_task_id?: string | null;
  depth?: number;
  // RP1 (round34, 2026-09-19): 被 LLM 动态调整过计划的任务（与 types.ts 同形）。
  adjusted?: boolean;
  // 编排闭环 M14 (2026-12-04): 失败分类与恢复动作（与 chatAndEventTypes.ts 同步）。
  failure_class?: string;
  recovery_actions?: { action: string; label: string }[];
  // P1-3（2026-12-10）：等待原因枚举（approval/questionnaire/...）。
  wait_reason?: string;
  // P1-2 (2026-12-09): 恢复方案（场景/步骤/尝试状态/升级策略）。
  retriable?: boolean;
  escalation?: 'human' | 'abort' | 'continue';
  recovery_plan?: {
    scenario: string;
    steps: { action: string; label: string }[];
    auto_attempts_allowed: number | null;
    attempt_count: number;
    max_attempts: number | null;
    state: 'not_attempted' | 'attempted' | 'exhausted';
    escalation: 'human' | 'abort' | 'continue';
  };
}

/** 进度可视化 P0-2 (2026-08-12): 整盘概览,与 types.ts TaskProgressEvent 同形。 */
export interface TaskProgressEvent {
  state: 'task_progress';
  run_id: string;
  total: number;
  done: number;
  running: number;
  queued: number;
  failed: number;
  cancelled: number;
}

/** Wave 2 (2026-08-14): reviewer 复核结论事件,与 types.ts TaskReviewEvent 同形。 */
export type ReviewVerdict = 'pass' | 'fail';

export interface TaskReviewEvent {
  state: 'task_review';
  run_id: string;
  task_id: string;
  reviewer_id: string;
  verdict: ReviewVerdict;
  assertion_count: number;
  summary: string;
}

/** P1 todo 接线: agent 自维护清单的全量快照事件。 */
export type TodoStatus = 'pending' | 'in_progress' | 'completed';

export interface TodoItem {
  content: string;
  status: TodoStatus;
  activeForm?: string;
}

export interface TodoSnapshotEvent {
  state: 'todo_snapshot';
  session_id: string;
  todos: TodoItem[];
}

export interface ToolCallRequestFE {
  id: string;
  type: 'function';
  function: {
    name: string;
    arguments: string;
  };
}

export interface ToolCallResultFE {
  tool_call_id: string;
  role: 'tool';
  content: string;
  /** 2026-12-06: 后端工具失败信号（事件 wire 新字段，旧数据缺省）。 */
  is_error?: boolean;
}

export interface AgentEvent {
  state: AgentState;
  iteration: number;
  content?: string;
  tool_call?: ToolCallRequestFE;
  tool_result?: ToolCallResultFE;
  error?: string;
  /** 阶段 4: 当前执行 agent 的 ID (供前端显示"当前处理 agent") */
  agent_id?: string;
  // Multi-Agent Orchestration (2026-08-11): 宽松字段（与 types.ts AgentEvent 同步）
  run_id?: string;
  plan?: TaskPlanItem[];
  // 编排闭环 M13 (2026-12-04): 计划演进事件载荷（与 chatAndEventTypes.ts 同步）。
  revision?: number;
  plan_change?: {
    action: 'add' | 'update' | 'cancel' | 'failure' | 'verify' | 'write_overlap';
    // P1-5（2026-12-11）：write_overlap 事件为全计划级，不带单一 task_id。
    task_id?: string;
    goal?: string;
    agent_id?: string;
    updated_fields?: string[];
    depends_on?: string[];
    parent_task_id?: string | null;
    reason?: string;
    error?: string;
    /** P1-5：写范围重叠事件载荷 `task_id -> 对端 task_id[]`。 */
    overlaps?: Record<string, string[]>;
  };
  task_id?: string;
  status?: TaskStatusValue;
  goal?: string;
  output_preview?: string | null;
  retry_count?: number;
  // 进度可视化 P0-2 (2026-08-12): 5 元组快照字段,与 TaskProgressEvent 对齐。
  total?: number;
  done?: number;
  running?: number;
  queued?: number;
  failed?: number;
  cancelled?: number;
  // Wave 2 (2026-08-14): task_review 事件 4 可选字段（仅 state='task_review' 时携带）。
  reviewer_id?: string;
  verdict?: ReviewVerdict;
  assertion_count?: number;
  summary?: string;
  // P1 todo 接线: todo_snapshot 全量快照字段。
  todos?: TodoItem[];
  session_id?: string;
  // Task 10 (2026-09-17): topic_shifted 事件载荷 — 自动切换 segment 时推送。
  segment_id?: number;
  reason?: string;
  // right-panel R5 (2026-09-19): workspace_changed 事件载荷（与 types.ts 同步）。
  change?: { path: string; kind?: string };
  // 2026-11-07: state === 'steer_consumed' 时携带被消费的插话 id 列表。
  steer_info?: { ids: string[] };
}

export async function* parseNDJSONStream(
  stream: ReadableStream<Uint8Array>,
): AsyncGenerator<AgentEvent, void, unknown> {
  const reader = stream.getReader();
  const decoder = new TextDecoder();
  let buffer = '';

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) {
        buffer += decoder.decode();
        break;
      }
      buffer += decoder.decode(value, { stream: true });

      const lines = buffer.split('\n');
      buffer = lines.pop() ?? '';

      for (const line of lines) {
        const trimmed = line.trim();
        if (!trimmed) continue;
        try {
          const evt = JSON.parse(trimmed) as AgentEvent;
          yield evt;
        } catch {
          // 忽略解析失败的行
        }
      }
    }

    const trimmed = buffer.trim();
    if (trimmed) {
      try {
        yield JSON.parse(trimmed) as AgentEvent;
      } catch {
        // 忽略
      }
    }
  } finally {
    reader.releaseLock();
  }
}

export function formatAgentEventSummary(
  evt: Pick<AgentEvent, 'state' | 'run_id' | 'task_id'>,
): string {
  return `${evt.state} · run=${evt.run_id ?? 'none'} · task=${evt.task_id ?? 'none'}`;
}

export function formatAgentEventJson(
  evt: Pick<AgentEvent, 'state' | 'run_id' | 'task_id' | 'status' | 'plan'>,
): string {
  return JSON.stringify(
    {
      state: evt.state,
      runId: evt.run_id ?? null,
      taskId: evt.task_id ?? null,
      status: evt.status ?? null,
      planCount: evt.plan?.length ?? 0,
    },
    null,
    2,
  );
}

export function auditLlmStreamGovernance(): string {
  return JSON.stringify(
    {
      schema: 'sage.shared.api.llm_stream.governance.v1',
      phase: 'P176',
      supportsNdjson: true,
      sampleSummary: formatAgentEventSummary({
        state: 'thinking',
        run_id: 'r1',
        task_id: 't1',
      }),
    },
    null,
    2,
  );
}
