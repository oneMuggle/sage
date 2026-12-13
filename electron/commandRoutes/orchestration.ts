/**
 * Multi-agent orchestration lanes, run lifecycle, steering & board IPC commands.
 */
import type { CommandRoute } from '../commands';

export const orchestrationRoutes: Record<string, CommandRoute> = {
  // orchestration run control
  orchestration_get_run_snapshot: {
    method: 'GET',
    path: (a) => `/api/v1/orch/runs/${encodeURIComponent(String(a.run_id ?? a.runId))}/snapshot`,
  },

  // M1: subagent transcript — GET /orch/runs/{run_id}/tasks/{task_id}/transcript
  // Message-level process records (goal/reasoning/assistant/tool_call/...).
  orchestration_get_task_transcript: {
    method: 'GET',
    path: (a) => {
      const search = new URLSearchParams();
      if (a.after_seq !== undefined) search.set('after_seq', String(a.after_seq));
      if (a.limit !== undefined) search.set('limit', String(a.limit));
      const qs = search.toString();
      return (
        `/api/v1/orch/runs/${encodeURIComponent(String(a.run_id ?? a.runId))}` +
        `/tasks/${encodeURIComponent(String(a.task_id ?? a.taskId))}/transcript` +
        (qs ? `?${qs}` : '')
      );
    },
  },

  // Phase 3: parent agent steering — POST /orch/runs/{run_id}/tasks/{task_id}/steer
  // Appends a context message (constraint/clarification/additional_context/...)
  // that the executor drains at the next boundary. Returns 409 task_state_changed
  // on CAS revision mismatch.
  orchestration_steer_task: {
    method: 'POST',
    path: (a) =>
      `/api/v1/orch/runs/${encodeURIComponent(String(a.run_id ?? a.runId))}/tasks/${encodeURIComponent(String(a.task_id ?? a.taskId))}/steer`,
  },

  // M2.3: 子代理继续对话 —— POST /orch/runs/{run_id}/tasks/{task_id}/followup
  // 复用 followup_of 历史，后台派发新任务；返回新 task_id 供前端切换 transcript。
  orchestration_followup_task: {
    method: 'POST',
    path: (a) =>
      `/api/v1/orch/runs/${encodeURIComponent(String(a.run_id ?? a.runId))}/tasks/${encodeURIComponent(String(a.task_id ?? a.taskId))}/followup`,
    body: (a) => ({ content: a.content }),
  },

  // M2.5: 任务级暂停/恢复 —— 下一迭代边界生效，暂停期间不消耗 token。
  orchestration_pause_task: {
    method: 'POST',
    path: (a) =>
      `/api/v1/orch/runs/${encodeURIComponent(String(a.run_id ?? a.runId))}/tasks/${encodeURIComponent(String(a.task_id ?? a.taskId))}/pause`,
  },
  orchestration_resume_task: {
    method: 'POST',
    path: (a) =>
      `/api/v1/orch/runs/${encodeURIComponent(String(a.run_id ?? a.runId))}/tasks/${encodeURIComponent(String(a.task_id ?? a.taskId))}/resume`,
  },

  // M2.5: run 级暂停/恢复 —— 批量作用于运行中/已暂停任务。
  orchestration_pause_run: {
    method: 'POST',
    path: (a) => `/api/v1/orch/runs/${encodeURIComponent(String(a.run_id ?? a.runId))}/pause`,
  },
  orchestration_resume_run: {
    method: 'POST',
    path: (a) => `/api/v1/orch/runs/${encodeURIComponent(String(a.run_id ?? a.runId))}/resume`,
  },

  // Phase 3: run cancellation control — POST /orch/runs/{run_id}/cancel
  // Broadcasts run.cancel_requested; executor-driven abort belongs to Phase 4.
  orchestration_cancel_run_control: {
    method: 'POST',
    path: (a) => `/api/v1/orch/runs/${encodeURIComponent(String(a.run_id ?? a.runId))}/cancel`,
  },

  // live-events P1: subagent approval mode — POST /orch/runs/{run_id}/approval-mode
  // body {mode: 'ask' | 'auto'}; 404 when the run is not active in-process.
  orchestration_set_approval_mode: {
    method: 'POST',
    path: (a) =>
      `/api/v1/orch/runs/${encodeURIComponent(String(a.run_id ?? a.runId))}/approval-mode`,
    body: (a) => ({ mode: a.mode }),
  },

  // orchestration (Phase 4: multi-agent coordination)
  orchestration_list_lanes: {
    method: 'GET',
    path: (a) => {
      const params = (a?.params as Record<string, unknown>) ?? {};
      const search = new URLSearchParams();
      if (params.status) search.set('status', String(params.status));
      if (params.team_id) search.set('team_id', String(params.team_id));
      if (params.limit) search.set('limit', String(params.limit));
      const qs = search.toString();
      return `/api/v1/orchestration/lanes${qs ? `?${qs}` : ''}`;
    },
  },
  orchestration_get_lane: {
    method: 'GET',
    path: (a) => `/api/v1/orchestration/lanes/${encodeURIComponent(String(a.lane_id))}`,
  },
  orchestration_list_lane_events: {
    method: 'GET',
    path: (a) => `/api/v1/orchestration/lanes/${encodeURIComponent(String(a.lane_id))}/events`,
  },
  orchestration_cancel_lane: {
    method: 'POST',
    path: (a) => `/api/v1/orchestration/lanes/${encodeURIComponent(String(a.lane_id))}/cancel`,
  },
  // A4: 交付包验收决议 —— POST /lanes/{id}/decision {decision, reason?}。
  // body 显式构造（reason 透传后端审计）。
  orchestration_lane_decision: {
    method: 'POST',
    path: (a) => `/api/v1/orchestration/lanes/${encodeURIComponent(String(a.lane_id))}/decision`,
    body: (a) => ({ decision: a.decision, reason: a.reason ?? '' }),
  },
  // M5: planner-driven lane creation. Body {goal, agent?} — args are
  // auto camelToSnake'd by invokeBackend (both keys stay single-segment).
  orchestration_create_lane: {
    method: 'POST',
    path: () => '/api/v1/orchestration/lanes',
  },
  // P2-5: LaneBoard 快照（freshness_summary + view 投影协商）。
  // GET /api/v1/orchestration/board?view=ops_full|ui_minimal
  orchestration_board: {
    method: 'GET',
    path: (a) => {
      const view = a?.view ? `?view=${encodeURIComponent(String(a.view))}` : '';
      return `/api/v1/orchestration/board${view}`;
    },
  },

  // Wave 2 P1-4 (2026-08-14): run 生命周期 —— plan 更新 / run 取消,
  // 对应 backend/api/orch_routes.py 的 /api/v1/orch/runs 端点。
  // Wave 4 (2026-09-06): 历史编排记录功能移除 —— 删除 list_runs / get_run / resume_run。
  orchestration_cancel_run: {
    method: 'POST',
    path: (a) => `/api/v1/orch/runs/${encodeURIComponent(String(a.run_id))}/cancel`,
  },
  // R55 (round55): 单 run 详情 —— 含 RT24/RT26 的 used_tokens/duration_ms/retry_of。
  orchestration_get_run: {
    method: 'GET',
    path: (a) => `/api/v1/orch/runs/${encodeURIComponent(String(a.run_id ?? a.runId))}`,
  },
  // C1 (2026-09-09): 会话编排 run 列表 —— 历史任务板恢复数据源。
  orchestration_list_session_runs: {
    method: 'GET',
    path: (a) =>
      `/api/v1/orch/runs?session_id=${encodeURIComponent(String(a.session_id))}&limit=${encodeURIComponent(String(a.limit ?? 20))}`,
  },
  // M4.2 (2026-11-23): canonical run 目录 —— 跨会话 run + 子任务（统一运行视图）。
  // 路由必须早于 legacy /orch/runs/{run_id}；orch_run_control 在 main.py 中先挂载。
  orchestration_list_run_directory: {
    method: 'GET',
    path: (a) => {
      const search = new URLSearchParams();
      if (a.scope !== undefined) search.set('scope', String(a.scope));
      if (a.limit !== undefined) search.set('limit', String(a.limit));
      const qs = search.toString();
      return `/api/v1/orch/runs/directory${qs ? `?${qs}` : ''}`;
    },
  },
  // B3 (2026-09-09): 单任务跳过 —— POST /orch/runs/{run_id}/tasks/{task_id}/cancel。
  // queued 任务 acquire 后短路 / running 任务软中断，不影响其余子任务。
  orchestration_cancel_run_task: {
    method: 'POST',
    path: (a) =>
      `/api/v1/orch/runs/${encodeURIComponent(String(a.run_id))}/tasks/${encodeURIComponent(String(a.task_id))}/cancel`,
  },
  orchestration_update_plan: {
    method: 'POST',
    path: (a) => `/api/v1/orch/runs/${encodeURIComponent(String(a.run_id))}/plan`,
    // 编排计划卡片 UX (2026-10-26): reasoning 随计划一并落库（修订通道）
    // —— 缺省时后端沿用库里已有值，故只在调用方显式提供时才带该键。
    body: (a) =>
      a.reasoning === undefined ? { plan: a.plan } : { plan: a.plan, reasoning: a.reasoning },
  },
  // M8（2026-12-04）：计划修订历史 —— GET /orch/runs/{run_id}/plan/revisions。
  orchestration_get_plan_revisions: {
    method: 'GET',
    path: (a) =>
      `/api/v1/orch/runs/${encodeURIComponent(String(a.run_id ?? a.runId))}/plan/revisions`,
  },
  // M8（2026-12-04）：计划 markdown 导出 —— POST /orch/runs/{run_id}/plan/markdown。
  orchestration_export_plan_markdown: {
    method: 'POST',
    path: (a) =>
      `/api/v1/orch/runs/${encodeURIComponent(String(a.run_id ?? a.runId))}/plan/markdown`,
  },
  // Fix #3 (2026-09-06): 用户确认编排计划 → 唤醒 producer 开始执行。
  orchestration_confirm_run: {
    method: 'POST',
    path: (a) => `/api/v1/orch/runs/${encodeURIComponent(String(a.run_id))}/confirm`,
  },
  // Phase 3 (2026-10-28): 步骤确认 —— 用户在 StepConfirmDialog 选择
  // continue/skip/abort，dispatcher 据此推进或中止当前 run。
  // body {task_id, action}；409 无 pending 确认；404 run 未激活。
  orchestration_step_confirm: {
    method: 'POST',
    path: (a) =>
      `/api/v1/orch/runs/${encodeURIComponent(String(a.run_id ?? a.runId))}/step-confirm`,
    body: (a) => ({ task_id: a.task_id, action: a.action }),
  },
  // RV2 (round8): 只重跑失败任务 —— 返回 {session_id, goal, plan_override}，
  // 前端经 chatStream planOverride 通道重发。
  orchestration_rerun_failed: {
    method: 'POST',
    path: (a) => `/api/v1/orch/runs/${encodeURIComponent(String(a.run_id))}/rerun-failed`,
  },
  // Round 2 (2026-09-19): 计划模式 × 编排打通 —— 已批准计划文本 → 结构化
  // 任务项（plan_override 形状）。503/502 语义见后端 orch_routes.plan_items。
  orchestration_plan_items: {
    method: 'POST',
    path: () => '/api/v1/orch/plan-items',
    // current_plan 非空 → 后端走修订 prompt（只改用户提到的任务，
    // 其余原样保留）；缺省 → 首次拆解语义不变。
    body: (a) =>
      a.current_plan === undefined
        ? { text: a.text }
        : { text: a.text, current_plan: a.current_plan },
  },
};
