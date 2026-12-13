// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import { useChatStreamStore } from '../../../features/send-message/chatStreamStore';
import { WaveBar } from '../WaveBar';

const SESSION = 'sess-1';

beforeEach(() => {
  useChatStreamStore.setState({ sessions: {} } as never);
});

afterEach(() => {
  cleanup();
  useChatStreamStore.setState({ sessions: {} } as never);
});

describe('WaveBar', () => {
  it('waveProgress null → 不渲染', () => {
    const { container } = render(<WaveBar sessionId={SESSION} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('显示当前波次与总数', () => {
    useChatStreamStore.getState().setTaskBoard(SESSION, { runId: 'r1', plan: [], statuses: {} });
    useChatStreamStore.getState().setWaveProgress(SESSION, {
      waveIndex: 1, totalWaves: 3, phase: 'started', taskIds: ['t1'],
    });
    render(<WaveBar sessionId={SESSION} />);
    expect(screen.getByTestId('wave-bar')).toHaveTextContent('第 2 / 3 波');
  });

  it('completed 阶段显示「已完成」', () => {
    useChatStreamStore.getState().setTaskBoard(SESSION, { runId: 'r1', plan: [], statuses: {} });
    useChatStreamStore.getState().setWaveProgress(SESSION, {
      waveIndex: 0, totalWaves: 2, phase: 'completed', taskIds: ['t1'],
    });
    render(<WaveBar sessionId={SESSION} />);
    expect(screen.getByTestId('wave-bar')).toHaveTextContent('已完成');
  });
});
