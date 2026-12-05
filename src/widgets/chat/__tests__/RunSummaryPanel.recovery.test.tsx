// @vitest-environment jsdom
/** RunSummaryPanel 失败恢复动作 chips 测试（编排闭环 M14）。 */
import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { useChangesListStore } from '../../../features/changes/changesListStore';
import type { TaskBoardState } from '../../../features/send-message/chatStreamStore';
import { useChatStreamStore } from '../../../features/send-message/chatStreamStore';
import { RunSummaryPanel } from '../RunSummaryPanel';

const SESSION = 'sess-recovery';
const MSG = 'msg-recovery';

function seedBoard(overrides: Partial<TaskBoardState> = {}) {
  const board: TaskBoardState = {
    runId: 'run-1',
    plan: [{ task_id: 't1', agent_id: 'writer', goal: 'G1' }],
    statuses: {},
    dispatchedAt: Date.now(),
    ...overrides,
  };
  const store = useChatStreamStore.getState();
  store.startStream(SESSION, MSG);
  store.setStreamingMeta(SESSION, MSG, {
    state: 'done',
    currentAgentId: null,
    iteration: 1,
  });
  store.setTaskBoard(SESSION, board);
}

beforeEach(() => {
  useChatStreamStore.setState({ sessions: {} } as never);
  useChangesListStore.setState({ bySession: {}, errors: {}, loadingBy: {} } as never);
  useChangesListStore.setState({ fetch: vi.fn().mockResolvedValue(undefined) } as never);
});

describe('RunSummaryPanel recovery actions', () => {
  it('renders action chips and retry triggers callback', () => {
    seedBoard({
      statuses: {
        t1: {
          state: 'task_status',
          run_id: 'run-1',
          task_id: 't1',
          status: 'failed',
          agent_id: 'writer',
          goal: 'G1',
          error: 'subtask timed out',
          output_preview: null,
          failure_class: 'timeout',
          recovery_actions: [
            { action: 'retry', label: '重试该任务' },
            { action: 'skip', label: '跳过该任务' },
          ],
        },
      },
    });
    const onRerun = vi.fn();
    render(<RunSummaryPanel sessionId={SESSION} onRerunFailed={onRerun} />);
    expect(screen.getByTestId('run-summary-recovery')).toBeInTheDocument();
    fireEvent.click(screen.getByText('重试该任务'));
    expect(onRerun).toHaveBeenCalledTimes(1);
    // 非重试动作只是展示，不触发回调。
    fireEvent.click(screen.getByText('跳过该任务'));
    expect(onRerun).toHaveBeenCalledTimes(1);
  });

  it('omits recovery row when no actions present', () => {
    seedBoard({
      statuses: {
        t1: {
          state: 'task_status',
          run_id: 'run-1',
          task_id: 't1',
          status: 'failed',
          agent_id: 'writer',
          goal: 'G1',
          error: 'boom',
          output_preview: null,
        },
      },
    });
    render(<RunSummaryPanel sessionId={SESSION} onRerunFailed={vi.fn()} />);
    expect(screen.queryByTestId('run-summary-recovery')).not.toBeInTheDocument();
  });
});
