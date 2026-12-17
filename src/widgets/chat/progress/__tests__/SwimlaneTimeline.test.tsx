// @vitest-environment jsdom
import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useRunControlStore } from '../../../../entities/orchestration/runControlStore';
import type { TaskBoard } from '../../../../features/send-message/useChat';
import type { RunEvent, RunEventType } from '../../../../shared/api/orchEvents';
import { SwimlaneTimeline } from '../SwimlaneTimeline';

const BASE = 1_700_000_000_000;

function evt(
  seq: number,
  event_type: RunEventType,
  occurred_at: number,
  task_id: string,
  extra: Partial<RunEvent['entity']> = {},
  payload: Record<string, unknown> = {},
): RunEvent {
  return {
    event_id: `evt-${seq}`,
    run_id: 'orch-1',
    seq,
    event_type,
    occurred_at,
    producer: 'test',
    producer_generation: 1,
    entity: { task_id, agent_id: 'code', ...extra },
    payload,
    visibility: 'user',
    schema_version: 'v1',
  };
}

function buildBoard(overrides?: Partial<TaskBoard>): TaskBoard {
  return {
    runId: 'orch-1',
    plan: [
      { task_id: 't1', agent_id: 'code', goal: '实现登录接口' },
      { task_id: 't2', agent_id: 'research', goal: '检索文档' },
    ],
    statuses: {},
    progress: { total: 2, done: 1, running: 1, queued: 0, failed: 0, cancelled: 0 },
    dispatchedAt: BASE,
    ...overrides,
  };
}

function seedEvents(events: RunEvent[]) {
  useRunControlStore.setState({ eventsByRunId: new Map([['orch-1', events]]) });
}

