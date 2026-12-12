// @vitest-environment jsdom
/**
 * 委派工具卡 → 子代理活动嵌套树组件单测（P2-2，2026-12-12）。
 */
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import { displayModeStore } from '../../../features/chat/displayMode/displayModeStore';
import { useChatStreamStore } from '../../../features/send-message/chatStreamStore';
import type { SubagentLiveEvent } from '../../../shared/api/types';
import { DelegateSubagentTree } from '../DelegateSubagentTree';

const SESSION = 'sess-tree';

function liveEvent(phase: SubagentLiveEvent['phase'], extra: Record<string, unknown> = {}) {
  return {
    state: 'subagent_event',
    run_id: 'r1',
    task_id: 't1',
    agent_id: 'coder',
    goal: 'g',
    phase,
    ts: 1,
    ...extra,
  };
}

function seedBoard(
  plan: Array<{ task_id: string; agent_id: string; goal: string }>,
  live: Record<string, unknown>,
) {
  useChatStreamStore.getState().startStream(SESSION, 'm1');
  useChatStreamStore.getState().setTaskBoard(SESSION, {
    runId: 'r1',
    plan,
    statuses: {},
    live,
  } as never);
}

beforeEach(() => {
  useChatStreamStore.getState().resetAll();
});

afterEach(() => {
  cleanup();
  useChatStreamStore.getState().resetAll();
  displayModeStore.clearAll();
});

describe('DelegateSubagentTree', () => {
  it('默认折叠显示摘要；展开后只展示本委派的子任务与活动', () => {
    seedBoard(
      [
        { task_id: 't1', agent_id: 'coder', goal: '写代码' },
        { task_id: 't2', agent_id: 'writer', goal: '写文档' },
        { task_id: 't3', agent_id: 'coder', goal: '别的委派' },
      ],
      {
        t1: {
          liveStep: '完成',
          waitingApproval: null,
          events: [
            liveEvent('tool_call', {
              task_id: 't1',
              parent_tool_call_id: 'call-1',
              tool_name: 'read_file',
              tool_call_id: 'c1',
              ts: 1,
            }),
            liveEvent('tool_result', {
              task_id: 't1',
              parent_tool_call_id: 'call-1',
              tool_name: 'read_file',
              tool_call_id: 'c1',
              duration_ms: 120,
              ts: 2,
            }),
          ],
        },
        t2: {
          liveStep: '等待审批',
          waitingApproval: 'write_file',
          events: [
            liveEvent('approval_requested', {
              task_id: 't2',
              agent_id: 'writer',
              parent_tool_call_id: 'call-1',
              tool_name: 'write_file',
              ts: 3,
            }),
          ],
        },
        t3: {
          liveStep: '执行中',
          waitingApproval: null,
          events: [
            liveEvent('tool_call', {
              task_id: 't3',
              parent_tool_call_id: 'call-2',
              tool_name: 'bash',
              tool_call_id: 'c9',
              ts: 4,
            }),
          ],
        },
      },
    );

    render(<DelegateSubagentTree parentToolCallId="call-1" sessionId={SESSION} />);

    expect(screen.getByTestId('delegate-tree')).toBeInTheDocument();
    expect(screen.getByText(/子代理 ×2/)).toBeInTheDocument();
    // t1 观察中（observing 属于 live），t2 等待审批不计 live
    expect(screen.getByText('1 进行中')).toBeInTheDocument();
    // 折叠态不渲染任务行
    expect(screen.queryByTestId('delegate-tree-task-t1')).toBeNull();

    fireEvent.click(screen.getByTestId('delegate-tree-toggle'));

    expect(screen.getByTestId('delegate-tree-task-t1')).toBeInTheDocument();
    expect(screen.getByTestId('delegate-tree-task-t2')).toBeInTheDocument();
    expect(screen.queryByTestId('delegate-tree-task-t3')).toBeNull();
    // 相位标签：t1 观察中 / t2 等待中
    expect(screen.getByTestId('delegate-tree-phase-t1')).toHaveTextContent('观察中');
    expect(screen.getByTestId('delegate-tree-phase-t2')).toHaveTextContent('等待中');
    // 活动行复用中央投影（配对完成态）
    expect(screen.getAllByTestId('delegate-tree-activity-item')).toHaveLength(2);
    expect(screen.getAllByTestId('delegate-tree-activity-completed')).toHaveLength(1);
    expect(screen.getByText('120ms')).toBeInTheDocument();
  });

  it('无匹配委派 → 不渲染', () => {
    seedBoard([{ task_id: 't1', agent_id: 'coder', goal: 'g1' }], {
      t1: {
        liveStep: null,
        waitingApproval: null,
        events: [liveEvent('tool_call', { task_id: 't1', parent_tool_call_id: 'other' })],
      },
    });
    render(<DelegateSubagentTree parentToolCallId="call-x" sessionId={SESSION} />);
    expect(screen.queryByTestId('delegate-tree')).toBeNull();
  });

  it('子任务超上限显示省略提示', () => {
    const plan = Array.from({ length: 9 }, (_, index) => ({
      task_id: `t${index}`,
      agent_id: 'coder',
      goal: `g${index}`,
    }));
    const live: Record<string, unknown> = {};
    for (let index = 0; index < 9; index += 1) {
      live[`t${index}`] = {
        liveStep: '执行中',
        waitingApproval: null,
        events: [
          liveEvent('tool_call', {
            task_id: `t${index}`,
            parent_tool_call_id: 'call-1',
            tool_name: 'read_file',
            tool_call_id: `c${index}`,
            ts: index,
          }),
        ],
      };
    }
    seedBoard(plan, live);

    render(<DelegateSubagentTree parentToolCallId="call-1" sessionId={SESSION} />);
    expect(screen.getByText(/另有 1 个未展示/)).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('delegate-tree-toggle'));
    expect(screen.getAllByTestId(/delegate-tree-task-/)).toHaveLength(8);
  });
});

