import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../../shared/api/scheduledClient', () => ({
  scheduledClient: {
    doctor: vi.fn(),
    runs: vi.fn(),
    occurrences: vi.fn(),
    leader: vi.fn(),
  },
}));

import { scheduledClient } from '../../../shared/api/scheduledClient';
import { I18nProvider } from '../../../shared/lib/i18n';
import { ScheduledDiagnostics } from '../ScheduledDiagnostics';

const doctorMock = scheduledClient.doctor as unknown as ReturnType<typeof vi.fn>;
const runsMock = scheduledClient.runs as unknown as ReturnType<typeof vi.fn>;
const occurrencesMock = scheduledClient.occurrences as unknown as ReturnType<typeof vi.fn>;
const leaderMock = scheduledClient.leader as unknown as ReturnType<typeof vi.fn>;

const nowIso = new Date('2026-12-05T12:00:00Z').toISOString();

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
}

describe('ScheduledDiagnostics', () => {
  afterEach(() => {
    doctorMock.mockReset();
    runsMock.mockReset();
    occurrencesMock.mockReset();
    leaderMock.mockReset();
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
});
