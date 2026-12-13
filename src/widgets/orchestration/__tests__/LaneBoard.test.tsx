/**
 * LaneBoard — 可观测性增强：运行中 lane 的脉冲指示 + 实时计时、
 * 终态 lane 的总耗时、BoardSummaryBar 汇总。
 *
 * 采用模块 mock（store + taskCenter），避免触达真实的 desktopInvoke。
 * 用 fake timers 控制 `Date.now()`，让实时计时可断言。
 */
import { act, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { Lane } from '../../../shared/api/types';
import { I18nProvider } from '../../../shared/lib/i18n';
import { LaneBoard } from '../LaneBoard';

const { laneState, taskState } = vi.hoisted(() => ({
  laneState: {
    lanes: [] as Lane[],
    boardSummary: null as unknown,
    planRevisionsByRun: {} as Record<
      string,
      { revision: number; action?: string; updatedAt: number }
    >,
    stepByLane: {} as Record<
      string,
      {
        step_id: string;
        name: string;
        status: 'running' | 'done' | 'failed';
        started_at: number;
        duration_ms?: number;
        preview?: string;
      }[]
    >,
    /** 2026-12-08：lane.stalled 健康徽章数据源（默认空）。 */
    healthByLane: {} as Record<string, { status: 'stalled' | 'dead'; at: number }>,
    loading: false,
    error: null as string | null,
    load: vi.fn(async () => {}),
    cancel: vi.fn(async () => {}),
  },
  taskState: { openDelivery: vi.fn() },
}));

vi.mock('../../../entities/orchestration/laneBoardStore', () => ({
  useLaneBoardStore: (selector: (s: typeof laneState) => unknown) => selector(laneState),
}));

vi.mock('../../../features/task-center/taskCenterStore', () => ({
  useTaskCenterStore: (selector: (s: typeof taskState) => unknown) => selector(taskState),
}));

const BASE = new Date('2026-12-02T10:00:00Z').getTime();

function makeLane(overrides: Partial<Lane> = {}): Lane {
  return {
    lane_id: 'lane-1',
    task_id: 'task-1',
    agent_id: 'coder',
    status: 'succeeded',
    created_at: 0,
    started_at: null,
    completed_at: null,
    worktree: '/repo/.worktrees/lane-1',
    heartbeat: null,
    error: null,
    permission_preset: 'implement',
    metadata: {},
    ...overrides,
  };
}

function renderBoard() {
  return render(
    <I18nProvider>
      <LaneBoard />
    </I18nProvider>,
  );
}

describe('LaneBoard — observability enhancements', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(BASE);
    laneState.lanes = [];
    laneState.boardSummary = null;
    laneState.planRevisionsByRun = {};
    laneState.stepByLane = {};
    laneState.loading = false;
    laneState.error = null;
    laneState.load.mockClear();
    laneState.cancel.mockClear();
    taskState.openDelivery.mockClear();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('2026-12-05: task.step.* 后显示最近一步与耗时', () => {
    laneState.lanes = [
      makeLane({
        lane_id: 'lane-1',
        status: 'running',
        started_at: BASE - 5000,
      }),
    ];
    laneState.stepByLane = {
      'lane-1': [
        {
          step_id: 's1',
          name: 'web_search',
          status: 'done',
          started_at: BASE - 1000,
          duration_ms: 1200,
        },
      ],
    };

    renderBoard();

    const step = screen.getByTestId('lane-step');
    expect(step).toHaveTextContent('web_search');
    expect(step).toHaveTextContent('1.2s');
    expect(step).toHaveAttribute('data-status', 'done');
  });

  it('2026-12-05: run.plan.updated 后显示计划修订徽章', () => {
    laneState.lanes = [
      makeLane({
        lane_id: 'lane-run-1-t1',
        task_id: 'task-t1',
        run_id: 'run-1',
        status: 'running',
        started_at: BASE - 5000,
      }),
    ];
    laneState.planRevisionsByRun = {
      'run-1': { revision: 2, action: 'update', updatedAt: BASE },
    };

    renderBoard();

    const badge = screen.getByTestId('lane-plan-revision');
    expect(badge).toHaveTextContent('rev 2');
    expect(badge).toHaveAttribute('title', '计划已调整（update）');
  });

  it('无 lane 时不渲染 BoardSummaryBar', () => {
    renderBoard();
    expect(screen.queryByTestId('board-summary-bar')).not.toBeInTheDocument();
  });

  it('BoardSummaryBar 显示各状态计数', () => {
    laneState.lanes = [
      makeLane({ lane_id: 'l1', status: 'running', started_at: BASE - 5000 }),
      makeLane({
        lane_id: 'l2',
        status: 'succeeded',
        started_at: BASE - 10000,
        completed_at: BASE - 2000,
      }),
      makeLane({
        lane_id: 'l3',
        status: 'succeeded',
        started_at: BASE - 10000,
        completed_at: BASE - 3000,
      }),
      makeLane({
        lane_id: 'l4',
        status: 'failed',
        started_at: BASE - 1000,
        completed_at: BASE - 500,
      }),
    ];
    renderBoard();
    const bar = screen.getByTestId('board-summary-bar');
    expect(bar).toBeInTheDocument();
    expect(screen.getByTestId('board-summary-total')).toHaveTextContent('4');
    expect(screen.getByTestId('board-summary-done')).toHaveTextContent('2');
    expect(screen.getByTestId('board-summary-failed')).toHaveTextContent('1');
    expect(screen.getByTestId('board-summary-running')).toHaveTextContent('1');
  });

  it('运行中 lane 显示脉冲指示 + 实时计时；每秒刷新', () => {
    laneState.lanes = [
      makeLane({ lane_id: 'l-running', status: 'running', started_at: BASE - 65_000 }),
    ];
    renderBoard();
    expect(screen.getByTestId('lane-pulse')).toBeInTheDocument();
    const elapsed = screen.getByTestId('lane-elapsed');
    expect(elapsed).toHaveTextContent('1m 5s');
    expect(elapsed).toHaveAttribute('title', '已耗时');

    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(elapsed).toHaveTextContent('1m 6s');
  });

  it('终态 lane 显示总耗时（completed_at - started_at），无脉冲', () => {
    laneState.lanes = [
      makeLane({
        lane_id: 'l-done',
        status: 'succeeded',
        started_at: BASE - 90_000,
        completed_at: BASE - 30_000,
      }),
    ];
    renderBoard();
    expect(screen.queryByTestId('lane-pulse')).not.toBeInTheDocument();
    const elapsed = screen.getByTestId('lane-elapsed');
    expect(elapsed).toHaveTextContent('1m 0s');
    expect(elapsed).toHaveAttribute('title', '总耗时');
  });

  it('未开始的 lane（created）不渲染耗时徽章', () => {
    laneState.lanes = [makeLane({ lane_id: 'l-new', status: 'created' })];
    renderBoard();
    expect(screen.queryByTestId('lane-pulse')).not.toBeInTheDocument();
    expect(screen.queryByTestId('lane-elapsed')).not.toBeInTheDocument();
  });

  it('失败计数为 0 时不在 summary bar 中渲染（running 同理）', () => {
    laneState.lanes = [
      makeLane({ lane_id: 'l1', status: 'succeeded', started_at: BASE - 100, completed_at: BASE }),
    ];
    renderBoard();
    expect(screen.getByTestId('board-summary-total')).toHaveTextContent('1');
    expect(screen.getByTestId('board-summary-done')).toHaveTextContent('1');
    expect(screen.queryByTestId('board-summary-failed')).not.toBeInTheDocument();
    expect(screen.queryByTestId('board-summary-running')).not.toBeInTheDocument();
  });

  it('formatElapsed: 超过 60 分钟以 h m 显示', () => {
    laneState.lanes = [
      makeLane({
        lane_id: 'l-long',
        status: 'succeeded',
        started_at: BASE - 3_723_000,
        completed_at: BASE,
      }),
    ];
    renderBoard();
    expect(screen.getByTestId('lane-elapsed')).toHaveTextContent('1h 2m');
  });
});