describe('DelegateSubagentTree 评审回归（P2-2）', () => {
  it('活动超默认档位（trace）上限 6 显示省略提示', () => {
    displayModeStore.setSession(SESSION, 'trace');
    const events = Array.from({ length: 12 }, (_, index) => ({
      state: 'subagent_event',
      run_id: 'r1',
      task_id: 't1',
      agent_id: 'coder',
      goal: 'g',
      phase: 'tool_call',
      parent_tool_call_id: 'call-1',
      tool_name: `tool${index}`,
      tool_call_id: `c${index}`,
      ts: index,
    }));
    seedBoard([{ task_id: 't1', agent_id: 'coder', goal: 'g1' }], {
      t1: { liveStep: '执行中', waitingApproval: null, events },
    });
    render(<DelegateSubagentTree parentToolCallId="call-1" sessionId={SESSION} />);
    fireEvent.click(screen.getByTestId('delegate-tree-toggle'));
    expect(screen.getByTestId('delegate-tree-omitted-activities')).toHaveTextContent(
      '另有 6 条活动未展示',
    );
  });

  it('同会话多张委派卡各自只显示自己的子任务', () => {
    seedBoard(
      [
        { task_id: 't1', agent_id: 'coder', goal: 'g1' },
        { task_id: 't2', agent_id: 'writer', goal: 'g2' },
      ],
      {
        t1: {
          liveStep: null,
          waitingApproval: null,
          events: [
            liveEvent('tool_call', {
              task_id: 't1',
              parent_tool_call_id: 'call-1',
              tool_name: 'a',
              tool_call_id: 'c1',
            }),
          ],
        },
        t2: {
          liveStep: null,
          waitingApproval: null,
          events: [
            liveEvent('tool_call', {
              task_id: 't2',
              agent_id: 'writer',
              parent_tool_call_id: 'call-2',
              tool_name: 'b',
              tool_call_id: 'c2',
            }),
          ],
        },
      },
    );
    render(
      <div>
        <DelegateSubagentTree parentToolCallId="call-1" sessionId={SESSION} />
        <DelegateSubagentTree parentToolCallId="call-2" sessionId={SESSION} />
      </div>,
    );
    const toggles = screen.getAllByTestId('delegate-tree-toggle');
    fireEvent.click(toggles[0]);
    fireEvent.click(toggles[1]);
    expect(screen.getByTestId('delegate-tree-task-t1')).toBeInTheDocument();
    expect(screen.getByTestId('delegate-tree-task-t2')).toBeInTheDocument();
  });
});

describe('DelegateSubagentTree 展示档位（P2-3）', () => {
  it('verbose 档默认展开任务树（无需点击）', () => {
    displayModeStore.setSession(SESSION, 'verbose');
    seedBoard([{ task_id: 't1', agent_id: 'coder', goal: 'g1' }], {
      t1: {
        liveStep: '执行中',
        waitingApproval: null,
        events: [
          liveEvent('tool_call', {
            task_id: 't1',
            parent_tool_call_id: 'call-1',
            tool_name: 'read_file',
            tool_call_id: 'c1',
          }),
        ],
      },
    });
    render(<DelegateSubagentTree parentToolCallId="call-1" sessionId={SESSION} />);
    // verbose 档 delegateTreeExpanded=true → 任务行直接可见
    expect(screen.getByTestId('delegate-tree-task-t1')).toBeInTheDocument();
  });
});
