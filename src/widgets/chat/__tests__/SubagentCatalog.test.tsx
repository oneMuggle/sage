/**
 * SubagentCatalog 组件测试。
 *
 * 验证：无编排任务时不渲染；有任务时显示触发按钮与运行中角标；
 * 展开后按树渲染子智能体行（agent 名 / 目标 / 状态）。
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import {
  type TaskBoardState,
  useChatStreamStore,
} from '../../../features/send-message/chatStreamStore';
import type { TaskStatusEvent } from '../../../shared/api';
import { useStore } from '../../../shared/lib/store';
import {
  SubagentCatalog,
  buildCatalogEntries,
  flattenCatalogTree,
  formatDuration,
  type SubagentCatalogEntry,
} from '../SubagentCatalog';

// --- jsdom 补桩：Radix Popover / floating-ui 依赖的浏览器 API ---
class ResizeObserverStub {
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}
Object.defineProperty(globalThis, 'ResizeObserver', {
  configurable: true,
  writable: true,
  value: ResizeObserverStub,
});
if (!Element.prototype.hasPointerCapture) {
  Element.prototype.hasPointerCapture = () => false;
}
if (!Element.prototype.setPointerCapture) {
  Element.prototype.setPointerCapture = () => {};
}
if (!Element.prototype.releasePointerCapture) {
  Element.prototype.releasePointerCapture = () => {};
}

function statusEvt(
  over: Partial<TaskStatusEvent> & { task_id: string; agent_id: string },
): TaskStatusEvent {
  return {
    state: 'task_status',
    run_id: 'r1',
    status: 'queued',
    goal: '目标',
    error: null,
    output_preview: null,
    ...over,
  };
}

function makeBoard(): TaskBoardState {
  return {
    runId: 'r1',
    plan: [
      { task_id: 't1', agent_id: 'researcher', goal: '调研市场' },
      { task_id: 't2', agent_id: 'coder', goal: '写原型' },
    ],
    statuses: {
      t1: statusEvt({ task_id: 't1', agent_id: 'researcher', status: 'running' }),
      t2: statusEvt({ task_id: 't2', agent_id: 'coder', status: 'done', duration_ms: 3000 }),
    },
  };
}

beforeEach(() => {
  useStore.setState({ currentSessionId: 's1' });
  useChatStreamStore.setState({ sessions: {} });
});

afterEach(() => {
  useChatStreamStore.setState({ sessions: {} });
});

describe('SubagentCatalog', () => {
  it('renders nothing when there is no task board', () => {
    const { container } = render(<SubagentCatalog />);
    expect(container).toBeEmptyDOMElement();
  });

  it('renders nothing when the plan is empty', () => {
    useChatStreamStore.getState().setTaskBoard('s1', {
      runId: 'r1',
      plan: [],
      statuses: {},
    });
    const { container } = render(<SubagentCatalog />);
    expect(container).toBeEmptyDOMElement();
  });

  it('shows a trigger with the running count badge', () => {
    useChatStreamStore.getState().setTaskBoard('s1', makeBoard());
    render(<SubagentCatalog />);
    const trigger = screen.getByTestId('subagent-catalog-trigger');
    expect(trigger).toBeInTheDocument();
    expect(trigger.textContent).toContain('1');
  });

  it('opens a popover listing subagent rows with resolved names and progress', async () => {
    useChatStreamStore.getState().setTaskBoard('s1', makeBoard());
    render(<SubagentCatalog />);

    fireEvent.click(screen.getByTestId('subagent-catalog-trigger'));

    const popover = await screen.findByTestId('subagent-catalog-popover');
    expect(popover).toBeInTheDocument();

    const rows = screen.getAllByTestId('catalog-row');
    expect(rows).toHaveLength(2);
    const text = popover.textContent ?? '';
    expect(text).toContain('研究助手');
    expect(text).toContain('调研市场');
    expect(text).toContain('编码助手');
    expect(text).toContain('1/2 完成');
  });

  it('marks running rows with data-status=running', async () => {
    useChatStreamStore.getState().setTaskBoard('s1', makeBoard());
    render(<SubagentCatalog />);
    fireEvent.click(screen.getByTestId('subagent-catalog-trigger'));

    await waitFor(() => {
      const running = screen
        .getAllByTestId('catalog-row')
        .filter((r) => r.getAttribute('data-status') === 'running');
      expect(running).toHaveLength(1);
    });
  });
});

// ---------------------------------------------------------------------------
// 纯函数测试
// ---------------------------------------------------------------------------

function board(over: Partial<import('../../../features/send-message/chatStreamStore').TaskBoardState> = {}) {
  return { runId: 'r1', plan: [], statuses: {}, ...over };
}

describe('buildCatalogEntries', () => {
  it('returns empty for null board', () => {
    expect(buildCatalogEntries(null)).toEqual([]);
  });

  it('returns empty for board with no plan', () => {
    expect(buildCatalogEntries(board())).toEqual([]);
  });

  it('maps a single running task with resolved agent label and runningSince', () => {
    const b = board({
      plan: [{ task_id: 't1', agent_id: 'researcher', goal: '调研 X' }],
      statuses: {
        t1: statusEvt({
          task_id: 't1',
          agent_id: 'researcher',
          status: 'running',
          used_tokens: 1234,
          runningSince: 1700000000000,
        }),
      },
      live: { t1: { liveStep: '🔧 read_file x.py', waitingApproval: null, events: [] } },
    });
    const [entry] = buildCatalogEntries(b);
    expect(entry.agentName).toBe('研究助手');
    expect(entry.status).toBe('running');
    expect(entry.usedTokens).toBe(1234);
    expect(entry.runningSince).toBe(1700000000000);
    expect(entry.liveStep).toBe('🔧 read_file x.py');
  });

  it('does not set runningSince for non-running tasks', () => {
    const b = board({
      plan: [{ task_id: 't1', agent_id: 'coder', goal: '写代码' }],
      statuses: {
        t1: statusEvt({ task_id: 't1', agent_id: 'coder', status: 'done', duration_ms: 5000 }),
      },
    });
    const [entry] = buildCatalogEntries(b);
    expect(entry.status).toBe('done');
    expect(entry.runningSince).toBeUndefined();
    expect(entry.durationMs).toBe(5000);
  });

  it('maps paused/skipped/queued → queued, keeps failed/cancelled distinct', () => {
    const cases: Array<[TaskStatusEvent['status'], SubagentCatalogEntry['status']]> = [
      ['queued', 'queued'],
      ['paused', 'queued'],
      ['skipped', 'queued'],
      ['failed', 'failed'],
      ['cancelled', 'cancelled'],
    ];
    for (const [raw, expected] of cases) {
      const b = board({
        plan: [{ task_id: 't1', agent_id: 'coder', goal: 'g' }],
        statuses: { t1: statusEvt({ task_id: 't1', agent_id: 'coder', status: raw }) },
      });
      expect(buildCatalogEntries(b)[0].status).toBe(expected);
    }
  });

  it('nests children under their parent_task_id and exposes only roots', () => {
    const b = board({
      plan: [
        { task_id: 'root', agent_id: 'primary', goal: '根' },
        { task_id: 'child', agent_id: 'coder', goal: '子', parent_task_id: 'root', depth: 1 },
      ],
      statuses: {
        root: statusEvt({ task_id: 'root', agent_id: 'primary', status: 'running' }),
        child: statusEvt({ task_id: 'child', agent_id: 'coder', status: 'queued' }),
      },
    });
    const roots = buildCatalogEntries(b);
    expect(roots).toHaveLength(1);
    expect(roots[0].taskId).toBe('root');
    expect(roots[0].children).toHaveLength(1);
    expect(roots[0].children[0].taskId).toBe('child');
  });

  it('treats orphan parent_task_id as a root', () => {
    const b = board({
      plan: [{ task_id: 't1', agent_id: 'coder', goal: 'g', parent_task_id: 'ghost' }],
      statuses: { t1: statusEvt({ task_id: 't1', agent_id: 'coder', status: 'done' }) },
    });
    const roots = buildCatalogEntries(b);
    expect(roots).toHaveLength(1);
    expect(roots[0].taskId).toBe('t1');
  });

  it('falls back to raw agent_id when unknown', () => {
    const b = board({
      plan: [{ task_id: 't1', agent_id: 'unknown_agent', goal: 'g' }],
      statuses: {},
    });
    expect(buildCatalogEntries(b)[0].agentName).toBe('unknown_agent');
  });
});

describe('flattenCatalogTree', () => {
  function entry(
    id: string,
    status: SubagentCatalogEntry['status'],
    children: SubagentCatalogEntry[] = [],
  ): SubagentCatalogEntry {
    return {
      taskId: id,
      agentId: 'a',
      agentName: 'A',
      goal: 'g',
      status,
      depth: 0,
      children,
    };
  }

  it('returns empty for empty input', () => {
    expect(flattenCatalogTree([])).toEqual([]);
  });

  it('orders running before queued before done', () => {
    const flat = flattenCatalogTree([
      entry('done', 'done'),
      entry('running', 'running'),
      entry('queued', 'queued'),
    ]);
    expect(flat.map((e) => e.taskId)).toEqual(['running', 'queued', 'done']);
  });

  it('walks depth-first: parent then its children', () => {
    const flat = flattenCatalogTree([entry('root', 'running', [entry('child', 'done')])]);
    expect(flat.map((e) => e.taskId)).toEqual(['root', 'child']);
  });
});

describe('formatDuration', () => {
  it('returns empty for falsy/non-positive', () => {
    expect(formatDuration(undefined)).toBe('');
    expect(formatDuration(null)).toBe('');
    expect(formatDuration(0)).toBe('');
    expect(formatDuration(-5)).toBe('');
  });

  it('shows <1s for sub-second', () => {
    expect(formatDuration(500)).toBe('<1s');
  });

  it('shows seconds under a minute', () => {
    expect(formatDuration(5000)).toBe('5s');
    expect(formatDuration(59000)).toBe('59s');
  });

  it('shows minutes with optional remainder', () => {
    expect(formatDuration(60000)).toBe('1m');
    expect(formatDuration(65000)).toBe('1m 5s');
    expect(formatDuration(125000)).toBe('2m 5s');
  });
});
