// src/widgets/chat/progress/__tests__/useTaskTranscript.live.test.ts
// P2-Q: 实时输出流活跃时轮询降频（2s → 10s）+ 在飞刷新排队。
import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { TaskTranscriptResponse } from '../../../../shared/api/orchEvents';
import { orchRunControlClient } from '../../../../shared/api/orchRunControlClient';
import { useTaskTranscript } from '../useTaskTranscript';

vi.mock('../../../../shared/api/orchRunControlClient', () => ({
  orchRunControlClient: {
    getTaskTranscript: vi.fn(),
  },
}));

const getTaskTranscriptMock = vi.mocked(orchRunControlClient.getTaskTranscript);

function emptyResponse(): TaskTranscriptResponse {
  return { run_id: 'run-1', task_id: 't1', messages: [], next_seq: 0, has_more: false };
}

describe('useTaskTranscript — live polling cadence (P2-Q)', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    getTaskTranscriptMock.mockReset();
    getTaskTranscriptMock.mockResolvedValue(emptyResponse());
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('polls every 2s while live without streaming output', async () => {
    renderHook(() =>
      useTaskTranscript({ runId: 'run-1', taskId: 't1', enabled: true, live: true }),
    );
    await vi.advanceTimersByTimeAsync(0);
    const initial = getTaskTranscriptMock.mock.calls.length;
    await vi.advanceTimersByTimeAsync(2_000);
    expect(getTaskTranscriptMock.mock.calls.length).toBe(initial + 1);
  });

  it('downgrades polling to 10s when liveStreaming is active', async () => {
    renderHook(() =>
      useTaskTranscript({
        runId: 'run-1',
        taskId: 't1',
        enabled: true,
        live: true,
        liveStreaming: true,
      }),
    );
    await vi.advanceTimersByTimeAsync(0);
    const initial = getTaskTranscriptMock.mock.calls.length;
    // 2s/5s 不应触发（降频为 10s）
    await vi.advanceTimersByTimeAsync(5_000);
    expect(getTaskTranscriptMock.mock.calls.length).toBe(initial);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(getTaskTranscriptMock.mock.calls.length).toBe(initial + 1);
  });

  it('queues a refresh requested while a fetch is in flight', async () => {
    let resolveFirst!: (value: TaskTranscriptResponse) => void;
    getTaskTranscriptMock.mockReset();
    getTaskTranscriptMock.mockImplementationOnce(
      () =>
        new Promise<TaskTranscriptResponse>((resolve) => {
          resolveFirst = resolve;
        }),
    );
    getTaskTranscriptMock.mockResolvedValue(emptyResponse());

    const { result } = renderHook(() =>
      useTaskTranscript({ runId: 'run-1', taskId: 't1', enabled: true, live: false }),
    );
    // 首拉在飞 → refresh 请求被排队而非丢弃
    expect(getTaskTranscriptMock).toHaveBeenCalledTimes(1);
    act(() => {
      result.current.refresh();
    });
    expect(getTaskTranscriptMock).toHaveBeenCalledTimes(1);

    await act(async () => {
      resolveFirst(emptyResponse());
      await Promise.resolve();
    });
    expect(getTaskTranscriptMock).toHaveBeenCalledTimes(2);
  });
});
