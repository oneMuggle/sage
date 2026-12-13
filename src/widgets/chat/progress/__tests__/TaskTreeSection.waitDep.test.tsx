/** TaskTreeSection 等待依赖徽章测试（P1-3，2026-12-10）。 */
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { TaskBoardState } from '../../../../features/send-message/chatStreamStore';
import { TaskTreeSection } from '../TaskTreeSection';

const useSettingsMock = vi.hoisted(() => vi.fn());

vi.mock('../../../../features/manage-settings/useSettings', () => ({
  useSettings: useSettingsMock,
}));

useSettingsMock.mockReturnValue({
  settings: { orch: { runTokenBudget: 0 } },
  isLoading: false,
  loadSettings: vi.fn(),
  updateSettings: vi.fn(),
  resetSettings: vi.fn(),
});

function makeBoard(depStatus: string): TaskBoardState {
  return {
    runId: 'orch-wait-dep',
    plan: [
      { task_id: 't1', goal: 'g1', agent_id: 'primary' },
      { task_id: 't2', goal: 'g2', agent_id: 'primary', depends_on: ['t1'] },
    ] as TaskBoardState['plan'],
    statuses: {
      t1: {
        state: 'task_status',
        run_id: 'orch-wait-dep',
        task_id: 't1',
        status: depStatus,
        agent_id: 'primary',
        goal: 'g1',
        error: null,
        output_preview: null,
        retry_count: 0,
      },
      t2: {
        state: 'task_status',
        run_id: 'orch-wait-dep',
        task_id: 't2',
        status: 'queued',
        agent_id: 'primary',
        goal: 'g2',
        error: null,
        output_preview: null,
        retry_count: 0,
      },
    } as TaskBoardState['statuses'],
    dispatchedAt: Date.now(),
  };
}

describe('TaskTreeSection — waiting dependency badge (P1-3)', () => {
  it('shows which dependency a queued task is waiting for', () => {
    render(<TaskTreeSection board={makeBoard('running')} />);
    const badge = screen.getByTestId('task-tree-wait-dep-t2');
    expect(badge).toHaveTextContent('等待依赖: t1');
  });

  it('hides the badge once the dependency is terminal', () => {
    render(<TaskTreeSection board={makeBoard('done')} />);
    expect(screen.queryByTestId('task-tree-wait-dep-t2')).toBeNull();
  });
});
