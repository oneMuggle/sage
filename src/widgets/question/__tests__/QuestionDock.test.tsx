/**
 * QuestionDock — composer 上方非模态提问面板测试（2026-12-26）。
 *
 * 覆盖：会话级数据源（pendingBySession 隔离）/ dockSessionId 登记与清理 /
 * 提交应答 / Escape 收起不提交 / 收起-展开往返 / 新提问自动重新展开。
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { useQuestionState } from '../../../entities/question/questionState';
import type { UserQuestion } from '../../../shared/api';
import { I18nProvider } from '../../../shared/lib/i18n';
import { QuestionDock } from '../QuestionDock';

const invokeMock = vi.fn();
vi.mock('../../../shared/api/desktopInvoke', () => ({
  invoke: (...args: unknown[]) => invokeMock(...args),
}));

vi.mock('sonner', () => ({
  toast: { error: vi.fn(), success: vi.fn() },
}));

function makeQuestion(overrides: Partial<UserQuestion> = {}): UserQuestion {
  return {
    request_id: 'q-dock-1',
    question: '选择输出格式?',
    header: '输出格式',
    options: [
      { label: 'Markdown', description: '纯文本报告' },
      { label: 'PDF', description: '排版文档' },
    ],
    multi_select: false,
    created_at: Date.now() / 1000,
    ...overrides,
  };
}

function renderDock(sessionId: string | null = 'sess-1'): ReturnType<typeof render> {
  return render(
    <I18nProvider>
      <QuestionDock sessionId={sessionId} />
    </I18nProvider>,
  );
}

beforeEach(() => {
  invokeMock.mockReset();
  invokeMock.mockResolvedValue({ ok: true });
  useQuestionState.setState({
    currentQuestion: null,
    pendingBySession: {},
    batchBySession: {},
    dockSessionId: null,
    snoozedIds: {},
  });
});

describe('QuestionDock', () => {
  it('renders nothing when the session has no pending question', () => {
    renderDock();
    expect(screen.queryByTestId('question-dock')).toBeNull();
    expect(screen.queryByTestId('question-dock-collapsed')).toBeNull();
  });

  it('registers itself as dock owner for the session on mount and clears on unmount', () => {
    const { unmount } = renderDock('sess-1');
    expect(useQuestionState.getState().dockSessionId).toBe('sess-1');
    unmount();
    expect(useQuestionState.getState().dockSessionId).toBeNull();
  });

  it('renders the inline form for the session question (non-modal, no overlay)', () => {
    useQuestionState.getState().setFromEvent(makeQuestion(), 'sess-1');
    renderDock('sess-1');
    expect(screen.getByTestId('question-dock')).toBeInTheDocument();
    expect(screen.getByTestId('question-text')).toHaveTextContent('选择输出格式?');
    // 非模态：不再有全屏遮罩层
    expect(screen.getByTestId('question-dock').closest('.fixed.inset-0')).toBeNull();
  });

  it('does not display another session question', () => {
    useQuestionState.getState().setFromEvent(makeQuestion(), 'sess-other');
    renderDock('sess-1');
    expect(screen.queryByTestId('question-dock')).toBeNull();
  });

  it('submits the selected answer via questions_answer and closes', async () => {
    useQuestionState.getState().setFromEvent(makeQuestion({ request_id: 'q-dock-sub' }), 'sess-1');
    renderDock('sess-1');
    const label = screen.getByTestId('question-option-1');
    fireEvent.click(label.querySelector('input') as HTMLInputElement);
    fireEvent.click(screen.getByTestId('question-submit'));
    await waitFor(() => {
      expect(invokeMock).toHaveBeenCalledWith('questions_answer', {
        requestId: 'q-dock-sub',
        answers: ['PDF'],
        custom: null,
      });
    });
    await waitFor(() => {
      expect(useQuestionState.getState().pendingBySession['sess-1']).toBeUndefined();
    });
    expect(screen.queryByTestId('question-dock')).toBeNull();
  });

  it('collapses to a slim row on Escape without submitting', () => {
    useQuestionState.getState().setFromEvent(makeQuestion(), 'sess-1');
    renderDock('sess-1');
    fireEvent.keyDown(screen.getByTestId('question-dock').parentElement!, { key: 'Escape' });
    expect(screen.getByTestId('question-dock-collapsed')).toBeInTheDocument();
    // 2026-12-27：Esc 属有效操作会先发 snooze；关键是不得提交应答
    expect(invokeMock.mock.calls.filter((call) => call[0] === 'questions_answer')).toHaveLength(0);
    // 提问仍在 store 中（收起 ≠ 跳过；未被空提交）
    expect(useQuestionState.getState().pendingBySession['sess-1']?.request_id).toBe('q-dock-1');
  });

  it('collapse button folds the dock and expand restores the form', () => {
    useQuestionState.getState().setFromEvent(makeQuestion(), 'sess-1');
    renderDock('sess-1');
    fireEvent.click(screen.getByTestId('question-dock-collapse'));
    expect(screen.queryByTestId('question-dock')).toBeNull();
    expect(screen.getByTestId('question-dock-collapsed')).toHaveTextContent('选择输出格式?');
    fireEvent.click(screen.getByTestId('question-dock-expand'));
    expect(screen.getByTestId('question-dock')).toBeInTheDocument();
  });

  it('re-expands when a new question arrives after collapsing', () => {
    useQuestionState.getState().setFromEvent(makeQuestion({ request_id: 'q-a' }), 'sess-1');
    renderDock('sess-1');
    fireEvent.click(screen.getByTestId('question-dock-collapse'));
    expect(screen.getByTestId('question-dock-collapsed')).toBeInTheDocument();
    act(() => {
      useQuestionState.getState().setFromEvent(makeQuestion({ request_id: 'q-b' }), 'sess-1');
    });
    expect(screen.getByTestId('question-dock')).toBeInTheDocument();
  });

  it('renders the questionnaire panel for a multi-question batch (2026-12-26)', () => {
    useQuestionState
      .getState()
      .setFromEvent(makeQuestion({ request_id: 'qb-0', batch_index: 0, batch_total: 2 }), 'sess-1');
    useQuestionState
      .getState()
      .setFromEvent(makeQuestion({ request_id: 'qb-1', batch_index: 1, batch_total: 2 }), 'sess-1');
    renderDock('sess-1');
    expect(screen.getByTestId('question-questionnaire')).toBeInTheDocument();
    expect(screen.queryByTestId('question-dock')).toBeNull();
    expect(screen.getByTestId('question-batch-progress')).toHaveTextContent('第 1/2 题');
  });
});
