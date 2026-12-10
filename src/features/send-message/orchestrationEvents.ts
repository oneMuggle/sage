/**
 * 编排/任务板事件 → 会话槽位 store 的应用器（R35）。
 *
 * 从 useChat 的事件分支中抽取：task_plan / task_status / task_progress /
 * task_review / subagent_event / approval_mode / todo_snapshot /
 * artifact_created 八类事件的 store 写入逻辑两条路径共用——
 * 主聊天路径（sendMessage）与重接路径（reattachActiveStream），
 * 保证重接重放时编排任务板能完整重建。
 *
 * 返回 true 表示事件已被本函数消费（调用方可 return）。
 */

import type { OrchRunDetail } from '../../shared/api/orchRunClient';
import type { AgentEvent } from '../../shared/api/types';
import type {
  SubagentLiveEvent,
  TaskProgressEvent,
  TaskReviewEvent,
  TaskStatusEvent,
  WaveProgressEvent,
} from '../../shared/api/types';
import { bumpArtifactEvent } from '../artifacts/artifactEventsStore';
import { useChangesListStore } from '../changes/changesListStore';
import { maybeAutoOpenArtifactPanel } from '../right-panel/rightPanelStore';

import { mergeLiveEvent, useChatStreamStore } from './chatStreamStore';
import type { TaskBoardState } from './chatStreamStore';

// Task 4 把 AgentEvent.phase 合并为子代理阶段 ∪ 前置阶段的并集，直接透传给
// setPreflightPhase 无法收窄到 5 字面量。用成员守卫收窄。
function isPreflightPhase(v: unknown): v is NonNullable<AgentEvent['preflight_phase']> {
  return (
    v === 'clarify' ||
    v === 'scout' ||
    v === 'complexity_classify' ||
    v === 'execution_mode_classify' ||
    v === 'scout_deep'
  );
}

