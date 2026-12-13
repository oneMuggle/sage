// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import { displayModeStore } from '../../../features/chat/displayMode/displayModeStore';
import { useChatStreamStore } from '../../../features/send-message/chatStreamStore';
import type { SubagentLiveEvent } from '../../../shared/api/types';
import { SubagentLivePanel } from '../SubagentLivePanel';

const SESSION = 'sess-1';

beforeEach(() => {
  useChatStreamStore.getState().resetAll();
});

afterEach(() => {
  cleanup();
  useChatStreamStore.getState().resetAll();
  displayModeStore.clearAll();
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

describe('SubagentLivePanel 活动投影（P2-1）', () => {
  const runningStatus = {
    state: 'task_status',
    run_id: 'r1',
    task_id: 't1',
    status: 'running',
    agent_id: 'coder',
    goal: 'g1',
    error: null,
    output_preview: null,
  };
  const liveEvent = (phase: SubagentLiveEvent['phase'], extra: Record<string, unknown> = {}) => ({
    state: 'subagent_event',
    run_id: 'r1',
    task_id: 't1',
    agent_id: 'coder',
    goal: 'g1',
    phase,
    ts: 1,
    ...extra,
  });

  it('渲染配对后的活动行（完成+耗时、等待审批）', () => {
    useChatStreamStore.getState().startStream(SESSION, 'm1');
    useChatStreamStore.getState().setTaskBoard(SESSION, {
      runId: 'r1',
      plan: [{ task_id: 't1', agent_id: 'coder', goal: 'g1' }],
      statuses: { t1: runningStatus },
      live: {
        t1: {
          liveStep: '⏳ 等待审批: write_file',
          waitingApproval: 'write_file',
          events: [
            liveEvent('tool_call', { tool_name: 'read_file', tool_call_id: 'c1' }),
            liveEvent('tool_result', {
              tool_name: 'read_file',
              tool_call_id: 'c1',
              duration_ms: 250,
              preview: '文件内容',
            }),
            liveEvent('approval_requested', { tool_name: 'write_file' }),
          ],
        },
      },
    } as never);

    render(<SubagentLivePanel sessionId={SESSION} />);

    const items = screen.getAllByTestId('subagent-activity-item');
    // tool_call + tool_result 配对为一条完成态 + 一条等待审批 = 2 条活动
    expect(items).toHaveLength(2);
    expect(screen.getAllByTestId('subagent-activity-completed')).toHaveLength(1);
    expect(screen.getByTestId('subagent-activity-waiting')).toBeInTheDocument();
    expect(screen.getByText('250ms')).toBeInTheDocument();
    expect(screen.getByText('read_file')).toBeInTheDocument();
  });
});

describe('SubagentLivePanel 活动状态渲染（P2-1）', () => {
  it('错误态 glyph 与秒级耗时', () => {
    useChatStreamStore.getState().startStream(SESSION, 'm1');
    useChatStreamStore.getState().setTaskBoard(SESSION, {
      runId: 'r1',
      plan: [{ task_id: 't1', agent_id: 'coder', goal: 'g1' }],
      statuses: {
        t1: {
          state: 'task_status',
          run_id: 'r1',
          task_id: 't1',
          status: 'running',
          agent_id: 'coder',
          goal: 'g1',
          error: null,
          output_preview: null,
        },
      },
      live: {
        t1: {
          liveStep: '完成',
          waitingApproval: null,
          events: [
            {
              state: 'subagent_event',
              run_id: 'r1',
              task_id: 't1',
              agent_id: 'coder',
              goal: 'g1',
              phase: 'tool_call',
              tool_name: 'bash',
              tool_call_id: 'c9',
              ts: 1,
            },
            {
              state: 'subagent_event',
              run_id: 'r1',
              task_id: 't1',
              agent_id: 'coder',
              goal: 'g1',
              phase: 'tool_result',
              tool_name: 'bash',
              tool_call_id: 'c9',
              is_error: true,
              duration_ms: 1200,
              ts: 2,
            },
          ],
        },
      },
    } as never);

    render(<SubagentLivePanel sessionId={SESSION} />);
    expect(screen.getByTestId('subagent-activity-error')).toBeInTheDocument();
    expect(screen.getByText('1.2s')).toBeInTheDocument();
  });
});

describe('SubagentLivePanel 展示档位（P2-3）', () => {
  it('result 档隐藏活动明细列表（组头最新一步保留）', () => {
    displayModeStore.setSession(SESSION, 'result');
    useChatStreamStore.getState().startStream(SESSION, 'm1');
    useChatStreamStore.getState().setTaskBoard(SESSION, {
      runId: 'r1',
      plan: [{ task_id: 't1', agent_id: 'coder', goal: 'g1' }],
      statuses: {
        t1: {
          state: 'task_status',
          run_id: 'r1',
          task_id: 't1',
          status: 'running',
          agent_id: 'coder',
          goal: 'g1',
          error: null,
          output_preview: null,
        },
      },
      live: {
        t1: {
          liveStep: '完成 read_file',
          waitingApproval: null,
          events: [
            {
              state: 'subagent_event',
              run_id: 'r1',
              task_id: 't1',
              agent_id: 'coder',
              goal: 'g1',
              phase: 'tool_result',
              tool_name: 'read_file',
              tool_call_id: 'c1',
              ts: 1,
            },
          ],
        },
      },
    } as never);

    render(<SubagentLivePanel sessionId={SESSION} />);
    expect(screen.getByTestId('subagent-live-panel')).toBeInTheDocument();
    expect(screen.queryByTestId('subagent-live-activities')).toBeNull();
    expect(screen.queryByTestId('subagent-activity-item')).toBeNull();
    expect(screen.getByText('完成 read_file')).toBeInTheDocument();
  });
});
