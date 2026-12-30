import { act, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { usePermissionState } from '../../../entities/permission/permissionState';
import { useQuestionState } from '../../../entities/question/questionState';
import { useChatStreamStore } from '../../../features/send-message/chatStreamStore';
import { I18nProvider } from '../../../shared/lib/i18n';
import { PendingInteractionBanner } from '../PendingInteractionBanner';

beforeEach(() => {
  vi.useRealTimers();
  usePermissionState.setState({ currentRequest: null, pendingBySession: {}, dockSessionId: null });
  useQuestionState.setState({
    currentQuestion: null,
    pendingBySession: {},
    dockSessionId: null,
    snoozedIds: {},
  });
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
      // 2026-12-27: 越过 60s 隐藏宽限（宽限内不显示倒计时）
      created_at: nowSecs - 61,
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

  it('hides the step_confirm row while StepConfirmDialog owns the slot (P0-2)', () => {
    vi.useFakeTimers();
    try {
      useChatStreamStore.getState().setStepConfirm('sess-1', {
        goal: '执行步骤 1',
        stepId: 'step-1',
      });
      renderBanner();

      // 槽位存在 = StepConfirmDialog 已渲染 → 横幅让位（同屏只渲染一处）
      expect(screen.queryByTestId('pending-interaction-step_confirm')).toBeNull();
      expect(screen.queryByTestId('pending-interaction-banner')).toBeNull();
      // 无倒计时项不启动 1s tick
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps approval visible while step_confirm yields to its dialog (P0-2)', () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-18T10:00:00Z'));
      seedApproval('sess-1', Date.now() / 1000);
      useChatStreamStore.getState().setStepConfirm('sess-1', {
        goal: '执行步骤 1',
        stepId: 'step-1',
      });
      renderBanner();

      expect(screen.getByTestId('pending-interaction-approval')).toBeInTheDocument();
      expect(screen.queryByTestId('pending-interaction-step_confirm')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('hides the approval row while ApprovalDock owns that session (P0-2)', () => {
    const nowSecs = Date.now() / 1000;
    seedApproval('sess-1', nowSecs);
    usePermissionState.setState({ dockSessionId: 'sess-1' });
    renderBanner();
    expect(screen.queryByTestId('pending-interaction-approval')).toBeNull();
    expect(screen.queryByTestId('pending-interaction-banner')).toBeNull();
  });

  it('keeps the approval row when the approval dock owns another session', () => {
    const nowSecs = Date.now() / 1000;
    seedApproval('sess-1', nowSecs);
    usePermissionState.setState({ dockSessionId: 'sess-other' });
    renderBanner();
    expect(screen.getByTestId('pending-interaction-approval')).toBeInTheDocument();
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

  it('renders multiple interactions ordered approval > question', () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-18T10:00:00Z'));
      const nowSecs = Date.now() / 1000;
      seedQuestion('sess-1', nowSecs);
      seedApproval('sess-1', nowSecs);
      renderBanner();

      const rows = screen.getAllByTestId(/^pending-interaction-(approval|question)$/);
      expect(rows.map((r) => r.getAttribute('data-testid'))).toEqual([
        'pending-interaction-approval',
        'pending-interaction-question',
      ]);
    } finally {
      vi.useRealTimers();
    }
  });

  it('falls back to default 300s countdown for non-timed question', () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-18T10:00:00Z'));
      useQuestionState.getState().setFromEvent(
        {
          request_id: 'q-plain',
          question: '普通提问',
          options: [
            { label: 'A', description: null },
            { label: 'B', description: null },
          ],
          multi_select: false,
          created_at: Date.now() / 1000 - 61,
        },
        'sess-1',
      );
      renderBanner();
      // 默认 300s 自 created_at 起算；宽限 61s 已过 → 剩余 3:59
      expect(screen.getByTestId('pending-interaction-countdown')).toHaveTextContent('3:59');
    } finally {
      vi.useRealTimers();
    }
  });

  it('falls back to message title when approval has no tool name', () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-18T10:00:00Z'));
      usePermissionState.getState().setFromEvent(
        {
          request_id: 'perm-no-tool',
          tool_name: '',
          args_summary: '{}',
          risk: 'safe',
          message: '需要确认该操作',
          created_at: Date.now() / 1000,
        },
        'sess-1',
      );
      renderBanner();
      expect(screen.getByTestId('pending-interaction-approval')).toHaveTextContent(
        '需要确认该操作',
      );
    } finally {
      vi.useRealTimers();
    }
  });

  it('uses fresh clock when an interaction arrives after mount (M2)', () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-18T10:00:00Z'));
      renderBanner();
      expect(screen.queryByTestId('pending-interaction-banner')).toBeNull();
      // 10 分钟后才有挂起交互 —— 不得用挂载时的旧时钟闪现成极大值
      vi.setSystemTime(new Date('2026-12-18T10:10:00Z'));
      act(() => {
        seedApproval('sess-1', Date.now() / 1000);
      });
      expect(screen.getByTestId('pending-interaction-countdown')).toHaveTextContent('1:30');
    } finally {
      vi.useRealTimers();
    }
  });

  it('hides the question row while a QuestionDock owns that session (2026-12-26)', () => {
    const nowSecs = Date.now() / 1000;
    seedApproval('sess-1', nowSecs);
    seedQuestion('sess-1', nowSecs);
    useQuestionState.setState({ dockSessionId: 'sess-1' });
    renderBanner();
    // question 项让位给 Dock（同屏只渲染一处），approval 仍显示
    expect(screen.queryByTestId('pending-interaction-question')).toBeNull();
    expect(screen.getByTestId('pending-interaction-approval')).toBeInTheDocument();
  });

  it('keeps the question row when the dock owns another session', () => {
    const nowSecs = Date.now() / 1000;
    seedQuestion('sess-1', nowSecs);
    useQuestionState.setState({ dockSessionId: 'sess-other' });
    renderBanner();
    expect(screen.getByTestId('pending-interaction-question')).toBeInTheDocument();
  });

  it('hides the question countdown during the 60s hidden grace (2026-12-27)', () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-18T10:00:00Z'));
      const nowSecs = Date.now() / 1000;
      useQuestionState.getState().setFromEvent(
        {
          request_id: 'q-grace',
          question: '宽限内提问',
          options: [
            { label: 'A', description: null },
            { label: 'B', description: null },
          ],
          multi_select: false,
          created_at: nowSecs, // 刚到达 → 处于 60s 宽限内
          timed: true,
          timeout_secs: 60,
          expires_at: nowSecs + 60,
        },
        'sess-1',
      );
      renderBanner();
      expect(screen.getByTestId('pending-interaction-question')).toBeInTheDocument();
      expect(screen.queryByTestId('pending-interaction-countdown')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('hides the question countdown once snoozed (2026-12-27)', () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-18T10:00:00Z'));
      seedQuestion('sess-1', Date.now() / 1000);
      useQuestionState.setState({ snoozedIds: { 'q-1': true } });
      renderBanner();
      expect(screen.getByTestId('pending-interaction-question')).toBeInTheDocument();
      expect(screen.queryByTestId('pending-interaction-countdown')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });
});