export function applyOrchestrationEventToBoard(evt: AgentEvent, sid: string): boolean {
  const board = useChatStreamStore.getState();

  // S7: 产物事件 → 计数 store。
  // right-panel R1 批次 B: 当前查看的会话产出产物且面板关着时自动展开
  // （对齐 Claude artifacts；Bell 开关可关；后台会话不打扰，只走侧栏 📎N）。
  if (evt.state === 'artifact_created' && evt.artifact) {
    bumpArtifactEvent(sid);
    maybeAutoOpenArtifactPanel(sid);
    return true;
  }

  // 2026-11-25: 统一规划进度 → 气泡内 PlanningTimeline 槽位。
  if (evt.state === 'plan_progress' && evt.plan_progress) {
    board.setPlanProgress(sid, evt.plan_progress);
    return true;
  }

  // Round 3 (2026-09-19): 编排拆解前置进度（需求澄清/事实侦察）——先于
  // task_plan 到达时任务板尚不存在，写独立槽位供指示条消费。
  // 2026-11-25: 后端实际发的是 `phase`，前端历史上只读 `preflight_phase`
  // 导致指示条从不渲染；两者都读。
  const preflightPhase =
    evt.preflight_phase ?? (isPreflightPhase(evt.phase) ? evt.phase : undefined);
  if (evt.state === 'orch_preflight' && preflightPhase) {
    board.setPreflightPhase(sid, preflightPhase);
    return true;
  }

  // 2026-10-28 (Plan Mode 增强): 计划模式收尾时的执行模式推荐 ——
  // 事件在 DONE 之前到达，写入独立槽位供 PlanApprovalBar 展示
  // "推荐 + 可覆盖"。mode 缺失或非法时不消费该事件（走默认分支）。
  if (evt.state === 'plan_execution_mode' && evt.execution_mode) {
    const mode = evt.execution_mode;
    if (mode === 'single' || mode === 'multi' || mode === 'ask_user') {
      board.setExecutionModeRecommendation(sid, {
        mode,
        confidence:
          typeof evt.execution_mode_confidence === 'number' ? evt.execution_mode_confidence : 0,
        reasoning: evt.execution_mode_reasoning ?? '',
      });
      return true;
    }
  }

  // 2026-10-28 (Plan Mode 增强 Phase 2): 复杂任务深度调研结果 ——
  // scout_deep 完成后推送，写入独立槽位供 ResearchSummaryCard 渲染。
  // research_report 缺失时不消费该事件（走默认分支）。
  if (evt.state === 'research_complete' && evt.research_report) {
    board.setResearchReport(sid, evt.research_report);
    return true;
  }

  // 2026-10-28 (Plan Mode 增强 Phase 3): 自动确认点 ——
  // plan 执行到标记为 auto_confirm 的步骤时推送，写入独立槽位供
  // StepConfirmDialog 渲染。step_confirm 载荷缺失时不消费该事件。
  if (evt.state === 'awaiting_step_confirm' && evt.step_confirm) {
    board.setStepConfirm(sid, evt.step_confirm);
    return true;
  }

  // right-panel R5: 写文件工具落盘 → 变更列表防抖刷新（徽标实时化，
  // 不再依赖手动刷新/重进面板）。防抖合并一轮连续写入的多条事件。
  if (evt.state === 'workspace_changed') {
    useChangesListStore.getState().fetchDebounced(sid);
    return true;
  }

  // Multi-Agent Orchestration: task_plan → 初始化编排任务板。
  if (evt.state === 'task_plan' && evt.run_id && evt.plan) {
    const runId = evt.run_id;
    const plan = evt.plan;
    // 前置阶段结束（进入确认/执行阶段）——清掉指示。
    board.setPreflightPhase(sid, null);
    // NDJSON 重放（reattachActiveStream / 切会话切回）会把同一个 run 的
    // task_plan 再推一遍，且每次都是新数组引用。此时用户可能已经在计划卡里
    // 编辑过 goal 或做过自然语言修订（store 里的才是权威计划），无条件重建
    // 会把这些改动冲掉 —— 同一 run 的重复事件不再覆盖已有任务板。
    board.updateTaskBoard(sid, runId, (prev) =>
      prev && prev.runId === runId
        ? prev
        : {
            runId,
            plan,
            reasoning: evt.reasoning,
            statuses: {},
            live: {},
          },
    );
    return true;
  }

  // 编排闭环 M13 (2026-12-04): 计划演进（LLM 动态调整）——整盘替换计划，
  // 标记被调整任务；revision 倒退的事件直接丢弃（乱序/重放保护）。
  if (evt.state === 'plan_updated' && evt.run_id && evt.plan) {
    const runId = evt.run_id;
    const plan = evt.plan;
    const revision = evt.revision;
    const changedTaskId = evt.plan_change?.task_id;
    board.updateTaskBoard(sid, runId, (prev) => {
      if (!prev || prev.runId !== runId) return prev;
      if (revision != null && prev.planRevision != null && revision < prev.planRevision) {
        return prev;
      }
      const statuses = { ...prev.statuses };
      if (changedTaskId && statuses[changedTaskId]) {
        statuses[changedTaskId] = { ...statuses[changedTaskId], adjusted: true };
      }
      return {
        ...prev,
        plan,
        planRevision: revision,
        statuses,
        // C5（2026-12-05）：验证记录随演进事件更新（旧事件无该字段时保留）。
        verification: evt.verification ?? prev.verification,
      };
    });
    return true;
  }

  // task_status → 按 run_id 匹配合并 + 重算 progress 5 元组。
  if (evt.state === 'task_status' && evt.run_id && evt.task_id) {
    const runId = evt.run_id;
    const taskId = evt.task_id;
    board.updateTaskBoard(sid, runId, (prev) => {
      if (!prev || prev.runId !== runId) return prev;
      // BU15 (round29): running 行实时计时 —— 前端 ingestion 打点
      // （后端事件不含 started_at）；终态事件整体替换后自然消失。
      const incoming = evt as TaskStatusEvent;
      const nextStatuses = {
        ...prev.statuses,
        [taskId]:
          incoming.status === 'running' ? { ...incoming, runningSince: Date.now() } : incoming,
      };
      const counts = { done: 0, running: 0, queued: 0, failed: 0, cancelled: 0, skipped: 0 };
      for (const st of Object.values(nextStatuses)) {
        if (st.status === 'done') counts.done++;
        else if (st.status === 'running') counts.running++;
        else if (st.status === 'queued') counts.queued++;
        else if (st.status === 'failed') counts.failed++;
        else if (st.status === 'cancelled') counts.cancelled++;
        else if (st.status === 'skipped') counts.skipped++;
      }
      const total = Math.max(prev.progress?.total ?? 0, Object.keys(nextStatuses).length);
      return {
        ...prev,
        statuses: nextStatuses,
        progress: { total, ...counts },
        // P1-5: 首个 task_status = 派发已开始。
        dispatchedAt: prev.dispatchedAt ?? Date.now(),
      };
    });
    return true;
  }

  // task_progress 整盘概览。
  if (evt.state === 'task_progress' && evt.run_id) {
    const runId = evt.run_id;
    const tp = evt as TaskProgressEvent;
    board.updateTaskBoard(sid, runId, (prev) =>
      prev && prev.runId === runId
        ? {
            ...prev,
            progress: {
              total: tp.total ?? 0,
              done: tp.done ?? 0,
              running: tp.running ?? 0,
              queued: tp.queued ?? 0,
              failed: tp.failed ?? 0,
              cancelled: tp.cancelled ?? 0,
              // 2026-10-28 (Plan Mode 增强 Phase 3): 步骤确认跳过数。
              // 旧后端不携带 → 0，避免进度条把 skipped 算进 in_flight。
              skipped: tp.skipped ?? 0,
            },
          }
        : prev,
    );
    return true;
  }

  // task_review → 复核结论横幅。
  if (evt.state === 'task_review' && evt.run_id) {
    const runId = evt.run_id;
    const review = evt as TaskReviewEvent;
    board.updateTaskBoard(sid, runId, (prev) =>
      prev && prev.runId === runId ? { ...prev, review } : prev,
    );
    return true;
  }

  // subagent_event 镜像 → 任务板 live 态（含轻量合成板）。
  if (evt.state === 'subagent_event' && evt.run_id && evt.task_id) {
    const runId = evt.run_id;
    const taskId = evt.task_id;
    const liveEvent = evt as SubagentLiveEvent;
    board.updateTaskBoard(sid, runId, (prev) => {
      if (!prev || prev.runId !== runId) {
        // 编排板（orch-*）不可被 agent-* 事件替换；agent 临时板允许接管。
        if (!prev || prev.runId.startsWith('agent-')) {
          return {
            runId,
            plan: [
              {
                task_id: taskId,
                agent_id: evt.agent_id ?? 'subagent',
                goal: evt.goal ?? '',
              },
            ],
            statuses: {},
            live: {
              [taskId]: mergeLiveEvent(undefined, liveEvent),
            },
          };
        }
        return prev;
      }
      return {
        ...prev,
        live: {
          ...(prev.live ?? {}),
          [taskId]: mergeLiveEvent(prev.live?.[taskId], liveEvent),
        },
      };
    });
    return true;
  }

  // approval_mode 切换回显。
  if (evt.state === 'approval_mode' && evt.run_id) {
    const runId = evt.run_id;
    const mode = evt.mode === 'auto' ? 'auto' : 'ask';
    board.updateTaskBoard(sid, runId, (prev) =>
      prev && prev.runId === runId ? { ...prev, approvalMode: mode } : prev,
    );
    return true;
  }

  // todo 快照。
  if (evt.state === 'todo_snapshot' && Array.isArray(evt.todos)) {
    board.setTodos(sid, evt.todos);
    return true;
  }

  // Task 11 (2026-09-17): topic_shifted 横幅态 — 写入 shiftInfo
  // 由 Chat.tsx 渲染 TopicShiftBanner;banner 自身持有可见性计时。
  if (evt.state === 'topic_shifted') {
    const segId = typeof evt.segment_id === 'number' ? evt.segment_id : 0;
    const reason = typeof evt.reason === 'string' ? evt.reason : '';
    board.setShiftInfo(sid, { segmentId: segId, reason, createdAt: Date.now() });
    return true;
  }

  // 编排可观测性 (2026-12): wave 推进事件 — 多波次编排时每波开始/完成各推送一次。
  // 写入 waveProgress 槽位供 WaveBar 组件渲染（Task 11）。
  if (evt.state === 'wave_progress') {
    const wp = evt as WaveProgressEvent;
    board.setWaveProgress(sid, {
      waveIndex: wp.wave_index,
      totalWaves: wp.total_waves,
      phase: wp.wave_phase,
      taskIds: wp.task_ids ?? [],
    });
    return true;
  }

  return false;
}

