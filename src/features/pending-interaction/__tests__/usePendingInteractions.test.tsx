import { renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { usePermissionState } from '../../../entities/permission/permissionState';
import { useQuestionState } from '../../../entities/question/questionState';
import { useChatStreamStore } from '../../send-message/chatStreamStore';
import {
  useAllPendingInteractions,
  useInteractionNow,
  useSessionPendingInteractions,
} from '../usePendingInteractions';

beforeEach(() => {
  vi.useRealTimers();
  usePermissionState.setState({ currentRequest: null, pendingBySession: {} });
  useQuestionState.setState({ currentQuestion: null, pendingBySession: {} });
  useChatStreamStore.setState({ sessions: {} });
});

function seedApproval(sessionId: string, requestId = 'perm-1') {
  usePermissionState.getState().setFromEvent(
    {
      request_id: requestId,
      tool_name: 'bash',
      args_summary: '{}',
      risk: 'suspicious',
      message: '需要审批',
      created_at: 1000,
    },
    sessionId,
  );
}

function seedQuestion(sessionId: string, requestId = 'q-1') {
  useQuestionState.getState().setFromEvent(
    {
      request_id: requestId,
      question: '选哪个？',
      options: [
        { label: 'A', description: null },
        { label: 'B', description: null },
      ],
      multi_select: false,
      created_at: 1000,
    },
    sessionId,
  );
}

describe('usePendingInteractions', () => {
  it('useAllPendingInteractions aggregates all sources across sessions', () => {
    seedApproval('sess-A');
    seedQuestion('sess-B');
    useChatStreamStore.getState().setStepConfirm('sess-C', { goal: 'g', stepId: 's' });

    const { result } = renderHook(() => useAllPendingInteractions());
    expect(result.current.map((i) => `${i.kind}:${i.sessionId}`)).toEqual([
      'approval:sess-A',
      'question:sess-B',
      'step_confirm:sess-C',
    ]);
  });

  it('useSessionPendingInteractions filters by session', () => {
    seedApproval('sess-A');
    seedApproval('sess-B', 'perm-2');
    seedQuestion('sess-A');

    const { result } = renderHook(() => useSessionPendingInteractions('sess-A'));
    expect(result.current.map((i) => i.kind)).toEqual(['approval', 'question']);
    expect(result.current.every((i) => i.sessionId === 'sess-A')).toBe(true);
  });

  it('useSessionPendingInteractions returns [] for null session', () => {
    seedApproval('sess-A');
    const { result } = renderHook(() => useSessionPendingInteractions(null));
    expect(result.current).toEqual([]);
  });

  it('useInteractionNow returns fresh time on false->true edge (M2)', () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-18T10:00:00Z'));
      const { result, rerender } = renderHook(({ active }) => useInteractionNow(active), {
        initialProps: { active: false },
      });
      expect(result.current).toBe(Date.now());

      // 10 分钟后 active 翻转 —— 不得沿用挂载时刻
      vi.setSystemTime(new Date('2026-12-18T10:10:00Z'));
      rerender({ active: true });
      expect(result.current).toBe(Date.now());
    } finally {
      vi.useRealTimers();
    }
  });
});
