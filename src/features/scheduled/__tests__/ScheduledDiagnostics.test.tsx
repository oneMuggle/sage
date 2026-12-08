import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../../shared/api/scheduledClient', () => ({
  scheduledClient: {
    doctor: vi.fn(),
    runs: vi.fn(),
    occurrences: vi.fn(),
    leader: vi.fn(),
  },
}));

// 批次 2E X3: 任务健康聚合视图
vi.mock('../../../shared/api/tasksHealthApi', () => ({
  tasksHealthApi: { get: vi.fn() },
}));

import { scheduledClient } from '../../../shared/api/scheduledClient';
import { tasksHealthApi } from '../../../shared/api/tasksHealthApi';
import { I18nProvider } from '../../../shared/lib/i18n';
import { ScheduledDiagnostics } from '../ScheduledDiagnostics';

const doctorMock = scheduledClient.doctor as unknown as ReturnType<typeof vi.fn>;
const runsMock = scheduledClient.runs as unknown as ReturnType<typeof vi.fn>;
const occurrencesMock = scheduledClient.occurrences as unknown as ReturnType<typeof vi.fn>;
const leaderMock = scheduledClient.leader as unknown as ReturnType<typeof vi.fn>;
const healthMock = tasksHealthApi.get as unknown as ReturnType<typeof vi.fn>;

const nowIso = new Date('2026-12-05T12:00:00Z').toISOString();

function healthSnapshot() {
  return {
    generated_at: nowIso,
    jobs: {
      available: true,
      total: 2,
      counts_by_status: { running: 1, stalled: 1 },
      running: 1,
      queued: 0,
      stalled: 1,
      lost: 0,
      stalled_jobs: [
        {
          job_id: 'j1',
          label: '后台调研',
          progress_age_s: 900,
          stall_reason: 'no_progress',
        },
      ],
    },
    off_peak: {
      available: true,
      total: 1,
      counts_by_status: { queued: 1 },
      running: 0,
      queued: 1,
      waiting_by_reason: {},
    },
    goals: {
      available: true,
      total: 1,
      counts_by_status: { active: 1 },
      active: [
        {
          goal_id: 'g1',
          name: '周报目标',
          status: 'active',
          current_round: 3,
          revision: 2,
          status_reason: null,
          wait_on: null,
        },
      ],
    },
    scheduled: {
      available: true,
      total_tasks: 2,
      enabled_tasks: 2,
      missed: 1,
      expired: 0,
      occurrences: { completed: 5 },
      leader: { is_holder: true },
    },
    notifications: { available: true, pending_total: 4, counts_by_kind: { job_done: 4 } },
  };
}

function primeMocks() {
  doctorMock.mockResolvedValue({
    scheduler_started: true,
    executor_injected: true,
    total_tasks: 3,
    enabled_tasks: 2,
    disabled_tasks: 1,
    apscheduler_jobs: 2,
    misfire_log: [
      { task_id: 't1', task_name: '检查', at: nowIso, overdue_ms: 1000, action: 'skip' },
    ],
    claim_failures: [],
    next_fires: [{ task_id: 't1', task_name: '检查', next_run: nowIso, in_next_5m: true }],
    consecutive_failures_snapshot: { t1: 2 },
    currently_running: [],
    recent_occurrences: [],
    occurrence_status_counts: { completed: 4, skipped: 1 },
  });
  runsMock.mockResolvedValue({
    runs: [
      {
        id: 'run-1',
        task_kind: 'scheduled',
        task_name: '检查',
        state: 'completed',
        started_at: nowIso,
      },
    ],
    count: 1,
  });
  occurrencesMock.mockResolvedValue({
    occurrences: [
      {
        run_id: 't1:1000',
        task_id: 't1',
        scheduled_at: 1000,
        status: 'completed',
        attempt: 1,
        created_at: nowIso,
        updated_at: nowIso,
        finished_at: nowIso,
      },
    ],
    count: 1,
  });
  leaderMock.mockResolvedValue({
    lease: {
      lease_name: 'scheduler',
      holder_id: 'test-host:1:abcd1234',
      heartbeat_at: nowIso,
      expires_at: nowIso,
      is_expired: false,
      is_holder: true,
      instance_id: 'test-host:1:abcd1234',
    },
  });
  healthMock.mockResolvedValue(healthSnapshot());
}

