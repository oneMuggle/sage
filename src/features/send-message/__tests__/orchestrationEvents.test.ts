/**
 * orchestrationEvents — 编排/任务板事件应用器单测（R35）
 *
 * 验证 applyOrchestrationEventToBoard 把事件正确写入 chatStreamStore
 * 会话槽位：任务板建立/合并/进度聚合/复核/live 合成/approval_mode/
 * todo 快照/产物计数，以及跨 run 防串扰。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { OrchRunDetail } from '../../../shared/api/orchRunClient';
import type { AgentEvent } from '../../../shared/api/types';
import { useStore } from '../../../shared/lib/store';
import { useChangesListStore } from '../../changes/changesListStore';
import { useRightPanelStore } from '../../right-panel/rightPanelStore';
import { selectSessionSlots, useChatStreamStore } from '../chatStreamStore';
import { applyOrchestrationEventToBoard, restoreRunToBoard } from '../orchestrationEvents';

const SID = 'sess-r35';

const evt = (patch: Partial<AgentEvent>): AgentEvent =>
  ({
    state: 'task_plan',
    iteration: 0,
    session_id: SID,
    ...patch,
  }) as AgentEvent;

function slots() {
  return selectSessionSlots(useChatStreamStore.getState(), SID);
}

beforeEach(() => {
  useChatStreamStore.getState().clearStream(SID, 'nonexistent');
  useChatStreamStore.setState((prev) => {
    const streams = { ...prev } as Record<string, unknown>;
    // 直接清空该会话相关槽位（store 结构为 map）
    for (const k of Object.keys(streams)) {
      if (k.startsWith(SID)) delete streams[k];
    }
    return streams;
  });
});

describe('applyOrchestrationEventToBoard — R35', () => {
  it('task_plan 建立任务板', () => {
    const handled = applyOrchestrationEventToBoard(
      evt({
        state: 'task_plan',
        run_id: 'orch-1',
        plan: [{ task_id: 't1', agent_id: 'researcher', goal: 'G' }],
      }),
      SID,
    );
    expect(handled).toBe(true);
    const board = slots().taskBoard;
    expect(board?.runId).toBe('orch-1');
    expect(board?.plan).toHaveLength(1);
  });

  // 编排 UX 修复 (2026-10-26): NDJSON 重放对同一 run 的 task_plan 不再覆盖
  // 已有任务板 —— 用户在计划卡里的 goal 编辑或自然语言修订已经写回 store，
  // 重放的事件携带的是原始 plan（新数组引用但内容没变），无条件重建会把用户
  // 改动静默冲掉。不同 run 的 task_plan 仍正常替换（取消后开新 run 的场景）。
  it('task_plan 同 run 重放不覆盖已有任务板（用户编辑存活）', () => {
    const originalPlan = [{ task_id: 't1', agent_id: 'researcher', goal: '原始目标' }];
    applyOrchestrationEventToBoard(
      evt({ state: 'task_plan', run_id: 'orch-1', plan: originalPlan }),
      SID,
    );
    // 用户编辑：改 store 里的 plan —— 模拟 PlanCard 修订结果回写
    useChatStreamStore
      .getState()
      .updateTaskBoard(SID, 'orch-1', (prev) =>
        prev ? { ...prev, plan: [{ ...prev.plan[0], goal: '用户改过的目标' }] } : prev,
      );
    // 重放：同一 run 的新 task_plan（renderer reload / 切会话切回会触发）
    const replayedPlan = [{ task_id: 't1', agent_id: 'researcher', goal: '原始目标' }];
    expect(replayedPlan).not.toBe(slots().taskBoard!.plan); // 引用不同，模拟重放
    applyOrchestrationEventToBoard(
      evt({ state: 'task_plan', run_id: 'orch-1', plan: replayedPlan }),
      SID,
    );
    expect(slots().taskBoard!.plan[0].goal).toBe('用户改过的目标');
  });

  it('task_plan 不同 run 仍替换旧任务板', () => {
    applyOrchestrationEventToBoard(
      evt({
        state: 'task_plan',
        run_id: 'orch-1',
        plan: [{ task_id: 't1', agent_id: 'r', goal: 'GA' }],
      }),
      SID,
    );
    applyOrchestrationEventToBoard(
      evt({
        state: 'task_plan',
        run_id: 'orch-NEW',
        plan: [{ task_id: 't2', agent_id: 'r', goal: 'GB' }],
      }),
      SID,
    );
    const board = slots().taskBoard!;
    expect(board.runId).toBe('orch-NEW');
    expect(board.plan[0].goal).toBe('GB');
  });

  it('task_status 合并状态并聚合进度', () => {
    applyOrchestrationEventToBoard(
      evt({
        state: 'task_plan',
        run_id: 'orch-2',
        plan: [
          { task_id: 'a', agent_id: 'r', goal: 'GA' },
          { task_id: 'b', agent_id: 'r', goal: 'GB' },
        ],
      }),
      SID,
    );
    applyOrchestrationEventToBoard(
      evt({ state: 'task_status', run_id: 'orch-2', task_id: 'a', status: 'done' }),
      SID,
    );
    const board = slots().taskBoard!;
    expect(board.statuses['a']?.status).toBe('done');
    // total 聚合自 status 键数(与全路径口径一致), 而非 plan 长度
    expect(board.progress?.total).toBe(1);
    expect(board.progress?.done).toBe(1);
  });

  it('跨 run 的 task_status 不串扰', () => {
    applyOrchestrationEventToBoard(
      evt({
        state: 'task_plan',
        run_id: 'orch-3',
        plan: [{ task_id: 'x', agent_id: 'r', goal: 'GX' }],
      }),
      SID,
    );
    applyOrchestrationEventToBoard(
      evt({ state: 'task_status', run_id: 'orch-OTHER', task_id: 'x', status: 'done' }),
      SID,
    );
    const board = slots().taskBoard!;
    expect(board.statuses['x']).toBeUndefined();
  });

  it('task_progress 覆盖 5 元组', () => {
    applyOrchestrationEventToBoard(
      evt({
        state: 'task_plan',
        run_id: 'orch-4',
        plan: [{ task_id: 'x', agent_id: 'r', goal: 'GX' }],
      }),
      SID,
    );
    applyOrchestrationEventToBoard(
      evt({
        state: 'task_progress',
        run_id: 'orch-4',
        total: 3,
        done: 1,
        running: 1,
        queued: 1,
        failed: 0,
        cancelled: 0,
      }),
      SID,
    );
    expect(slots().taskBoard?.progress).toEqual({
      total: 3,
      done: 1,
      running: 1,
      queued: 1,
      failed: 0,
      cancelled: 0,
      // Phase 3 (2026-10-28): 进度 6 元组新增 skipped。
      skipped: 0,
    });
  });

  it('subagent_event 合成轻量 agent 临时板', () => {
    const sid = 'sess-subagent'; // 独立会话避免前置用例的编排板泄漏
    applyOrchestrationEventToBoard(
      evt({
        state: 'subagent_event',
        run_id: 'agent-tmp1',
        task_id: 't1',
        agent_id: 'subagent',
        goal: '调研',
        phase: 'tool_call',
      }),
      sid,
    );
    const board = selectSessionSlots(useChatStreamStore.getState(), sid).taskBoard!;
    expect(board.runId).toBe('agent-tmp1');
    expect(board.plan?.[0]?.goal).toBe('调研');
    expect(board.live?.['t1']).toBeDefined();
  });

  it('approval_mode / todo_snapshot / artifact_created 被消费', () => {
    expect(
      applyOrchestrationEventToBoard(
        evt({ state: 'approval_mode', run_id: 'r1', mode: 'auto' }),
        SID,
      ),
    ).toBe(true);
    expect(applyOrchestrationEventToBoard(evt({ state: 'todo_snapshot', todos: [] }), SID)).toBe(
      true,
    );
    expect(
      applyOrchestrationEventToBoard(
        evt({
          state: 'artifact_created',
          artifact: { id: 'a', path: '/p', name: 'n', kind: 'file', size: 1, created_at: 1 },
        }),
        SID,
      ),
    ).toBe(true);
  });

  it('非编排事件返回 false（交还调用方处理）', () => {
    expect(applyOrchestrationEventToBoard(evt({ state: 'content_delta', content: 'x' }), SID)).toBe(
      false,
    );
    expect(applyOrchestrationEventToBoard(evt({ state: 'done', content: 'x' }), SID)).toBe(false);
  });

  // right-panel R1 批次 B: artifact_created → 自动唤起守卫接线。
  it('artifact_created 当前会话且面板关 → 自动展开到产物 Tab', () => {
    useStore.setState({ currentSessionId: SID });
    useRightPanelStore.setState({ open: false, tab: 'progress' });
    applyOrchestrationEventToBoard(
      evt({
        state: 'artifact_created',
        artifact: { id: 'a', path: '/p', name: 'n', kind: 'file', size: 1, created_at: 1 },
      }),
      SID,
    );
    const s = useRightPanelStore.getState();
    expect(s.open).toBe(true);
    expect(s.tab).toBe('artifacts');
  });

  it('artifact_created 后台会话 → 不自动展开', () => {
    useStore.setState({ currentSessionId: 'sess-viewing-other' });
    useRightPanelStore.setState({ open: false, tab: 'progress' });
    applyOrchestrationEventToBoard(
      evt({
        state: 'artifact_created',
        artifact: { id: 'a', path: '/p', name: 'n', kind: 'file', size: 1, created_at: 1 },
      }),
      SID,
    );
    expect(useRightPanelStore.getState().open).toBe(false);
  });
});

// ============================================================================
// right-panel R5: workspace_changed → 变更列表防抖刷新
// ============================================================================

describe('orchestrationEvents — workspace_changed 防抖刷新 (right-panel R5)', () => {
  it('事件被消费,防抖窗口内多条合并为一次 fetch', () => {
    vi.useFakeTimers();
    try {
      const fetchMock = vi
        .spyOn(useChangesListStore.getState(), 'fetch')
        .mockImplementation(() => Promise.resolve());

      const handled = applyOrchestrationEventToBoard(
        evt({ state: 'workspace_changed', change: { path: 'src/app.ts', kind: 'write' } }),
        SID,
      );
      expect(handled).toBe(true);

      // 一轮写入连续到达 3 条事件（write_file + edit_file + patch）
      applyOrchestrationEventToBoard(evt({ state: 'workspace_changed' }), SID);
      applyOrchestrationEventToBoard(evt({ state: 'workspace_changed' }), SID);

      // 防抖窗口内不拉取
      vi.advanceTimersByTime(799);
      expect(fetchMock).not.toHaveBeenCalled();

      // 窗口尾沿合并为一次
      vi.advanceTimersByTime(2);
      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect(fetchMock).toHaveBeenCalledWith(SID);
    } finally {
      vi.useRealTimers();
      vi.restoreAllMocks();
    }
  });
});

// ============================================================================
// BU15 (round29): running 状态前端打点 runningSince
// ============================================================================

describe('orchestrationEvents — running 实时计时打点 (BU15)', () => {
  it('running 事件打 runningSince，终态事件替换后消失', () => {
    applyOrchestrationEventToBoard(
      evt({
        state: 'task_plan',
        run_id: 'orch-bu15',
        plan: [{ task_id: 'a', agent_id: 'r', goal: 'GA' }],
      }),
      SID,
    );
    const before = Date.now();
    applyOrchestrationEventToBoard(
      evt({
        state: 'task_status',
        run_id: 'orch-bu15',
        task_id: 'a',
        status: 'running',
        agent_id: 'r',
        goal: 'GA',
      }),
      SID,
    );
    const running = slots().taskBoard?.statuses.a;
    expect(running?.status).toBe('running');
    expect(running?.runningSince).toBeGreaterThanOrEqual(before);
    expect(running?.runningSince).toBeLessThanOrEqual(Date.now());

    applyOrchestrationEventToBoard(
      evt({
        state: 'task_status',
        run_id: 'orch-bu15',
        task_id: 'a',
        status: 'done',
        agent_id: 'r',
        goal: 'GA',
        output_preview: 'ok',
      }),
      SID,
    );
    const done = slots().taskBoard?.statuses.a;
    expect(done?.status).toBe('done');
    expect(done?.runningSince).toBeUndefined();
  });
});

// ============================================================================
// Round 3 (2026-09-19): 编排拆解前置阶段指示（orch_preflight）
// ============================================================================

describe('applyOrchestrationEventToBoard — orch_preflight (Round 3)', () => {
  it('orch_preflight 写入前置阶段槽位并消费事件', () => {
    useChatStreamStore.getState().setPreflightPhase(SID, null);
    const handled = applyOrchestrationEventToBoard(
      evt({ state: 'orch_preflight', preflight_phase: 'clarify' }),
      SID,
    );
    expect(handled).toBe(true);
    expect(slots().preflightPhase).toBe('clarify');
  });

  it('scout 阶段覆盖 clarify', () => {
    useChatStreamStore.getState().setPreflightPhase(SID, 'clarify');
    applyOrchestrationEventToBoard(evt({ state: 'orch_preflight', preflight_phase: 'scout' }), SID);
    expect(slots().preflightPhase).toBe('scout');
  });

  it('task_plan 到达即清空前置阶段（进入确认/执行阶段）', () => {
    useChatStreamStore.getState().setPreflightPhase(SID, 'scout');
    applyOrchestrationEventToBoard(
      evt({
        state: 'task_plan',
        run_id: 'orch-pf',
        plan: [{ task_id: 't1', agent_id: 'researcher', goal: 'G' }],
      }),
      SID,
    );
    expect(slots().preflightPhase).toBeNull();
    expect(slots().taskBoard?.runId).toBe('orch-pf');
  });

  it('无 phase 载荷的 orch_preflight 不消费（防御畸形事件）', () => {
    useChatStreamStore.getState().setPreflightPhase(SID, null);
    const handled = applyOrchestrationEventToBoard(evt({ state: 'orch_preflight' }), SID);
    expect(handled).toBe(false);
    expect(slots().preflightPhase).toBeNull();
  });
});

// ============================================================================
// 2026-10-28 (Plan Mode 增强): plan_execution_mode → 执行模式推荐槽位
// ============================================================================

describe('applyOrchestrationEventToBoard — plan_execution_mode', () => {
  // 既有 beforeEach 不清 executionModeRecommendation（新槽位）—— 每个测试前显式重置。
  beforeEach(() => {
    useChatStreamStore.getState().setExecutionModeRecommendation(SID, null);
  });

  it('合法 mode=single → 写入 store 并返回 true', () => {
    const handled = applyOrchestrationEventToBoard(
      evt({
        state: 'plan_execution_mode',
        execution_mode: 'single',
        execution_mode_confidence: 0.85,
        execution_mode_reasoning: '步骤少，串行即可',
      }),
      SID,
    );
    expect(handled).toBe(true);
    expect(slots().executionModeRecommendation).toEqual({
      mode: 'single',
      confidence: 0.85,
      reasoning: '步骤少，串行即可',
    });
  });

  it('合法 mode=ask_user → 写入 store（PlanApprovalBar 展示选择对话框）', () => {
    applyOrchestrationEventToBoard(
      evt({
        state: 'plan_execution_mode',
        execution_mode: 'ask_user',
        execution_mode_confidence: 0.3,
        execution_mode_reasoning: '无法判断',
      }),
      SID,
    );
    expect(slots().executionModeRecommendation?.mode).toBe('ask_user');
    expect(slots().executionModeRecommendation?.confidence).toBe(0.3);
  });

  it('非法 mode → 不消费（return false），store 不变', () => {
    const handled = applyOrchestrationEventToBoard(
      evt({ state: 'plan_execution_mode', execution_mode: 'bogus' as never }),
      SID,
    );
    expect(handled).toBe(false);
    expect(slots().executionModeRecommendation).toBeNull();
  });

  it('缺 execution_mode → 不消费', () => {
    const handled = applyOrchestrationEventToBoard(evt({ state: 'plan_execution_mode' }), SID);
    expect(handled).toBe(false);
  });

  it('confidence 缺失 → 降级 0', () => {
    applyOrchestrationEventToBoard(
      evt({ state: 'plan_execution_mode', execution_mode: 'single' }),
      SID,
    );
    expect(slots().executionModeRecommendation?.confidence).toBe(0);
  });

  it('reasoning 缺失 → 降级空字符串', () => {
    applyOrchestrationEventToBoard(
      evt({
        state: 'plan_execution_mode',
        execution_mode: 'single',
        execution_mode_confidence: 0.5,
      }),
      SID,
    );
    expect(slots().executionModeRecommendation?.reasoning).toBe('');
  });
});

// ============================================================================
// 2026-10-28 (Plan Mode 增强 Phase 3): awaiting_step_confirm → 步骤确认槽位
// ============================================================================

describe('applyOrchestrationEventToBoard — awaiting_step_confirm (Phase 3)', () => {
  beforeEach(() => {
    useChatStreamStore.getState().setStepConfirm(SID, null);
  });

  it('合法事件 → 写入 stepConfirm 槽位并返回 true', () => {
    const stepConfirmData = {
      goal: '删除临时文件',
      stepId: 'step-42',
      impact: '将删除 3 个文件',
      categories: ['file_delete'],
      previousOutput: '已找到 3 个临时文件',
      nextStepPreview: '接下来将提交更改',
    };
    const handled = applyOrchestrationEventToBoard(
      evt({
        state: 'awaiting_step_confirm',
        step_confirm: stepConfirmData,
      }),
      SID,
    );
    expect(handled).toBe(true);
    expect(slots().stepConfirm).toEqual(stepConfirmData);
  });

  it('缺 step_confirm 载荷 → 不消费（return false）', () => {
    const handled = applyOrchestrationEventToBoard(evt({ state: 'awaiting_step_confirm' }), SID);
    expect(handled).toBe(false);
    expect(slots().stepConfirm).toBeNull();
  });

  it('最小载荷（仅 goal + stepId）→ 正常消费', () => {
    const handled = applyOrchestrationEventToBoard(
      evt({
        state: 'awaiting_step_confirm',
        step_confirm: {
          goal: '执行危险操作',
          stepId: 'step-1',
        },
      }),
      SID,
    );
    expect(handled).toBe(true);
    expect(slots().stepConfirm?.goal).toBe('执行危险操作');
    expect(slots().stepConfirm?.stepId).toBe('step-1');
  });
});

// ============================================================================
// RD20 (round43): restoreRunToBoard —— 历史 run → 任务板恢复
// ============================================================================

describe('restoreRunToBoard — 历史 run 恢复 (RD20)', () => {
  const baseRun: OrchRunDetail = {
    run_id: 'orch-restore-1',
    session_id: SID,
    status: 'failed',
    created_at: 1_000_000,
    // 2026-11-10: 确认/派发时间戳由后端透传 —— 不再用 created_at 代理
    // dispatchedAt（代理值会让"已确认但未派发"的 run 被误判为已派发）。
    confirmed_at: 1_000_010,
    dispatched_at: 1_000_050,
    plan: [
      { task_id: 'a', goal: 'GA', agent_id: 'primary', depends_on: [] },
      { task_id: 'b', goal: 'GB', agent_id: 'primary' },
    ],
    tasks: [
      {
        task_id: 'a',
        agent_id: 'primary',
        goal: 'GA',
        status: 'done',
        error: null,
        output_preview: '结果A',
        retry_count: 0,
        started_at: 1_000_100,
        finished_at: 1_000_600,
        used_tokens: 4321,
        duration_ms: 500,
      },
      {
        task_id: 'b',
        agent_id: 'primary',
        goal: 'GB',
        status: 'failed',
        error: 'boom',
        output_preview: null,
        retry_count: 1,
        started_at: 1_000_700,
        finished_at: 1_000_900,
        used_tokens: 0,
        duration_ms: 200,
      },
    ],
  } as unknown as OrchRunDetail;

  it('映射 statuses/plan/progress 与 RT24 字段，endedAt 取最大 finished_at', () => {
    const restored = restoreRunToBoard(baseRun);
    expect(restored).not.toBeNull();
    // 2026-11-10: dispatchedAt 取后端真实字段，不再是 created_at 的代理值。
    expect(restored!.dispatchedAt).toBe(1_000_050);
    expect(restored!.confirmedAt).toBe(1_000_010);
    expect(restored!.endedAt).toBe(1_000_900);
    const sa = restored!.statuses.a!;
    const sb = restored!.statuses.b!;
    const prog = restored!.progress!;
    expect(sa.used_tokens).toBe(4321);
    expect(sa.duration_ms).toBe(500);
    expect(sb.retry_count).toBe(1);
    expect(prog.total).toBe(2);
    expect(prog.done).toBe(1);
    expect(prog.failed).toBe(1);
  });

  it('无任务的 run 返回 null', () => {
    expect(restoreRunToBoard({ ...baseRun, tasks: [], plan: [] })).toBeNull();
  });

  // P1-2（2026-12-09）：恢复账本回看 —— plan_json.failure.recovery 合回状态。
  it('从 plan.failure.recovery 恢复恢复方案（重载后徽章仍可渲染）', () => {
    const recovery = {
      scenario: 'timeout',
      steps: [{ action: 'retry', label: '重试该任务' }],
      auto_attempts_allowed: 2,
      attempt_count: 2,
      max_attempts: 2,
      state: 'exhausted',
      escalation: 'human',
    };
    const run = {
      ...baseRun,
      plan: [baseRun.plan[0], { ...baseRun.plan[1], failure: { error: 'boom', at: 1, recovery } }],
    } as unknown as OrchRunDetail;
    const restored = restoreRunToBoard(run);
    expect(restored).not.toBeNull();
    expect(restored!.statuses.b!.recovery_plan).toEqual(recovery);
  });

  // 2026-11-10: 确认态恢复 —— 会话切回后必须能还原"已确认待派发"，
  // 否则 PlanApprovalBar 会重新渲染出可编辑的"开始执行/取消"按钮。
  it('已确认但未派发：confirmedAt 有值、dispatchedAt 为 null', () => {
    const restored = restoreRunToBoard({
      ...baseRun,
      confirmed_at: 1_000_010,
      dispatched_at: null,
    });
    expect(restored).not.toBeNull();
    expect(restored!.confirmedAt).toBe(1_000_010);
    expect(restored!.dispatchedAt).toBeNull();
  });

  // 2026-11-10: 旧库行没有 confirmed_at/dispatched_at 列值 —— 必须为 null
  // （而不是回退到 created_at，否则未派发的 run 会被误判为已派发）。
  it('旧库行缺列时 confirmedAt/dispatchedAt 均为 null（不回退 created_at）', () => {
    const restored = restoreRunToBoard({
      ...baseRun,
      confirmed_at: null,
      dispatched_at: null,
    });
    expect(restored).not.toBeNull();
    expect(restored!.confirmedAt).toBeNull();
    expect(restored!.dispatchedAt).toBeNull();
  });
});

// ============================================================================
// RT26 (round49): restoreRunToBoard 映射 retry_of
// ============================================================================

describe('restoreRunToBoard — retry_of 映射 (RT26)', () => {
  it('终态任务带 retry_of → 恢复后保留', () => {
    const run: OrchRunDetail = {
      run_id: 'orch-rt26',
      session_id: SID,
      status: 'failed',
      created_at: 1_000,
      plan: [],
      original_request: '',
      tasks: [
        {
          task_id: 'a',
          agent_id: 'primary',
          goal: 'GA',
          status: 'done',
          error: null,
          output_preview: 'OK',
          retry_count: 0,
        },
        {
          task_id: 'b',
          agent_id: 'primary',
          goal: 'GB',
          status: 'done',
          error: null,
          output_preview: 'ok',
          retry_count: 0,
          retry_of: 't0',
        },
      ],
    } as unknown as OrchRunDetail;
    const restored = restoreRunToBoard(run);
    expect(restored).not.toBeNull();
    expect(restored!.statuses.b.retry_of).toBe('t0');
    expect(restored!.statuses.a.retry_of).toBeUndefined();
  });

  it('formats restored board summary and JSON (Phase P110)', async () => {
    const { formatRestoredBoardSummary, formatRestoredBoardJson } =
      await import('../orchestrationEvents');
    expect(formatRestoredBoardSummary(null)).toBe('empty');
    const run: OrchRunDetail = {
      run_id: 'orch-p110',
      session_id: SID,
      status: 'completed',
      created_at: 1_000,
      plan: [],
      original_request: '',
      tasks: [
        {
          task_id: 'a',
          agent_id: 'primary',
          goal: 'GA',
          status: 'done',
          error: null,
          output_preview: 'OK',
          retry_count: 0,
          finished_at: 2_000,
        },
      ],
    } as unknown as OrchRunDetail;
    const restored = restoreRunToBoard(run);
    expect(formatRestoredBoardSummary(restored)).toBe('plan=1 · total=1 · done=1 · failed=0');
    const parsed = JSON.parse(formatRestoredBoardJson(restored));
    expect(parsed.active).toBe(true);
    expect(parsed.planCount).toBe(1);
    expect(parsed.endedAt).toBe(2_000);
  });
});

// ============================================================================
// Task 10 (2026-12): legacy phase key fallback + wave_progress handler
// ============================================================================

describe('applyOrchestrationEventToBoard — Task 10 (orch_preflight legacy + wave_progress)', () => {
  it('orch_preflight with legacy "phase" key updates preflightPhase if value is a valid preflight phase', () => {
    useChatStreamStore.getState().setTaskBoard(SID, { runId: 'r1', plan: [], statuses: {} });
    const handled = applyOrchestrationEventToBoard(
      evt({ state: 'orch_preflight', phase: 'clarify' }),
      SID,
    );
    expect(handled).toBe(true);
    expect(useChatStreamStore.getState().sessions[SID].preflightPhase).toBe('clarify');
  });

  it('wave_progress event writes to waveProgress slot', () => {
    useChatStreamStore.getState().setTaskBoard(SID, { runId: 'r1', plan: [], statuses: {} });
    const handled = applyOrchestrationEventToBoard(
      evt({
        state: 'wave_progress',
        wave_phase: 'started',
        wave_index: 0,
        total_waves: 3,
        task_ids: ['t1'],
      }),
      SID,
    );
    expect(handled).toBe(true);
    const wp = useChatStreamStore.getState().sessions[SID].waveProgress;
    expect(wp).toEqual({ waveIndex: 0, totalWaves: 3, phase: 'started', taskIds: ['t1'] });
  });
});