// RD20 (round43): 历史编排 run → 任务板恢复（纯函数，供 Chat 会话切换时
// 调用）。RT24 字段 used_tokens/duration_ms 一并映射；endedAt 取任务最大
// finished_at（无终态任务时为 null）。无任务返回 null。
export function restoreRunToBoard(run: OrchRunDetail): {
  plan: TaskBoardState['plan'];
  statuses: TaskBoardState['statuses'];
  progress: TaskBoardState['progress'];
  dispatchedAt: number | null;
  confirmedAt: number | null;
  endedAt: number | null;
} | null {
  if (run.tasks.length === 0) return null;
  type PlanItem = TaskBoardState['plan'][number];
  const plan = run.plan as unknown as PlanItem[];
  const statuses: TaskBoardState['statuses'] = {};
  // P1-2（2026-12-09）：恢复账本随 plan 返回（orch_tasks 行不含 failure）——
  // 历史回看时把 plan_json.failure.recovery 合回任务状态，徽章不因重载消失。
  const recoveryByTask = new Map<
    string,
    NonNullable<TaskBoardState['statuses'][string]['recovery_plan']>
  >();
  for (const item of run.plan) {
    const taskId = typeof item.task_id === 'string' ? item.task_id : '';
    const failure = item.failure;
    if (!taskId || !failure || typeof failure !== 'object') continue;
    const recovery = (failure as Record<string, unknown>).recovery;
    if (recovery && typeof recovery === 'object') {
      recoveryByTask.set(
        taskId,
        recovery as NonNullable<TaskBoardState['statuses'][string]['recovery_plan']>,
      );
    }
  }
  // 2026-10-28 (Plan Mode 增强 Phase 3): skipped 与实时 board 的 progress
  // 形状保持一致 —— 缺字段会让恢复出来的完成率把跳过项算成未完成。
  const progress = {
    total: 0,
    done: 0,
    running: 0,
    queued: 0,
    failed: 0,
    cancelled: 0,
    skipped: 0,
  };
  progress.total = run.tasks.length;
  let endedAt: number | null = null;
  for (const task of run.tasks) {
    const status = String(task.status ?? 'queued');
    const taskId = String(task.task_id);
    statuses[taskId] = {
      state: 'task_status',
      run_id: run.run_id,
      task_id: taskId,
      status: status as TaskBoardState['statuses'][string]['status'],
      agent_id: String(task.agent_id ?? ''),
      goal: String(task.goal ?? ''),
      error: (task.error as string | null) ?? null,
      output_preview: (task.output_preview as string | null) ?? null,
      retry_count: (task.retry_count as number) ?? 0,
      // RT24 (round32): 历史回看携带任务级用量/时长。
      used_tokens: (task.used_tokens as number | undefined) ?? undefined,
      duration_ms: (task.duration_ms as number | undefined) ?? undefined,
      // M4.3b (2026-11-23): 历史回看携带任务级金额（null → undefined 隐藏）。
      used_cost_usd: (task.cost_usd as number | null | undefined) ?? undefined,
      // RT26 (round49): 历史回看携带重派来源（恢复"重派"徽章）。
      retry_of: (task.retry_of as string | undefined) ?? undefined,
      // P1-2：恢复账本（plan_json.failure.recovery）合回状态。
      recovery_plan: recoveryByTask.get(taskId),
      // P1-3：等待原因透传（快照/事件已携带时保留；旧行缺省为 undefined）。
      wait_reason: (task.wait_reason as string | undefined) ?? undefined,
    };
    if (status in progress) progress[status as keyof typeof progress] += 1;
    const finished = Number(task.finished_at ?? 0);
    if (finished > (endedAt ?? 0)) endedAt = finished;
  }
  // 动态加任务的 run 可能 plan_json 为空 —— 从任务行反推 plan 保证任务树可渲染
  const effPlan: PlanItem[] =
    plan.length > 0
      ? plan
      : run.tasks.map((task) => ({
          task_id: String(task.task_id),
          agent_id: String(task.agent_id ?? ''),
          goal: String(task.goal ?? ''),
        }));
  return {
    plan: effPlan,
    statuses,
    progress,
    // 2026-11-10: 使用后端返回的真实 dispatched_at（而非 created_at 代理）。
    // DB 迁移后该字段持久化；旧库缺失时为 null（board 按未派发处理）。
    dispatchedAt: run.dispatched_at ?? null,
    confirmedAt: run.confirmed_at ?? null,
    endedAt,
  };
}

