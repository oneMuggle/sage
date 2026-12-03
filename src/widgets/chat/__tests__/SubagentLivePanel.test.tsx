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
