// JobOutputDrawer 测试（批次 2E：作业输出抽屉 —— 尾部 / 增量双模式）
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../../shared/api/jobsApi', () => ({
  jobsApi: { output: vi.fn(), cancel: vi.fn(), list: vi.fn() },
}));

import { useTaskCenterStore } from '../../../features/task-center/taskCenterStore';
import {
  resetUnifiedTaskStore,
  useUnifiedTaskStore,
} from '../../../features/task-center/unifiedTaskStore';
import { jobsApi } from '../../../shared/api/jobsApi';
import { I18nProvider } from '../../../shared/lib/i18n';
import { JobOutputDrawer } from '../JobOutputDrawer';

const outputMock = jobsApi.output as unknown as ReturnType<typeof vi.fn>;
const cancelMock = jobsApi.cancel as unknown as ReturnType<typeof vi.fn>;
const listMock = jobsApi.list as unknown as ReturnType<typeof vi.fn>;

const chunk = (over: Record<string, unknown> = {}) => ({
  status: 'running',
  lines: [] as string[],
  next_offset: 0,
  eof: true,
  ...over,
});

const renderDrawer = () =>
  render(
    <I18nProvider defaultLocale="zh">
      <JobOutputDrawer jobId="j1" />
    </I18nProvider>,
  );

beforeEach(() => {
  outputMock.mockReset();
  cancelMock.mockReset();
  listMock.mockReset();
  listMock.mockResolvedValue([]);
  resetUnifiedTaskStore();
  useUnifiedTaskStore.setState({
    jobs: [
      {
        job_id: 'j1',
        kind: 'agent',
        label: '后台调研',
        owner_session_id: 's1',
        status: 'running',
        started_at: '2026-12-05T10:00:00Z',
        elapsed_ms: 1200,
      },
    ],
  });
  useTaskCenterStore.setState({ jobOutput: 'j1' });
});

afterEach(() => {
  useTaskCenterStore.setState({ jobOutput: null });
  resetUnifiedTaskStore();
});

describe('JobOutputDrawer', () => {
  it('无文件游标时保持 tail 模式：整段替换而非追加', async () => {
    outputMock
      .mockResolvedValueOnce(chunk({ lines: ['a'] }))
      .mockResolvedValueOnce(chunk({ lines: ['a', 'c'] }));
    renderDrawer();

    await waitFor(() => expect(screen.getByTestId('job-output-body').textContent).toBe('a'));
    // 第二轮轮询（2s 后）仍不带 offset，内容整段替换
    await waitFor(() => expect(screen.getByTestId('job-output-body').textContent).toBe('a\nc'), {
      timeout: 3500,
    });
    expect(outputMock.mock.calls[1]).toEqual(['j1', { lines: 300 }]);
  });

  it('next_offset>0 转 offset 增量追加，终态后停止轮询', async () => {
    outputMock
      .mockResolvedValueOnce(chunk({ lines: ['a'], next_offset: 7 }))
      .mockResolvedValueOnce(chunk({ lines: ['b'], next_offset: 9, status: 'completed' }));
    renderDrawer();

    await waitFor(() => expect(screen.getByTestId('job-output-body').textContent).toBe('a'));
    await waitFor(() => expect(screen.getByTestId('job-output-body').textContent).toBe('a\nb'), {
      timeout: 3500,
    });
    expect(outputMock.mock.calls[1]).toEqual(['j1', { offset: 7 }]);
    // completed 是终态：再等一轮不应发起新请求
    const calls = outputMock.mock.calls.length;
    await new Promise((resolve) => setTimeout(resolve, 2200));
    expect(outputMock.mock.calls.length).toBe(calls);
  });

  it('lossy 标志展示截断提示', async () => {
    outputMock.mockResolvedValueOnce(chunk({ lines: ['x'], lossy: true, status: 'completed' }));
    renderDrawer();
    expect(await screen.findByTestId('job-output-lossy')).toBeTruthy();
  });

  it('运行中可终止作业', async () => {
    outputMock.mockResolvedValueOnce(chunk({ lines: ['x'] }));
    cancelMock.mockResolvedValue(undefined);
    renderDrawer();
    fireEvent.click(await screen.findByTestId('job-output-terminate'));
    await waitFor(() => expect(cancelMock).toHaveBeenCalledWith('j1'));
  });

  it('终态隐藏终止按钮', async () => {
    outputMock.mockResolvedValueOnce(chunk({ lines: ['x'], status: 'completed' }));
    renderDrawer();
    await screen.findByTestId('job-output-body');
    expect(screen.queryByTestId('job-output-terminate')).toBeNull();
  });

  it('关闭按钮清空 jobOutput 抽屉状态', async () => {
    outputMock.mockResolvedValueOnce(chunk({ lines: [], status: 'completed' }));
    renderDrawer();
    await screen.findByText('暂无输出');
    fireEvent.click(screen.getByTestId('job-output-close'));
    expect(useTaskCenterStore.getState().jobOutput).toBeNull();
  });
});
