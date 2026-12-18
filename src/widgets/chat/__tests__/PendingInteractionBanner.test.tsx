import { act, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { usePermissionState } from '../../../entities/permission/permissionState';
import { useQuestionState } from '../../../entities/question/questionState';
import { useChatStreamStore } from '../../../features/send-message/chatStreamStore';
import { I18nProvider } from '../../../shared/lib/i18n';
import { PendingInteractionBanner } from '../PendingInteractionBanner';

beforeEach(() => {
  vi.useRealTimers();
  usePermissionState.setState({ currentRequest: null, pendingBySession: {} });
  useQuestionState.setState({ currentQuestion: null, pendingBySession: {} });
  useChatStreamStore.setState({ sessions: {} });
});

function renderBanner(sessionId: string | null = 'sess-1') {
  return render(
    <I18nProvider>
      <PendingInteractionBanner sessionId={sessionId} />
    </I18nProvider>,
  );
}

function seedApproval(sessionId: string, nowSecs: number, expiresInSecs = 90) {
  usePermissionState.getState().setFromEvent(
    {
      request_id: 'perm-1',
      tool_name: 'bash',
      args_summary: '{"command":"ls"}',
      risk: 'suspicious',
      message: '需要审批',
      created_at: nowSecs,
      expires_at: nowSecs + expiresInSecs,
    },
    sessionId,
  );
}

function seedQuestion(sessionId: string, nowSecs: number) {
  useQuestionState.getState().setFromEvent(
    {
      request_id: 'q-1',
      question: '选哪个方案？',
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
    sessionId,
  );
}

describe('PendingInteractionBanner', () => {
  it('renders nothing when there is no pending interaction', () => {
    renderBanner();
    expect(screen.queryByTestId('pending-interaction-banner')).toBeNull();
  });

  it('shows approval with tool name and countdown', () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-18T10:00:00Z'));
      seedApproval('sess-1', Date.now() / 1000);
      renderBanner();

      const row = screen.getByTestId('pending-interaction-approval');
      expect(row).toHaveTextContent('待审批');
      expect(row).toHaveTextContent('bash');
      const countdown = screen.getByTestId('pending-interaction-countdown');
      expect(countdown).toHaveTextContent('剩余 1:30');
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows question with kind label and countdown', () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-18T10:00:00Z'));
      seedQuestion('sess-1', Date.now() / 1000);
      renderBanner();

      const row = screen.getByTestId('pending-interaction-question');
      expect(row).toHaveTextContent('待回答');
      expect(row).toHaveTextContent('选哪个方案？');
      expect(screen.getByTestId('pending-interaction-countdown')).toHaveTextContent('1:00');
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows step_confirm without countdown', () => {
    useChatStreamStore.getState().setStepConfirm('sess-1', {
      goal: '执行步骤 1',
      stepId: 'step-1',
    });
    renderBanner();

    const row = screen.getByTestId('pending-interaction-step_confirm');
    expect(row).toHaveTextContent('待确认');
    expect(row).toHaveTextContent('执行步骤 1');
    expect(screen.queryByTestId('pending-interaction-countdown')).toBeNull();
  });

  it('ignores pending interactions of other sessions', () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-18T10:00:00Z'));
      seedApproval('sess-other', Date.now() / 1000);
      renderBanner('sess-1');
      expect(screen.queryByTestId('pending-interaction-banner')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('ticks the countdown every second and clears timer on unmount', () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-18T10:00:00Z'));
      seedApproval('sess-1', Date.now() / 1000);
      const { unmount } = renderBanner();

      expect(screen.getByTestId('pending-interaction-countdown')).toHaveTextContent('1:30');

      act(() => {
        vi.advanceTimersByTime(1000);
      });
      expect(screen.getByTestId('pending-interaction-countdown')).toHaveTextContent('1:29');

      unmount();
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });
});
