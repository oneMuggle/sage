// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import { useChatStreamStore } from '../../../features/send-message/chatStreamStore';
import { SubagentLivePanel } from '../SubagentLivePanel';

const SESSION = 'sess-1';

beforeEach(() => {
  useChatStreamStore.getState().resetAll();
});

afterEach(() => {
  cleanup();
  useChatStreamStore.getState().resetAll();
});

describe('SubagentLivePanel agent dot', () => {
  it('groups running subagents by agent with counts', () => {
    useChatStreamStore.getState().startStream(SESSION, 'm1');
    const status = (taskId: string, agentId: string) => ({
      state: 'task_status' as const,
      run_id: 'r1',
      task_id: taskId,
      status: 'running' as const,
      agent_id: agentId,
      goal: 'g',
      error: null,
      output_preview: null,
    });
    useChatStreamStore.getState().setTaskBoard(SESSION, {
      runId: 'r1',
      plan: [
        { task_id: 't1', agent_id: 'coder', goal: 'g1' },
        { task_id: 't2', agent_id: 'coder', goal: 'g2' },
        { task_id: 't3', agent_id: 'writer', goal: 'g3' },
      ],
      statuses: {
        t1: status('t1', 'coder'),
        t2: status('t2', 'coder'),
        t3: status('t3', 'writer'),
      },
      live: {
        t1: { liveStep: '读代码', waitingApproval: null, events: [] },
        t2: { liveStep: '写测试', waitingApproval: null, events: [] },
        t3: { liveStep: '写文档', waitingApproval: null, events: [] },
      },
    } as never);

    render(<SubagentLivePanel sessionId={SESSION} />);

    expect(screen.getByText(/2 个 agent/)).toBeInTheDocument();
    expect(screen.getAllByTestId('subagent-live-agent-group')).toHaveLength(2);
    expect(screen.getByTestId('subagent-live-agent-count')).toHaveTextContent('×2');
    expect(screen.getAllByTestId('subagent-live-agent-task')).toHaveLength(2);
    expect(screen.getByText('写文档')).toBeInTheDocument();
  });

  it('renders agent dot per row with color from agent_id', () => {
    // Seed streaming state so isLoading = true (streaming !== null && state !== 'done')
    useChatStreamStore.getState().startStream(SESSION, 'm1');

    // Seed taskBoard with a running task that has live data
    useChatStreamStore.getState().setTaskBoard(SESSION, {
      runId: 'r1',
      plan: [{ task_id: 't1', agent_id: 'coder', goal: 'implement feature' }],
      statuses: {
        t1: {
          state: 'task_status',
          run_id: 'r1',
          task_id: 't1',
          status: 'running',
          agent_id: 'coder',
          goal: 'implement feature',
          error: null,
          output_preview: null,
        },
      },
      live: {
        t1: {
          liveStep: 'Reading files...',
          waitingApproval: null,
          events: [],
        },
      },
    } as never);

    render(<SubagentLivePanel sessionId={SESSION} />);
    const dots = screen.getAllByTestId('agent-dot');
    expect(dots.length).toBeGreaterThan(0);
  });
});
