// OffPeakDetailDrawer 测试（批次 2E：闲时任务详情抽屉）
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../../shared/api/offPeakApi', () => ({
  offPeakApi: { cancel: vi.fn(), listAll: vi.fn() },
}));

import { useTaskCenterStore } from '../../../features/task-center/taskCenterStore';
import {
  resetUnifiedTaskStore,
  useUnifiedTaskStore,
} from '../../../features/task-center/unifiedTaskStore';
import { offPeakApi } from '../../../shared/api/offPeakApi';
import { I18nProvider } from '../../../shared/lib/i18n';
import { OffPeakDetailDrawer } from '../OffPeakDetailDrawer';

const cancelMock = offPeakApi.cancel as unknown as ReturnType<typeof vi.fn>;
const listAllMock = offPeakApi.listAll as unknown as ReturnType<typeof vi.fn>;

const task = {
  task_id: 'o1',
  session_id: 's1',
  title: '整理笔记',
  prompt: '汇总本周笔记',
  status: 'queued' as const,
  idle_level_required: 'deep',
  created_at: '2026-12-05T10:00:00Z',
  started_at: null,
  completed_at: null,
  error: null,
  resume_session: false,
  retry_count: 0,
  max_retries: 3,
  wait_reason: 'idle_level_below',
  queue_position: 2,
  next_eligible_at: null,
  next_retry_at: null,
};

const renderDrawer = (taskId = 'o1') =>
  render(
    <I18nProvider defaultLocale="zh">
      <OffPeakDetailDrawer taskId={taskId} />
    </I18nProvider>,
  );

beforeEach(() => {
  cancelMock.mockReset();
  listAllMock.mockReset();
  listAllMock.mockResolvedValue([task]);
  resetUnifiedTaskStore();
  useUnifiedTaskStore.setState({ offPeakTasks: [task] });
  useTaskCenterStore.setState({ offPeakDetail: 'o1' });
});

afterEach(() => {
  useTaskCenterStore.setState({ offPeakDetail: null });
  resetUnifiedTaskStore();
});

describe('OffPeakDetailDrawer', () => {
  it('渲染任务字段、等待原因与队列位次', () => {
    renderDrawer();
    expect(screen.getByText(/闲时任务详情/)).toBeTruthy();
    expect(screen.getByText('deep')).toBeTruthy();
    expect(screen.getByText('0/3')).toBeTruthy();
    expect(screen.getByText('idle_level_below')).toBeTruthy();
    expect(screen.getByText('队列位次')).toBeTruthy();
    expect(screen.getByText('2')).toBeTruthy();
    expect(screen.getByText('s1')).toBeTruthy();
    expect(screen.getByText('汇总本周笔记')).toBeTruthy();
    expect(screen.getByTestId('off-peak-detail-cancel')).toBeTruthy();
  });

  it('取消按钮调 offPeakApi.cancel 并刷新列表', async () => {
    cancelMock.mockResolvedValue(undefined);
    renderDrawer();
    fireEvent.click(screen.getByTestId('off-peak-detail-cancel'));
    await waitFor(() => expect(cancelMock).toHaveBeenCalledWith('o1'));
    await waitFor(() => expect(listAllMock).toHaveBeenCalled());
  });

  it('任务不在列表中时展示兜底文案', () => {
    renderDrawer('missing');
    expect(screen.getByTestId('off-peak-detail-missing')).toBeTruthy();
    expect(screen.queryByTestId('off-peak-detail-cancel')).toBeNull();
  });

  it('终态任务隐藏取消按钮', () => {
    useUnifiedTaskStore.setState({
      offPeakTasks: [
        { ...task, status: 'completed' as const, completed_at: '2026-12-05T11:00:00Z' },
      ],
    });
    renderDrawer();
    expect(screen.queryByTestId('off-peak-detail-cancel')).toBeNull();
  });

  it('关闭按钮清空 offPeakDetail 抽屉状态', () => {
    renderDrawer();
    fireEvent.click(screen.getByTestId('off-peak-detail-close'));
    expect(useTaskCenterStore.getState().offPeakDetail).toBeNull();
  });

  it('失败分类徽标：dead_letter 展示死信提示', () => {
    useUnifiedTaskStore.setState({
      offPeakTasks: [
        {
          ...task,
          status: 'failed' as const,
          error: 'boom',
          failure_kind: 'dead_letter' as const,
        },
      ],
    });
    renderDrawer();
    expect(screen.getByText('失败分类')).toBeTruthy();
    expect(screen.getByTestId('off-peak-failure-kind').textContent).toContain('死信');
  });

  it('失败分类徽标：permanent 展示配置/凭证提示', () => {
    useUnifiedTaskStore.setState({
      offPeakTasks: [
        {
          ...task,
          status: 'failed' as const,
          error: 'invalid api key',
          failure_kind: 'permanent' as const,
        },
      ],
    });
    renderDrawer();
    expect(screen.getByTestId('off-peak-failure-kind').textContent).toContain('永久失败');
  });

  it('无 failure_kind 时不渲染失败分类', () => {
    renderDrawer();
    expect(screen.queryByTestId('off-peak-failure-kind')).toBeNull();
  });
});
