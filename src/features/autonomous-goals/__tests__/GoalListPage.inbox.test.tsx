/**
 * GoalListPage 收件箱视图（G23）测试。
 *
 * 覆盖：
 * 1. 默认列表视图；切到收件箱触发 loadInbox 并渲染四桶（空桶不渲染）+ 恢复提示条
 * 2. 验收通过 / 恢复按钮 → inboxAct(goalId, action)
 * 3. 驳回展开内联输入框（不直接调 api），空白禁用确认，填写后提交 feedback
 * 4. 收件箱为空空态
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { storeMock } = vi.hoisted(() => ({
  storeMock: { state: {} as Record<string, unknown> },
}));

vi.mock('../../../entities/autonomous-goals/goalStore', () => ({
  useGoalStore: (selector: (s: Record<string, unknown>) => unknown) => selector(storeMock.state),
}));

vi.mock('../../../widgets/autonomous-goals/GoalCard', () => ({
  GoalCard: () => null,
}));

vi.mock('../CreateGoalModal', () => ({
  CreateGoalModal: () => null,
}));

import type { GoalInboxResponse } from '../../../entities/autonomous-goals/types';
import { GoalListPage } from '../GoalListPage';

const SYNTHETIC_INBOX: GoalInboxResponse = {
  generated_at: '2026-12-31T08:00:00+00:00',
  counts: {
    awaiting_acceptance: 1,
    needs_attention: 1,
    recovered: 0,
    recent_completed: 0,
    total: 2,
  },
  awaiting_acceptance: [
    {
      goal_id: 'g-accept',
      name: '验收演示目标',
      status: 'awaiting_acceptance',
      reason_code: 'awaiting_acceptance',
      reason_detail: '目标已交付，等待人工验收',
      summary: '交付摘要：完成 3 个检查点',
      updated_at: '2026-12-31T07:30:00+00:00',
      completed_at: null,
      needs_action: true,
      actions: ['accept', 'reject'],
    },
  ],
  needs_attention: [
    {
      goal_id: 'g-resume',
      name: '受阻演示目标',
      status: 'blocked',
      reason_code: 'manual_block',
      reason_detail: '模型供应商错误',
      summary: '',
      updated_at: '2026-12-31T07:00:00+00:00',
      completed_at: null,
      needs_action: true,
      actions: ['resume', 'cancel'],
    },
  ],
  recovered: [],
  recent_completed: [],
  recovery: {
    recovered_at: '2026-12-31T07:59:00+00:00',
    goals: [{ goal_id: 'g-resume', reason: 'interrupted', settled_rounds: 2 }],
    orphaned_rounds: [],
  },
};

let loadMock: ReturnType<typeof vi.fn>;
let loadInboxMock: ReturnType<typeof vi.fn>;
let inboxActMock: ReturnType<typeof vi.fn>;

function setupStore(inbox: GoalInboxResponse | null) {
  loadMock = vi.fn();
  loadInboxMock = vi.fn();
  inboxActMock = vi.fn().mockResolvedValue(undefined);
  storeMock.state = {
    goals: [],
    total: 0,
    loading: false,
    error: null,
    statusFilter: null,
    load: loadMock,
    setStatusFilter: vi.fn(),
    clearError: vi.fn(),
    inbox,
    inboxLoading: false,
    loadInbox: loadInboxMock,
    inboxAct: inboxActMock,
  };
}

describe('GoalListPage inbox view (G23)', () => {
  beforeEach(() => {
    setupStore(SYNTHETIC_INBOX);
  });

  it('defaults to list view and loads inbox lazily on tab switch', async () => {
    render(<GoalListPage />);
    expect(loadMock).toHaveBeenCalled();
    expect(screen.getByText('全部')).toBeTruthy();
    expect(loadInboxMock).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('tab', { name: /收件箱/ }));

    await waitFor(() => expect(loadInboxMock).toHaveBeenCalled());
    // 非空桶渲染，空桶不渲染
    expect(screen.getByTestId('inbox-bucket-awaiting_acceptance')).toBeTruthy();
    expect(screen.getByTestId('inbox-bucket-needs_attention')).toBeTruthy();
    expect(screen.queryByTestId('inbox-bucket-recovered')).toBeNull();
    expect(screen.queryByTestId('inbox-bucket-recent_completed')).toBeNull();
    expect(screen.getByText('待验收 (1)')).toBeTruthy();
    expect(screen.getByText('需注意 (1)')).toBeTruthy();
    // 恢复提示条
    expect(screen.getByText(/启动时已恢复 1 个被中断的目标/)).toBeTruthy();
  });

  it('dispatches accept / resume actions to inboxAct', async () => {
    render(<GoalListPage />);
    fireEvent.click(screen.getByRole('tab', { name: /收件箱/ }));

    const acceptItem = await screen.findByTestId('inbox-item-g-accept');
    fireEvent.click(within(acceptItem).getByRole('button', { name: '验收通过' }));
    expect(inboxActMock).toHaveBeenCalledWith('g-accept', 'accept');

    const resumeItem = screen.getByTestId('inbox-item-g-resume');
    fireEvent.click(within(resumeItem).getByRole('button', { name: '恢复' }));
    expect(inboxActMock).toHaveBeenCalledWith('g-resume', 'resume');
  });

  it('reject opens inline feedback input and submits trimmed feedback', async () => {
    render(<GoalListPage />);
    fireEvent.click(screen.getByRole('tab', { name: /收件箱/ }));

    const item = await screen.findByTestId('inbox-item-g-accept');
    fireEvent.click(within(item).getByRole('button', { name: '驳回' }));
    // 点驳回不直接调 api，只展开输入框
    expect(inboxActMock).not.toHaveBeenCalled();

    const input = within(item).getByLabelText('驳回反馈');
    const confirm = within(item).getByRole('button', { name: '确认驳回' }) as HTMLButtonElement;
    expect(confirm.disabled).toBe(true);

    fireEvent.change(input, { target: { value: '  需要补充单测  ' } });
    expect(confirm.disabled).toBe(false);

    fireEvent.click(confirm);
    await waitFor(() =>
      expect(inboxActMock).toHaveBeenCalledWith('g-accept', 'reject', '需要补充单测'),
    );
  });

  it('shows empty state when inbox has no items', async () => {
    setupStore({
      generated_at: '2026-12-31T08:00:00+00:00',
      counts: {
        awaiting_acceptance: 0,
        needs_attention: 0,
        recovered: 0,
        recent_completed: 0,
        total: 0,
      },
      awaiting_acceptance: [],
      needs_attention: [],
      recovered: [],
      recent_completed: [],
      recovery: null,
    });
    render(<GoalListPage />);
    fireEvent.click(screen.getByRole('tab', { name: /收件箱/ }));

    await waitFor(() => expect(loadInboxMock).toHaveBeenCalled());
    expect(screen.getByText(/收件箱为空/)).toBeTruthy();
  });
});