describe('SwimlaneTimeline', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(BASE + 6_000);
    useRunControlStore.setState({ eventsByRunId: new Map() });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('按事件渲染任务行：状态 / agent / 耗时 / 步骤条 / 时间轴刻度', () => {
    seedEvents([
      evt(1, 'task.started', BASE, 't1'),
      evt(2, 'task.step.started', BASE + 1_000, 't1', {
        step_id: 'tool-1',
        step_name: 'grep',
      }),
      evt(3, 'task.step.completed', BASE + 3_000, 't1', { step_id: 'tool-1' }),
      evt(4, 'task.succeeded', BASE + 5_000, 't1'),
      evt(5, 'task.started', BASE + 2_000, 't2', { agent_id: 'research' }),
    ]);
    render(<SwimlaneTimeline board={buildBoard()} />);

    // 行存在且按 start 排序（t1 先于 t2）
    const rows = screen.getAllByTestId(/^swimlane-row-/);
    expect(rows.map((el) => el.getAttribute('data-testid'))).toEqual([
      'swimlane-row-t1',
      'swimlane-row-t2',
    ]);

    expect(screen.getByTestId('swimlane-agent-t1')).toHaveTextContent('code');
    expect(screen.getByTestId('swimlane-status-t1')).toHaveTextContent('完成');
    expect(screen.getByTestId('swimlane-status-t2')).toHaveTextContent('运行中');
    // 终态耗时 formatDuration(5000) = 5s；运行中耗时 formatElapsed(4000) = 4s
    expect(screen.getByTestId('swimlane-elapsed-t1')).toHaveTextContent('5s');
    expect(screen.getByTestId('swimlane-elapsed-t2')).toHaveTextContent('4s');

    // 任务条 + 步骤条 + tooltip
    const bar = screen.getByTestId('swimlane-bar-t1');
    expect(bar.getAttribute('data-status')).toBe('done');
    expect(bar.getAttribute('title')).toContain('实现登录接口');
    expect(bar.getAttribute('title')).toContain('状态: 完成');
    const step = screen.getByTestId('swimlane-step-t1-0');
    expect(step.getAttribute('data-step-status')).toBe('done');
    expect(step.getAttribute('title')).toContain('grep');

    // 时间轴刻度 & 图例
    expect(screen.getByTestId('swimlane-axis')).toBeInTheDocument();
    expect(screen.getByTestId('swimlane-tick-0')).toBeInTheDocument();
    expect(screen.getByTestId('swimlane-legend')).toHaveTextContent('运行中');
  });

  it('运行中：now 游标线出现于各行轨道', () => {
    seedEvents([evt(1, 'task.started', BASE, 't1'), evt(2, 'task.started', BASE + 2_000, 't2')]);
    render(<SwimlaneTimeline board={buildBoard()} />);
    expect(screen.getByTestId('swimlane-now-line-t1')).toBeInTheDocument();
    expect(screen.getByTestId('swimlane-now-line-t2')).toBeInTheDocument();
  });

  it('全部终态：不渲染 now 游标线', () => {
    seedEvents([
      evt(1, 'task.started', BASE, 't1'),
      evt(2, 'task.succeeded', BASE + 5_000, 't1'),
      evt(3, 'task.started', BASE + 1_000, 't2'),
      evt(4, 'task.failed', BASE + 4_000, 't2'),
    ]);
    render(<SwimlaneTimeline board={buildBoard()} />);
    expect(screen.queryByTestId(/^swimlane-now-line-/)).not.toBeInTheDocument();
  });

  it('点击行触发 onSelectTask(taskId)', () => {
    seedEvents([evt(1, 'task.started', BASE, 't1')]);
    const onSelectTask = vi.fn();
    render(<SwimlaneTimeline board={buildBoard()} onSelectTask={onSelectTask} />);
    fireEvent.click(screen.getByTestId('swimlane-row-t1'));
    expect(onSelectTask).toHaveBeenCalledWith('t1');
  });

  it('键盘 Enter 触发 onSelectTask；行具备 role=button 与 aria-label', () => {
    seedEvents([evt(1, 'task.started', BASE, 't1')]);
    const onSelectTask = vi.fn();
    render(<SwimlaneTimeline board={buildBoard()} onSelectTask={onSelectTask} />);
    const row = screen.getByTestId('swimlane-row-t1');
    expect(row.getAttribute('role')).toBe('button');
    expect(row.getAttribute('aria-label')).toContain('实现登录接口');
    fireEvent.keyDown(row, { key: 'Enter' });
    expect(onSelectTask).toHaveBeenCalledWith('t1');
  });

  it('等待区间渲染为等待条并带 tooltip', () => {
    seedEvents([
      evt(1, 'task.started', BASE, 't1'),
      evt(2, 'task.waiting_approval', BASE + 1_000, 't1'),
      evt(3, 'task.started', BASE + 3_000, 't1', {}, { resumed_from: 'waiting_approval' }),
      evt(4, 'task.succeeded', BASE + 5_000, 't1'),
    ]);
    render(<SwimlaneTimeline board={buildBoard()} />);
    const wait = screen.getByTestId('swimlane-wait-t1-0');
    expect(wait.getAttribute('title')).toContain('等待审批');
    expect(wait.getAttribute('title')).toContain('2s');
  });

  it('无事件时回退任务板 hint：runningSince 起条 + plan 目标显示', () => {
    const board = buildBoard({
      statuses: {
        t1: {
          state: 'task_status',
          run_id: 'orch-1',
          task_id: 't1',
          status: 'running',
          agent_id: 'code',
          goal: '实现登录接口',
          error: null,
          output_preview: null,
          runningSince: BASE + 1_000,
        },
      },
    });
    render(<SwimlaneTimeline board={board} />);
    expect(screen.getByTestId('swimlane-bar-t1')).toBeInTheDocument();
    expect(screen.getByTestId('swimlane-elapsed-t1')).toHaveTextContent('5s');
    // t2 仅有 plan（无状态无事件）→ 排队中行，无任务条
    expect(screen.getByTestId('swimlane-status-t2')).toHaveTextContent('排队中');
    expect(screen.queryByTestId('swimlane-bar-t2')).not.toBeInTheDocument();
  });

  it('空任务板 → 空态提示', () => {
    render(<SwimlaneTimeline board={buildBoard({ plan: [], statuses: {} })} />);
    expect(screen.getByTestId('swimlane-empty')).toBeInTheDocument();
  });

  it('1s ticker：运行中任务的耗时随时间增长', () => {
    seedEvents([evt(1, 'task.started', BASE, 't1')]);
    render(<SwimlaneTimeline board={buildBoard()} />);
    expect(screen.getByTestId('swimlane-elapsed-t1')).toHaveTextContent('6s');
    act(() => {
      vi.advanceTimersByTime(1_000);
    });
    expect(screen.getByTestId('swimlane-elapsed-t1')).toHaveTextContent('7s');
  });
});
