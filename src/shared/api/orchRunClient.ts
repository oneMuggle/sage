// src/shared/api/orchRunClient.ts
/**
 * 编排 run 生命周期客户端 —— plan 更新 / run 取消。
 * 与 orchestrationClient.ts（lane 维度：create_lane/list_lanes）互补,
 * 本客户端面向 run 维度。
 *
 * Wave 4 (2026-09-06): 历史编排记录功能移除 —— 删除 listRuns / getRun / resumeRun
 * 及其类型 (OrchRunSummary / OrchRunDetail / ResumeResponse)。
 */
import { invoke } from './desktopInvoke';
import type { TaskPlanItem } from './types';

/** C1: 会话编排 run 详情（与后端 OrchRunDetail 同构） */
export interface OrchRunDetail {
  run_id: string;
  session_id: string;
  status: string;
  created_at: number;
  plan: Array<Record<string, unknown>>;
  tasks: Array<Record<string, unknown>>;
  original_request?: string | null;
  // M4.3b: run 级金额（USD 估算）—— 定价未知为 null（前端隐藏，不显示 $0）。
  cost_usd?: number | null;
  // 2026-11-10: 确认/派发时间戳 —— 前端恢复锁定态的依据。
  confirmed_at?: number | null;
  dispatched_at?: number | null;
}

export interface SessionRunsResponse {
  runs: OrchRunDetail[];
}

// ---------------------------------------------------------------------------
// M4.2 (2026-11-23): canonical run 目录 —— TaskCenter 统一运行视图数据源。
// 与内存 taskBoard 不同，这里直接读 orch_runs/orch_tasks 真相层：会话从未在
// 前端加载过（或跨窗口运行时）也能看到运行中的 run 与子任务。
// ---------------------------------------------------------------------------

export type RunDirectoryScope = 'active' | 'failed' | 'finished' | 'all';

/** orch_runs.status 原样值（DB 词表，不做前端映射）。 */
export type DirectoryRunStatus = 'running' | 'completed' | 'failed' | 'cancelled';

/** orch_tasks.status 原样值（dispatcher 终态写 done/failed/cancelled/skipped）。 */
export type DirectoryTaskStatus =
  | 'queued'
  | 'running'
  | 'paused'
  | 'done'
  | 'failed'
  | 'cancelled'
  | 'skipped';

export interface DirectoryTask {
  task_id: string;
  run_id: string;
  agent_id: string;
  goal: string;
  status: DirectoryTaskStatus;
  retry_count: number;
  error: string | null;
  output_preview: string | null;
  started_at: number | null;
  finished_at: number | null;
  used_tokens: number | null;
  duration_ms: number | null;
  parent_task_id: string | null;
  depth: number;
  retry_of: string | null;
}

export interface DirectoryRun {
  run_id: string;
  session_id: string;
  status: DirectoryRunStatus;
  /** epoch ms */
  created_at: number;
  /** epoch ms；null = 尚未派发 */
  dispatched_at: number | null;
  /** epoch ms；用户确认计划的时间 */
  confirmed_at: number | null;
  original_request: string | null;
  final_summary: string | null;
  /** plan_json 里拆解出的计划任务（损坏时为空数组）。 */
  plan: TaskPlanItem[];
  tasks: DirectoryTask[];
}

export interface RunDirectoryResponse {
  /** epoch ms */
  generated_at: number;
  scope: RunDirectoryScope;
  runs: DirectoryRun[];
}

export interface CancelRunResponse {
  ok: boolean;
  run_id: string;
  status: string;
}

// ---------------------------------------------------------------------------
// M8（2026-12-04）：计划生命周期 —— 修订历史 + markdown 导出。
// ---------------------------------------------------------------------------

/** 计划快照（plan_json 解析后的形状；解析失败时后端原样返回字符串）。 */
export interface PlanSnapshot {
  tasks?: TaskPlanItem[];
  reasoning?: string;
  /** message 级复杂度结论（simple|medium|complex）—— 与任务级 low|medium|high 不同量纲。 */
  complexity?: string | null;
}

export interface PlanRevision {
  revision_id: string;
  run_id: string;
  /** 从 1 起，按 run 内自增 */
  revision: number;
  plan: PlanSnapshot | string;
  reason: string | null;
  /** epoch ms */
  created_at: number;
}

export interface PlanRevisionsResponse {
  run_id: string;
  revisions: PlanRevision[];
}

