// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { TaskBoardState } from '../../../features/send-message/chatStreamStore';
import { ActivityTray } from '../ActivityTray';

vi.mock('../ActiveAgentIndicator', async () => {
  const { createElement } = await import('react');
  return { ActiveAgentIndicator: () => createElement('div', { 'data-testid': 'mock-active-agent' }) };
});
vi.mock('../WaveBar', async () => {
  const { createElement } = await import('react');
  return { WaveBar: () => createElement('div', { 'data-testid': 'mock-wavebar' }) };
});
vi.mock('../SubagentLivePanel', async () => {
  const { createElement } = await import('react');
  return { SubagentLivePanel: () => createElement('div', { 'data-testid': 'mock-subagent-live' }) };
});
vi.mock('../RunSummaryPanel', async () => {
  const { createElement } = await import('react');
  return { RunSummaryPanel: () => createElement('div', { 'data-testid': 'mock-run-summary' }) };
});

const SESSION = 'sess-1';
const BOARD: TaskBoardState = {
  runId: 'orch-1',
  plan: [],
  statuses: {},
  progress: { total: 3, done: 2, running: 0, queued: 0, failed: 1, cancelled: 0 },
};

afterEach(() => cleanup());

describe('ActivityTray', () => {
  it('空闲且无 taskBoard 时不渲染', () => {
    const { container } = render(
      <ActivityTray sessionId={SESSION} board={null} agentId={null} streamingState={null} />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it('有 board 时默认折叠：胶囊显示摘要', () => {
    render(<ActivityTray sessionId={SESSION} board={BOARD} agentId={null} />);
    const toggle = screen.getByTestId('activity-tray-toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByTestId('activity-tray-detail')).toBeNull();
    expect(screen.getByTestId('activity-tray-summary')).toHaveTextContent('本次运行：完成 2/3');
    expect(screen.getByTestId('activity-tray-summary')).toHaveTextContent('失败 1');
  });

  it('点击胶囊展开详情，再点收起', () => {
    render(<ActivityTray sessionId={SESSION} board={BOARD} agentId={null} />);
    const toggle = screen.getByTestId('activity-tray-toggle');
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByTestId('activity-tray-detail')).toBeInTheDocument();
    expect(screen.getByTestId('mock-run-summary')).toBeInTheDocument();
    fireEvent.click(toggle);
    expect(screen.queryByTestId('activity-tray-detail')).toBeNull();
  });

  it('运行中胶囊显示「运行中 · 第 N 轮」（iteration + iterationOffset）', () => {
    render(
      <ActivityTray
        sessionId={SESSION}
        board={BOARD}
        agentId="primary"
        iteration={2}
        iterationOffset={1}
      />,
    );
    expect(screen.getByTestId('activity-tray-summary')).toHaveTextContent('运行中 · 第 3 轮');
  });

  it('run 结束（running → 非 running 且有 board）后自动展开', () => {
    const { rerender } = render(
      <ActivityTray sessionId={SESSION} board={BOARD} agentId="primary" />,
    );
    expect(screen.queryByTestId('activity-tray-detail')).toBeNull();
    rerender(<ActivityTray sessionId={SESSION} board={BOARD} agentId={null} />);
    expect(screen.getByTestId('activity-tray-detail')).toBeInTheDocument();
    expect(screen.getByTestId('mock-subagent-live')).toBeInTheDocument();
  });

  it('手动展开后 rerender 保持展开', () => {
    const { rerender } = render(
      <ActivityTray sessionId={SESSION} board={BOARD} agentId={null} />,
    );
    fireEvent.click(screen.getByTestId('activity-tray-toggle'));
    expect(screen.getByTestId('activity-tray-detail')).toBeInTheDocument();
    rerender(<ActivityTray sessionId={SESSION} board={BOARD} agentId={null} iteration={1} />);
    expect(screen.getByTestId('activity-tray-detail')).toBeInTheDocument();
  });
});
