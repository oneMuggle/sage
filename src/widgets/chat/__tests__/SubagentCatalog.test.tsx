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
import { SubagentCatalog } from '../SubagentCatalog';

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
