// DeliveryDrawerHost 批次 2E：作业输出 / 闲时详情抽屉挂载测试
import { render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../../shared/api/jobsApi', () => ({
  jobsApi: { output: vi.fn(), cancel: vi.fn(), list: vi.fn() },
}));
vi.mock('../../../shared/api/offPeakApi', () => ({
  offPeakApi: { cancel: vi.fn(), listAll: vi.fn() },
}));

import { useTaskCenterStore } from '../../../features/task-center/taskCenterStore';
import { resetUnifiedTaskStore } from '../../../features/task-center/unifiedTaskStore';
import { jobsApi } from '../../../shared/api/jobsApi';
import { I18nProvider } from '../../../shared/lib/i18n';
import { DeliveryDrawerHost } from '../DeliveryDrawerHost';

const outputMock = jobsApi.output as unknown as ReturnType<typeof vi.fn>;

const renderHost = () =>
  render(
    <I18nProvider defaultLocale="zh">
      <DeliveryDrawerHost />
    </I18nProvider>,
  );

beforeEach(() => {
  outputMock.mockReset();
  outputMock.mockResolvedValue({ status: 'running', lines: [], next_offset: 0, eof: true });
  resetUnifiedTaskStore();
  useTaskCenterStore.setState({
    delivery: null,
    shellStream: null,
    jobOutput: null,
    offPeakDetail: null,
  });
});

afterEach(() => {
  useTaskCenterStore.setState({
    delivery: null,
    shellStream: null,
    jobOutput: null,
    offPeakDetail: null,
  });
  resetUnifiedTaskStore();
});

describe('DeliveryDrawerHost · 批次 2E 抽屉挂载', () => {
  it('jobOutput 状态渲染作业输出抽屉', () => {
    useTaskCenterStore.setState({ jobOutput: 'j1' });
    renderHost();
    expect(screen.getByTestId('job-output-drawer')).toBeTruthy();
  });

  it('offPeakDetail 状态渲染闲时详情抽屉（任务缺失时兜底）', () => {
    useTaskCenterStore.setState({ offPeakDetail: 'o1' });
    renderHost();
    expect(screen.getByTestId('off-peak-detail-drawer')).toBeTruthy();
    expect(screen.getByTestId('off-peak-detail-missing')).toBeTruthy();
  });

  it('无状态时不渲染两个新抽屉', () => {
    renderHost();
    expect(screen.queryByTestId('job-output-drawer')).toBeNull();
    expect(screen.queryByTestId('off-peak-detail-drawer')).toBeNull();
  });

  it('抽屉互斥：打开 jobOutput 清空其他抽屉状态', () => {
    useTaskCenterStore.setState({ shellStream: 'sh-1', offPeakDetail: 'o1' });
    useTaskCenterStore.getState().openJobOutput('j1');
    const state = useTaskCenterStore.getState();
    expect(state.jobOutput).toBe('j1');
    expect(state.shellStream).toBeNull();
    expect(state.offPeakDetail).toBeNull();
    expect(state.delivery).toBeNull();
  });
});