export const orchRunClient = {
  cancelRun(runId: string): Promise<CancelRunResponse> {
    return invoke<CancelRunResponse>('orchestration_cancel_run', { run_id: runId });
  },
  updatePlan(
    runId: string,
    plan: TaskPlanItem[],
    // 编排计划卡片 UX (2026-10-26): 修订通道拿到的新规划思路随计划落库；
    // 缺省时后端沿用库里的旧值，纯 goal 编辑不会把 reasoning 清空。
    reasoning?: string,
    // A1（2026-12-05）：乐观并发 —— 当前计划的 revision；后端不匹配返回 409。
    expectedRevision?: number,
  ): Promise<{ ok: boolean; revision?: number }> {
    const payload: Record<string, unknown> = {
      run_id: runId,
      plan,
      reasoning,
    };
    if (expectedRevision != null) {
      payload.expected_revision = expectedRevision;
    }
    return invoke<{ ok: boolean; revision?: number }>(
      'orchestration_update_plan',
      payload,
    );
  },
  // M8（2026-12-04）：计划修订历史 —— 每次 updatePlan 落一条，revision 从 1 起
  // 按 run 内自增。后端 404 = run 不存在。
  getPlanRevisions(runId: string): Promise<PlanRevisionsResponse> {
    return invoke<PlanRevisionsResponse>('orchestration_get_plan_revisions', {
      run_id: runId,
    });
  },
  // M8（2026-12-04）：计划 markdown 导出 —— 后端写 docs/plans/<run_id>-plan.md
  // 并返回仓库相对路径。后端 500 = 落盘失败（辅助功能，不阻断确认流程）。
  exportPlanMarkdown(runId: string): Promise<{ ok: boolean; run_id: string; path: string }> {
    return invoke<{ ok: boolean; run_id: string; path: string }>(
      'orchestration_export_plan_markdown',
      { run_id: runId },
    );
  },
  // R55 (round55): 单 run 详情（含 RT24/RT26 字段）。
  getRun(
    runId: string,
  ): Promise<{ session_id: string | null; status: string; tasks: Array<Record<string, unknown>> }> {
    return invoke('orchestration_get_run', { run_id: runId });
  },
  // C1 (2026-09-09): 会话编排 run 列表（新→旧）—— 历史任务板恢复数据源。
  listSessionRuns(sessionId: string, limit = 20): Promise<SessionRunsResponse> {
    return invoke<SessionRunsResponse>('orchestration_list_session_runs', {
      session_id: sessionId,
      limit,
    });
  },
  // M4.2 (2026-11-23): canonical run 目录（跨会话，新→旧）—— 统一运行视图
  // 真相层投影。scope: active=running / failed / finished=completed+cancelled / all。
  async listRunDirectory(
    scope: RunDirectoryScope = 'all',
    limit = 50,
  ): Promise<RunDirectoryResponse> {
    const resp = await invoke<RunDirectoryResponse>('orchestration_list_run_directory', {
      scope,
      limit,
    });
    return {
      generated_at: typeof resp?.generated_at === 'number' ? resp.generated_at : Date.now(),
      scope: resp?.scope ?? scope,
      runs: Array.isArray(resp?.runs) ? resp.runs : [],
    };
  },
  // B3 (2026-09-09): 单任务跳过 —— queued 短路 / running 软中断，其余子任务不受影响。
  // 409 = 任务不在本批或已终态；404 = run 不在活动注册表。
  cancelTask(
    runId: string,
    taskId: string,
  ): Promise<{ ok: boolean; task_id: string; status: string }> {
    return invoke('orchestration_cancel_run_task', { run_id: runId, task_id: taskId });
  },
  // Fix #3 (2026-09-06): 用户确认 → 唤醒 producer 启动 conductor 执行。
  // 2026-11-10: 返回 confirmed_at 供前端写入 store 恢复锁定态。
  confirmRun(runId: string): Promise<{ ok: boolean; confirmed_at: number }> {
    return invoke<{ ok: boolean; confirmed_at: number }>('orchestration_confirm_run', {
      run_id: runId,
    });
  },
  // RV2 (round8): 构造"只重跑失败任务"的计划覆盖 —— done 子任务带
  // preset_output（结果回放，不重新执行），失败子任务原样重建。
  // 409 = run 未终态 / 无失败任务 / 无计划。
  // RV4 (round27): taskIds 提供时退化为单任务重试（只重建所选任务及其
  // 下游未完成闭包，其余失败任务不进入新计划）。
  rerunFailed(
    runId: string,
    taskIds?: string[],
  ): Promise<{ session_id: string | null; goal: string; plan_override: TaskPlanItem[] }> {
    return invoke(
      'orchestration_rerun_failed',
      taskIds && taskIds.length > 0 ? { run_id: runId, task_ids: taskIds } : { run_id: runId },
    );
  },
  // Round 2 (2026-09-19): 计划模式 × 编排打通 —— 已批准计划文本 → 结构化
  // 任务项（plan_override 形状）。503 = 未配置 LLM；502 = 解析失败（前端
  // toast 引导回落单 agent 执行按钮）。
  // 编排计划卡片 UX (2026-10-26): currentPlan 非空 = 确认窗口内的自然语言
  // 修订 —— 后端走修订 prompt，只改用户提到的任务，其余逐字保留。
  planItemsFromText(
    text: string,
    currentPlan?: TaskPlanItem[],
  ): Promise<{ items: TaskPlanItem[]; reasoning: string }> {
    return invoke('orchestration_plan_items', { text, current_plan: currentPlan });
  },
};

export function formatOrchRunDetailSummary(detail: OrchRunDetail): string {
  return `${detail.run_id} · ${detail.status} · plan=${detail.plan.length} · tasks=${detail.tasks.length}`;
}

export function formatOrchRunDetailJson(detail: OrchRunDetail): string {
  return JSON.stringify(
    {
      runId: detail.run_id,
      sessionId: detail.session_id,
      status: detail.status,
      planCount: detail.plan.length,
      taskCount: detail.tasks.length,
      createdAt: detail.created_at,
    },
    null,
    2,
  );
}

export function auditOrchRunClientGovernance(): string {
  return JSON.stringify(
    {
      schema: 'sage.shared.api.orch_run_client.governance.v1',
      phase: 'P176',
      methods: [
        'cancelRun',
        'updatePlan',
        'getRun',
        'listSessionRuns',
        'cancelTask',
        'confirmRun',
        'rerunFailed',
        'planItemsFromText',
        'getPlanRevisions',
        'exportPlanMarkdown',
      ],
      sampleSummary: formatOrchRunDetailSummary({
        run_id: 'r1',
        session_id: 's1',
        status: 'running',
        created_at: 1000,
        plan: [],
        tasks: [],
      }),
    },
    null,
    2,
  );
}
