// src/widgets/chat/__tests__/ProgressSection.test.tsx
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';

import { useOrchestrationFocusStore } from '../../../entities/orchestration/orchestrationFocusStore';
import type { TaskBoard } from '../../../features/send-message/useChat';
import {
  formatProgressSectionJson,
  formatProgressSectionMarkdown,
  ProgressSection,
} from '../progress/ProgressSection';

describe('ProgressSection', () => {
  it('shows iteration when > 0', () => {
    render(<ProgressSection iteration={3} streamingState="thinking" toolCalls={[]} isLoading />);
    expect(screen.getByText(/第 3 轮/)).toBeInTheDocument();
  });

  it('hides iteration when 0', () => {
    render(
      <ProgressSection iteration={0} streamingState={null} toolCalls={[]} isLoading={false} />,
    );
    expect(screen.queryByText(/第 \d+ 轮/)).not.toBeInTheDocument();
  });

  it('shows thinking label while loading', () => {
    render(<ProgressSection iteration={0} streamingState="thinking" toolCalls={[]} isLoading />);
    expect(screen.getByText(/思考中/)).toBeInTheDocument();
  });

  it('shows idle state when not loading and no taskBoard', () => {
    render(
      <ProgressSection iteration={0} streamingState={null} toolCalls={[]} isLoading={false} />,
    );
    expect(screen.getByText(/等待输入/)).toBeInTheDocument();
  });

  // 进度可视化 P0-2 (2026-08-12): 编排进行中不显示"等待输入",展示 task-progress-summary。
  // C3 (2026-08-15): dispatchedAt 补位 —— 三态后未派发走 PlanCard 分支,摘要仅已派发显示,
  // 原测试语义（"编排进行中"）本就 = 已派发。
  it('shows progress summary when taskBoard with progress present', () => {
    const taskBoard: TaskBoard = {
      runId: 'orch-1',
      plan: [
        { task_id: 't1', agent_id: 'researcher', goal: '搜集资料' },
        { task_id: 't2', agent_id: 'writer', goal: '整理学习资料' },
      ],
      statuses: {},
      progress: { total: 4, done: 1, running: 2, queued: 1, failed: 0, cancelled: 0 },
      dispatchedAt: Date.now(),
    };
    render(
      <ProgressSection
        iteration={0}
        streamingState={null}
        toolCalls={[]}
        isLoading={false}
        taskBoard={taskBoard}
      />,
    );
    // 编排摘要出现（"进行中" = queued + running，与 TaskTreeSection 口径一致）
    expect(screen.getByTestId('task-progress-summary')).toHaveTextContent(/编排任务 1\/4 完成/);
    expect(screen.getByTestId('task-progress-summary')).toHaveTextContent(/3 个进行中/);
    // "等待输入"不出现
    expect(screen.queryByText(/等待输入/)).not.toBeInTheDocument();
  });

  it('shows failed count next to progress summary', () => {
    const taskBoard: TaskBoard = {
      runId: 'orch-1',
      plan: [],
      statuses: {},
      progress: { total: 3, done: 1, running: 0, queued: 1, failed: 1, cancelled: 0 },
      dispatchedAt: Date.now(),
    };
    render(
      <ProgressSection
        iteration={0}
        streamingState={null}
        toolCalls={[]}
        isLoading={false}
        taskBoard={taskBoard}
      />,
    );
    expect(screen.getByTestId('task-progress-summary')).toHaveTextContent(/\(1 失败\)/);
  });

  it('shows cancelled count for cancelled-only and mixed boards', () => {
    const taskBoard: TaskBoard = {
      runId: 'orch-cancelled',
      plan: [],
      statuses: {},
      progress: { total: 2, done: 1, running: 0, queued: 0, failed: 0, cancelled: 1 },
      dispatchedAt: Date.now(),
    };
    render(
      <ProgressSection
        iteration={0}
        streamingState={null}
        toolCalls={[]}
        isLoading={false}
        taskBoard={taskBoard}
      />,
    );
    expect(screen.getByTestId('task-progress-summary')).toHaveTextContent('(1 已取消)');
  });

  // Fix #2 (2026-09-06): PlanCard 已移至 Chat.tsx 主对话区域,
  // ProgressSection 未派发时不再渲染 PlanCard,仅显示「计划待执行」标签。

  it('taskBoard 未派发 → 不渲染 PlanCard,显示计划待执行标签', () => {
    const board: TaskBoard = {
      runId: 'r1',
      plan: [{ task_id: 't1', agent_id: 'researcher', goal: 'G' }],
      statuses: {},
      dispatchedAt: null,
    };
    render(
      <ProgressSection
        iteration={0}
        streamingState={null}
        toolCalls={[]}
        isLoading={false}
        taskBoard={board}
      />,
    );
    expect(screen.queryByTestId('plan-card')).not.toBeInTheDocument();
    expect(screen.getByTestId('plan-pending-label')).toBeInTheDocument();
  });

  it('taskBoard 已派发 → 默认视图不渲染 TaskTreeSection，需切到「任务」子视图', () => {
    const board: TaskBoard = {
      runId: 'r1',
      plan: [{ task_id: 't1', agent_id: 'researcher', goal: 'G' }],
      statuses: {},
      dispatchedAt: Date.now(),
    };
    render(
      <ProgressSection
        iteration={0}
        streamingState={null}
        toolCalls={[]}
        isLoading={false}
        taskBoard={board}
      />,
    );
    // 默认视图 = 概览，任务树不在 DOM 中。
    expect(screen.queryByTestId('task-tree')).not.toBeInTheDocument();
    // 切到「任务」子视图后可见。
    fireEvent.click(screen.getByTestId('progress-subtab-tasks'));
    expect(screen.getByTestId('task-tree')).toBeInTheDocument();
  });

  // Fix #2 (2026-09-06): 未派发时取消按钮已随 PlanCard 移至 Chat.tsx,
  // ProgressSection 不再渲染 plan-cancel,此处只保留已派发场景的取消测试。

  it('taskBoard 已派发：task-tree 取消按钮 → onCancelExecution(runId)', () => {
    const onCancelExecution = vi.fn();
    const board: TaskBoard = {
      runId: 'r1',
      plan: [{ task_id: 't1', agent_id: 'researcher', goal: 'G' }],
      statuses: {},
      dispatchedAt: Date.now(),
    };
    render(
      <ProgressSection
        iteration={0}
        streamingState={null}
        toolCalls={[]}
        isLoading={false}
        taskBoard={board}
        onCancelExecution={onCancelExecution}
      />,
    );
    fireEvent.click(screen.getByTestId('task-tree-cancel'));
    expect(onCancelExecution).toHaveBeenCalledWith('r1');
  });

  it('exports Markdown and JSON and copies via buttons (Phase P91)', async () => {
    const board: TaskBoard = {
      runId: 'orch-p91',
      plan: [{ task_id: 't1', agent_id: 'researcher', goal: 'G' }],
      statuses: {},
      progress: { total: 2, done: 1, running: 1, queued: 0, failed: 0, cancelled: 0 },
      dispatchedAt: Date.now(),
    };
    const md = formatProgressSectionMarkdown({
      iteration: 2,
      streamingState: 'thinking',
      isLoading: true,
      taskBoard: board,
      todosCount: 0,
    });
    expect(md).toContain('# 进度面板摘要');
    expect(md).toContain('- 状态: 思考中');
    expect(md).toContain('- 编排运行: orch-p91 (已派发)');
    const json = JSON.parse(
      formatProgressSectionJson({
        iteration: 2,
        streamingState: 'thinking',
        isLoading: true,
        taskBoard: board,
        todosCount: 0,
      }),
    );
    expect(json.iteration).toBe(2);
    expect(json.taskBoard.runId).toBe('orch-p91');
  });

  it('M2.4: 消费 focus 请求后直接打开对应子代理任务详情', async () => {
    useOrchestrationFocusStore.setState({
      request: { sessionId: 's1', runId: 'orch-1', taskId: 't1' },
    });
    const taskBoard: TaskBoard = {
      runId: 'orch-1',
      plan: [{ task_id: 't1', agent_id: 'researcher', goal: 'g' }],
      statuses: {
        t1: {
          task_id: 't1',
          status: 'running',
          agent_id: 'researcher',
          goal: 'g',
          error: null,
        } as never,
      },
      dispatchedAt: 1,
    };

    render(
      <ProgressSection
        iteration={0}
        streamingState={null}
        toolCalls={[]}
        isLoading={false}
        taskBoard={taskBoard}
        sessionId="s1"
      />,
    );

    expect(await screen.findByTestId('task-detail-view')).toBeInTheDocument();
    expect(useOrchestrationFocusStore.getState().request).toBeNull();
  });

  // 2026-12-17 泳道子视图（agent×时间 Gantt）。
  it('泳道子视图：已派发 → 懒加载渲染 SwimlaneTimeline，点击行打开任务详情', async () => {
    const board: TaskBoard = {
      runId: 'orch-swim-1',
      plan: [{ task_id: 't1', agent_id: 'code', goal: '实现登录接口' }],
      statuses: {
        t1: {
          state: 'task_status',
          run_id: 'orch-swim-1',
          task_id: 't1',
          status: 'running',
          agent_id: 'code',
          goal: '实现登录接口',
          error: null,
          output_preview: null,
          runningSince: Date.now() - 5_000,
        },
      },
      dispatchedAt: Date.now(),
    };
    render(
      <ProgressSection
        iteration={0}
        streamingState={null}
        toolCalls={[]}
        isLoading={false}
        taskBoard={board}
      />,
    );
    // 默认概览不渲染泳道
    expect(screen.queryByTestId('swimlane-timeline')).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId('progress-subtab-swimlane'));
    expect(await screen.findByTestId('swimlane-timeline')).toBeInTheDocument();
    expect(await screen.findByTestId('swimlane-row-t1')).toBeInTheDocument();
    // 点击行 → 整面板切到任务详情
    fireEvent.click(screen.getByTestId('swimlane-row-t1'));
    expect(await screen.findByTestId('task-detail-view')).toBeInTheDocument();
  });

  it('泳道子视图：未派发 → 空态提示', () => {
    const board: TaskBoard = {
      runId: 'orch-swim-2',
      plan: [{ task_id: 't1', agent_id: 'code', goal: 'G' }],
      statuses: {},
      dispatchedAt: null,
    };
    render(
      <ProgressSection
        iteration={0}
        streamingState={null}
        toolCalls={[]}
        isLoading={false}
        taskBoard={board}
      />,
    );
    fireEvent.click(screen.getByTestId('progress-subtab-swimlane'));
    expect(screen.getByTestId('swimlane-empty')).toHaveTextContent('暂无已派发的编排任务');
  });
});
