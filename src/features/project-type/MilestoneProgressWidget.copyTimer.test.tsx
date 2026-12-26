/**
 * MilestoneProgressWidget — 确认复制复位定时器清理回归（2026-12-26）。
 *
 * 独立成文件：MilestoneProgressWidget.test.tsx 处于架构棘轮基线（禁止增长）。
 * 回归背景：确认复制的 1500ms 复位定时器此前未追踪/清理，在组件卸载或
 * 测试环境（jsdom）拆除后才触发 setState → "window is not defined" 未捕获
 * 异常，曾致 CI Frontend（vitest Unhandled Errors）偶发红灯。
 */
import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { projectApi } from '../../shared/api';

import { MilestoneProgressWidget } from './MilestoneProgressWidget';

vi.mock('../../shared/api', () => ({
  projectApi: {
    listMilestones: vi.fn(),
  },
}));

const mockListMilestones = vi.mocked(projectApi.listMilestones);

describe('MilestoneProgressWidget copy timer cleanup', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('clears the copy-reset timer on unmount (no stray setTimeout after unmount)', async () => {
    vi.useFakeTimers();
    try {
      mockListMilestones.mockResolvedValue([
        {
          id: 'm1',
          projectId: 'test-project',
          title: '里程碑一',
          status: 'in_progress',
          sortOrder: 0,
          createdAt: 1000,
        },
      ]);
      const { unmount } = render(<MilestoneProgressWidget projectId="test-project" />);
      await act(async () => {
        await Promise.resolve();
      });
      fireEvent.click(screen.getByTestId('milestone-summary-copy-item-m1'));
      await act(async () => {
        await Promise.resolve();
      });
      expect(vi.getTimerCount()).toBe(1);
      unmount();
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });
});