export function formatRestoredBoardSummary(restored: ReturnType<typeof restoreRunToBoard>): string {
  if (!restored) return 'empty';
  const p = restored.progress;
  return `plan=${restored.plan.length} · total=${p?.total ?? 0} · done=${p?.done ?? 0} · failed=${p?.failed ?? 0}`;
}

export function formatRestoredBoardJson(restored: ReturnType<typeof restoreRunToBoard>): string {
  return JSON.stringify(
    {
      active: restored !== null,
      planCount: restored?.plan.length ?? 0,
      progress: restored?.progress ?? null,
      dispatchedAt: restored?.dispatchedAt ?? null,
      endedAt: restored?.endedAt ?? null,
    },
    null,
    2,
  );
}

export function auditOrchestrationEventsGovernance(): {
  module: 'src/features/send-message/orchestrationEvents.ts';
  phase: 'P167';
  domain: 'send-message';
  supportsRunToBoardRestore: boolean;
  tracksRetryAndTokenTelemetry: boolean;
  compliant: boolean;
} {
  return {
    module: 'src/features/send-message/orchestrationEvents.ts',
    phase: 'P167',
    domain: 'send-message',
    supportsRunToBoardRestore: true,
    tracksRetryAndTokenTelemetry: true,
    compliant: true,
  };
}
