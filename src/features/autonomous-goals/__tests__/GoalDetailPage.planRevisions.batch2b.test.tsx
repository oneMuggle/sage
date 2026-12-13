/**
 * 批次 2B（G10）—— 目标详情页「计划演进」卡片。
 *
 * 覆盖四条行为：
 * 1. 默认不拉计划版本（懒加载 —— 只有展开才请求）
 * 2. 展开后拉取并渲染版本号 / 原因 / 步骤
 * 3. 空列表与加载态
 * 4. 拉取失败只显示提示，不打断详情页
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../../entities/autonomous-goals/goalApi', () => ({
  getGoal: vi.fn(),
  getExecutionReport: vi.fn(),
  getContinuation: vi.fn(),
  listGoalPlanRevisions: vi.fn(),
  startGoal: vi.fn(),
  pauseGoal: vi.fn(),
  cancelGoal: vi.fn(),
  continueGoal: vi.fn(),
  resumeGoal: vi.fn(),
  disarmGoal: vi.fn(),
}));

vi.mock('../../../entities/autonomous-goals/goalStore', () => ({
  useGoalStore: (selector: (state: { refreshOne: () => void }) => unknown) =>
    selector({ refreshOne: vi.fn() }),
}));

import * as goalApi from '../../../entities/autonomous-goals/goalApi';
import type { Goal, GoalPlanRevision } from '../../../entities/autonomous-goals/types';
import { GoalDetailPage } from '../GoalDetailPage';

const SYNTHETIC_GOAL: Goal = {
  id: 'g1',
  name: '演示目标',
  description: '演示描述',
  status: 'pending',
  session_id: null,
  time_window: {
    off_peak_start: '23:00',
    off_peak_end: '07:00',
    weekends_off_peak: true,
    holidays: [],
    min_pricing_tier: 'tier-3',
    timezone: 'Asia/Shanghai',
  },
  budget: {
    max_rounds: 10,
    max_hours: 8,
    max_tokens: 100000,
    stop_on_failure: false,
  },
  checkpoints: [],
  current_round: 0,
  created_at: '2026-12-07T03:15:22.123456+00:00',
  started_at: null,
  completed_at: null,
  total_tokens_used: 0,
  completion_percentage: 0,
  degradation_level: 'none',
  last_error: null,
  trigger_mode: 'immediate',
  execution_conditions: [],
  revision: 1,
  boot_id: 'boot-1',
  status_reason: null,
  wait_on: null,
  quality_gates: [],
};

const SYNTHETIC_REVISION: GoalPlanRevision = {
  goal_id: 'g1',
  revision: 2,
  plan: [{ task_id: 't1', description: '写文档' }],
  reason: 'round 2',
  created_at: '2026-12-07T03:15:22.123456+00:00',
};

function renderPage() {
  return render(
    <MemoryRouter initialEntries={['/goals/g1']}>
      <Routes>
        <Route path="/goals/:goalId" element={<GoalDetailPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe('GoalDetailPage 计划演进卡片（G10）', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(goalApi.getGoal).mockResolvedValue(SYNTHETIC_GOAL);
    vi.mocked(goalApi.getExecutionReport).mockResolvedValue({
      goal_id: 'g1',
      goal_name: '演示目标',
      status: 'pending',
      total_rounds: 0,
      total_tasks: 0,
      tasks_succeeded: 0,
      tasks_failed: 0,
      total_tokens_used: 0,
      completion_percentage: 0,
      duration_hours: 0,
      degradation_level: 'none',
      last_error: null,
    });
    vi.mocked(goalApi.getContinuation).mockResolvedValue({
      goal_id: 'g1',
      session_id: null,
      phase: null,
      armed: false,
      halted: false,
      inflight: false,
      consecutive_blocked: 0,
      blocked_threshold: 3,
      last_continued_at: null,
    });
    vi.mocked(goalApi.listGoalPlanRevisions).mockResolvedValue({
      goal_id: 'g1',
      revisions: [SYNTHETIC_REVISION],
      count: 1,
    });
  });

  it('默认不拉取计划版本（懒加载）', async () => {
    renderPage();

    await screen.findByText('计划演进');
    expect(goalApi.listGoalPlanRevisions).not.toHaveBeenCalled();
  });

  it('展开后拉取并渲染版本号、原因与步骤', async () => {
    renderPage();
    await screen.findByText('计划演进');

    fireEvent.click(screen.getByRole('button', { name: '展开' }));

    await waitFor(() => {
      expect(goalApi.listGoalPlanRevisions).toHaveBeenCalledWith('g1');
    });
    expect(await screen.findByText('r2')).toBeTruthy();
    expect(screen.getByText('round 2')).toBeTruthy();
    expect(screen.getByText('写文档')).toBeTruthy();
  });

  it('展开中显示加载态', async () => {
    vi.mocked(goalApi.listGoalPlanRevisions).mockReturnValue(new Promise(() => {}));
    renderPage();
    await screen.findByText('计划演进');

    fireEvent.click(screen.getByRole('button', { name: '展开' }));

    expect(await screen.findByText('加载中…')).toBeTruthy();
  });

  it('空列表显示"暂无计划版本记录"', async () => {
    vi.mocked(goalApi.listGoalPlanRevisions).mockResolvedValue({
      goal_id: 'g1',
      revisions: [],
      count: 0,
    });
    renderPage();
    await screen.findByText('计划演进');

    fireEvent.click(screen.getByRole('button', { name: '展开' }));

    expect(await screen.findByText('暂无计划版本记录')).toBeTruthy();
  });

  it('拉取失败只提示、不打断详情页', async () => {
    vi.mocked(goalApi.listGoalPlanRevisions).mockRejectedValue(new Error('boom'));
    renderPage();
    await screen.findByText('计划演进');

    fireEvent.click(screen.getByRole('button', { name: '展开' }));

    expect(await screen.findByText('计划版本加载失败，展开可重试')).toBeTruthy();
    // 详情页主体仍在（没被错误态顶掉）
    expect(screen.getByText('演示目标')).toBeTruthy();
  });
});
