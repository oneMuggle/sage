import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('../desktopInvoke', () => ({
  invoke: vi.fn(),
}));

import { invoke } from '../desktopInvoke';
import { scheduledClient } from '../scheduledClient';

const invokeMock = invoke as unknown as ReturnType<typeof vi.fn>;

describe('scheduledClient', () => {
  afterEach(() => {
    invokeMock.mockReset();
  });

  it('list() invokes scheduled_list_tasks and returns array', async () => {
    invokeMock.mockResolvedValueOnce([]);
    const result = await scheduledClient.list();
    expect(invokeMock).toHaveBeenCalledWith('scheduled_list_tasks', {});
    expect(result).toEqual([]);
  });

  it('create() posts scheduled_create_task payload', async () => {
    const fixture = {
      id: 'task-1',
      name: 'x',
      type: 'once' as const,
      schedule: { kind: 'once' as const, at: Date.now() + 60_000 },
      session_id: 's-1',
      content: 'hi',
      enabled: true,
      created_at: Date.now(),
    };
    invokeMock.mockResolvedValueOnce(fixture);
    await scheduledClient.create({
      name: 'x',
      type: 'once',
      schedule: { kind: 'once', at: Date.now() + 60_000 },
      session_id: 's-1',
      content: 'hi',
    });
    expect(invokeMock.mock.calls[0][0]).toBe('scheduled_create_task');
  });

  it('update() sends id and changes via invoke', async () => {
    invokeMock.mockResolvedValueOnce({});
    await scheduledClient.update('task-1', { enabled: false });
    expect(invokeMock.mock.calls[0][0]).toBe('scheduled_update_task');
    expect(invokeMock.mock.calls[0][1]).toEqual({ id: 'task-1', changes: { enabled: false } });
  });

  it('delete() sends id and resolves when invoke resolves', async () => {
    invokeMock.mockResolvedValueOnce(undefined);
    await scheduledClient.delete('task-1');
    expect(invokeMock.mock.calls[0][0]).toBe('scheduled_delete_task');
    expect(invokeMock.mock.calls[0][1]).toEqual({ id: 'task-1' });
  });

  it('runNow() invokes scheduled_run_task', async () => {
    invokeMock.mockResolvedValueOnce({});
    await scheduledClient.runNow('task-1');
    expect(invokeMock.mock.calls[0][0]).toBe('scheduled_run_task');
    expect(invokeMock.mock.calls[0][1]).toEqual({ id: 'task-1' });
  });

  it('doctor() invokes scheduled_doctor', async () => {
    invokeMock.mockResolvedValueOnce({ scheduler_started: true });
    const result = await scheduledClient.doctor();
    expect(invokeMock).toHaveBeenCalledWith('scheduled_doctor', {});
    expect(result.scheduler_started).toBe(true);
  });

  it('runs() forwards filters to scheduled_runs', async () => {
    invokeMock.mockResolvedValueOnce({ runs: [], count: 0 });
    await scheduledClient.runs({ limit: 5, task_kind: 'scheduled', state: 'failed' });
    expect(invokeMock).toHaveBeenCalledWith('scheduled_runs', {
      limit: 5,
      task_kind: 'scheduled',
      state: 'failed',
    });
  });

  it('occurrences() forwards params to scheduled_occurrences', async () => {
    invokeMock.mockResolvedValueOnce({ occurrences: [], count: 0 });
    await scheduledClient.occurrences({ task_id: 'task-1', limit: 10 });
    expect(invokeMock).toHaveBeenCalledWith('scheduled_occurrences', {
      task_id: 'task-1',
      limit: 10,
    });
  });

  it('propagates errors from invoke', async () => {
    invokeMock.mockRejectedValueOnce(new Error('boom'));
    await expect(scheduledClient.list()).rejects.toThrow('boom');
  });
});

describe('scheduledClient diagnostic formatters (Phase P113)', () => {
  it('formats scheduled task summary and JSON payload', async () => {
    const { formatScheduledTaskSummary, formatScheduledTaskJson } = await import(
      '../scheduledClient'
    );
    const task = {
      id: 'task-9',
      name: 'Daily Digest',
      type: 'once' as const,
      enabled: true,
      session_id: 'sess-9',
    };
    expect(formatScheduledTaskSummary(task)).toBe('task-9 · Daily Digest · once · enabled');
    const parsed = JSON.parse(formatScheduledTaskJson(task));
    expect(parsed).toEqual({
      schema: 'sage.shared.scheduled_task.v1',
      id: 'task-9',
      name: 'Daily Digest',
      type: 'once',
      enabled: true,
      sessionId: 'sess-9',
    });
  });
});