describe('ScheduledDiagnostics', () => {
  beforeEach(() => {
    // 健康视图默认可用；个别用例显式改为失败
    healthMock.mockResolvedValue(healthSnapshot());
  });

  afterEach(() => {
    doctorMock.mockReset();
    runsMock.mockReset();
    occurrencesMock.mockReset();
    leaderMock.mockReset();
    healthMock.mockReset();
  });

  it('does not fetch until expanded', () => {
    render(
      <I18nProvider>
        <ScheduledDiagnostics />
      </I18nProvider>,
    );

    expect(screen.getByTestId('scheduled-diagnostics')).toBeTruthy();
    expect(screen.queryByTestId('scheduled-diagnostics-panel')).toBeNull();
    expect(doctorMock).not.toHaveBeenCalled();
  });

  it('loads doctor/runs/occurrences when expanded', async () => {
    primeMocks();
    render(
      <I18nProvider>
        <ScheduledDiagnostics />
      </I18nProvider>,
    );

    fireEvent.click(screen.getByTestId('scheduled-diagnostics-toggle'));

    await waitFor(() => expect(doctorMock).toHaveBeenCalledTimes(1));
    expect(runsMock).toHaveBeenCalledWith({ limit: 20, task_kind: 'scheduled' });
    expect(occurrencesMock).toHaveBeenCalledWith({ limit: 20 });

    expect(await screen.findByText('已启动')).toBeTruthy();
    expect(screen.getByText(/最近槽位 \(occurrence\)/)).toBeTruthy();
    expect(screen.getAllByText('completed').length).toBeGreaterThan(0);
    expect(screen.getByText('scheduled/检查')).toBeTruthy();
  });

  it('shows an error and retries on refresh', async () => {
    runsMock.mockResolvedValue({ runs: [], count: 0 });
    occurrencesMock.mockResolvedValue({ occurrences: [], count: 0 });
    doctorMock.mockRejectedValueOnce(new Error('boom'));
    render(
      <I18nProvider>
        <ScheduledDiagnostics />
      </I18nProvider>,
    );

    fireEvent.click(screen.getByTestId('scheduled-diagnostics-toggle'));

    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(screen.getByText(/boom/)).toBeTruthy();

    primeMocks();
    fireEvent.click(screen.getByTestId('scheduled-diagnostics-refresh'));

    await waitFor(() => expect(doctorMock).toHaveBeenCalledTimes(2));
    expect(await screen.findByText('已启动')).toBeTruthy();
  });

  it('渲染任务健康聚合视图（批次 2E X3）', async () => {
    primeMocks();
    render(
      <I18nProvider>
        <ScheduledDiagnostics />
      </I18nProvider>,
    );

    fireEvent.click(screen.getByTestId('scheduled-diagnostics-toggle'));

    await waitFor(() => expect(healthMock).toHaveBeenCalledTimes(1));
    expect(await screen.findByTestId('tasks-health-section')).toBeTruthy();
    expect(screen.getByText('任务系统健康')).toBeTruthy();
    // 卡死作业表 + 活跃目标表
    expect(screen.getByText('卡死作业')).toBeTruthy();
    expect(screen.getByText('后台调研')).toBeTruthy();
    expect(screen.getByText('900s')).toBeTruthy();
    expect(screen.getByText('活跃目标')).toBeTruthy();
    expect(screen.getByText('周报目标')).toBeTruthy();
  });

  it('健康聚合请求失败不拖垮其余诊断', async () => {
    primeMocks();
    healthMock.mockRejectedValueOnce(new Error('health down'));
    render(
      <I18nProvider>
        <ScheduledDiagnostics />
      </I18nProvider>,
    );

    fireEvent.click(screen.getByTestId('scheduled-diagnostics-toggle'));

    // 面板正常渲染 doctor 内容，仅健康 section 缺省，且不抛整面板 error
    expect(await screen.findByText('已启动')).toBeTruthy();
    expect(screen.queryByTestId('tasks-health-section')).toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
  });
});
