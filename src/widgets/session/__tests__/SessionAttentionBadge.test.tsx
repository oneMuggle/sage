import { act, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { usePermissionState } from '../../../entities/permission/permissionState';
import { useQuestionState } from '../../../entities/question/questionState';
import { useChatStreamStore } from '../../../features/send-message/chatStreamStore';
import { I18nProvider } from '../../../shared/lib/i18n';
import { SessionAttentionBadge } from '../SessionAttentionBadge';

beforeEach(() => {
  vi.useRealTimers();
  usePermissionState.setState({ currentRequest: null, pendingBySession: {} });
  useQuestionState.setState({ currentQuestion: null, pendingBySession: {}, snoozedIds: {} });
  useChatStreamStore.setState({ sessions: {} });
});

function renderBadge(sessionId = 'sess-1') {
  return render(
    <I18nProvider>
      <SessionAttentionBadge sessionId={sessionId} />
    </I18nProvider>,
  );
}

function seedApproval(sessionId: string, nowSecs: number, expiresInSecs = 90) {
  usePermissionState.getState().setFromEvent(
    {
      request_id: 'perm-1',
      tool_name: 'bash',
      args_summary: '{}',
      risk: 'suspicious',
      message: '需要审批',
      created_at: nowSecs,
      expires_at: nowSecs + expiresInSecs,
    },
    sessionId,
  );
}

describe('SessionAttentionBadge', () => {
  it('renders nothing when the session has no pending interaction', () => {
    const { container } = renderBadge();
    expect(screen.queryByTestId('session-attention')).toBeNull();
    expect(container.textContent).toBe('');
  });

  it('shows countdown for a pending approval', () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-18T10:00:00Z'));
      seedApproval('sess-1', Date.now() / 1000);
      renderBadge();

      const badge = screen.getByTestId('session-attention');
      expect(badge.getAttribute('title')).toContain('待审批');
      expect(screen.getByTestId('session-attention-countdown')).toHaveTextContent('1:30');
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows countdown for a pending question (timed expires_at)', () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-18T10:00:00Z'));
      const nowSecs = Date.now() / 1000;
      useQuestionState.getState().setFromEvent(
        {
          request_id: 'q-1',
          question: '选哪个？',
          options: [
            { label: 'A', description: null },
            { label: 'B', description: null },
          ],
          multi_select: false,
          // 2026-12-27: 越过 60s 隐藏宽限（宽限内徽章只显示静态 kind 标签）
          created_at: nowSecs - 61,
          timed: true,
          timeout_secs: 120,
          expires_at: nowSecs + 120,
        },
        'sess-1',
      );
      renderBadge();

      expect(screen.getByTestId('session-attention-countdown')).toHaveTextContent('2:00');
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows kind label without countdown/timer for step_confirm only', () => {
    vi.useFakeTimers();
    try {
      useChatStreamStore.getState().setStepConfirm('sess-1', {
        goal: '执行步骤 1',
        stepId: 'step-1',
      });
      renderBadge();

      expect(screen.getByTestId('session-attention')).toBeInTheDocument();
      expect(screen.getByTestId('session-attention-kind')).toHaveTextContent('待确认');
      expect(screen.queryByTestId('session-attention-countdown')).toBeNull();
      // 评审 M1：无倒计时不启动 1s tick
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it('picks approval as primary when multiple interactions are pending', () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-18T10:00:00Z'));
      const nowSecs = Date.now() / 1000;
      useQuestionState.getState().setFromEvent(
        {
          request_id: 'q-1',
          question: '选哪个？',
          options: [
            { label: 'A', description: null },
            { label: 'B', description: null },
          ],
          multi_select: false,
          created_at: nowSecs,
          timed: true,
          timeout_secs: 60,
          expires_at: nowSecs + 60,
        },
        'sess-1',
      );
      seedApproval('sess-1', nowSecs);
      renderBadge();

      expect(screen.getByTestId('session-attention').getAttribute('title')).toContain('待审批');
      expect(screen.getByTestId('session-attention-countdown')).toHaveTextContent('1:30');
    } finally {
      vi.useRealTimers();
    }
  });

  it('ignores step_confirm of other sessions', () => {
    useChatStreamStore.getState().setStepConfirm('sess-other', {
      goal: '执行步骤 1',
      stepId: 'step-1',
    });
    renderBadge('sess-1');
    expect(screen.queryByTestId('session-attention')).toBeNull();
  });

  it('ignores other sessions pending interactions', () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-18T10:00:00Z'));
      seedApproval('sess-other', Date.now() / 1000);
      renderBadge('sess-1');
      expect(screen.queryByTestId('session-attention')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('ticks down every second and clears timer on unmount', () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-18T10:00:00Z'));
      seedApproval('sess-1', Date.now() / 1000);
      const { unmount } = renderBadge();

      expect(screen.getByTestId('session-attention-countdown')).toHaveTextContent('1:30');
      act(() => {
        vi.advanceTimersByTime(1000);
      });
      expect(screen.getByTestId('session-attention-countdown')).toHaveTextContent('1:29');

      unmount();
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });
});
