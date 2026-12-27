/**
 * QuestionnairePanel — 多题一次问卷面板测试（2026-12-26）。
 *
 * 覆盖：进度显示 / 翻页保留草稿 / 最后一题一次性提交（未答题空提交 =
 * skipped 语义）/ store 清空。
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { PendingUserQuestion } from '../../../entities/question/questionState';
import { useQuestionState } from '../../../entities/question/questionState';
import type { UserQuestion } from '../../../shared/api';
import { I18nProvider } from '../../../shared/lib/i18n';
import { QuestionnairePanel } from '../QuestionnairePanel';

const invokeMock = vi.fn();
vi.mock('../../../shared/api/desktopInvoke', () => ({
  invoke: (...args: unknown[]) => invokeMock(...args),
}));

vi.mock('sonner', () => ({
  toast: { error: vi.fn(), success: vi.fn() },
}));

function makeQuestion(overrides: Partial<UserQuestion> = {}): UserQuestion {
  return {
    request_id: 'qb-0',
    question: '问题一？',
    header: 'H1',
    options: [
      { label: 'A', description: null },
      { label: 'B', description: null },
    ],
    multi_select: false,
    created_at: Date.now() / 1000,
    batch_index: 0,
    batch_total: 2,
    ...overrides,
  };
}

function seedBatch(sessionId = 'sess-1'): PendingUserQuestion[] {
  useQuestionState
    .getState()
    .setFromEvent(
      makeQuestion({ request_id: 'qb-0', question: '问题一？', header: 'H1', batch_index: 0 }),
      sessionId,
    );
  useQuestionState.getState().setFromEvent(
    makeQuestion({
      request_id: 'qb-1',
      question: '问题二？',
      header: 'H2',
      batch_index: 1,
      batch_total: 2,
      options: [
        { label: 'X', description: null },
        { label: 'Y', description: null },
      ],
    }),
    sessionId,
  );
  return useQuestionState.getState().batchBySession[sessionId];
}

beforeEach(() => {
  invokeMock.mockReset();
  invokeMock.mockResolvedValue({ ok: true });
  useQuestionState.setState({
    currentQuestion: null,
    pendingBySession: {},
    batchBySession: {},
    dockSessionId: null,
  });
});

function renderPanel(questions: PendingUserQuestion[]): ReturnType<typeof render> {
  return render(
    <I18nProvider>
      <QuestionnairePanel questions={questions} />
    </I18nProvider>,
  );
}

describe('QuestionnairePanel', () => {
  it('renders the first question with batch progress and dots', () => {
    const questions = seedBatch();
    renderPanel(questions);
    expect(screen.getByTestId('question-questionnaire')).toBeInTheDocument();
    expect(screen.getByTestId('question-batch-progress')).toHaveTextContent('第 1/2 题');
    expect(screen.getByTestId('questionnaire-question-text')).toHaveTextContent('问题一？');
    expect(screen.getByTestId('questionnaire-dot-0')).toBeInTheDocument();
    expect(screen.getByTestId('questionnaire-dot-1')).toBeInTheDocument();
    // 第一题：上一题禁用；末题才出现提交按钮
    expect(screen.getByTestId('questionnaire-prev')).toBeDisabled();
    expect(screen.getByTestId('questionnaire-next')).toBeInTheDocument();
    expect(screen.queryByTestId('questionnaire-submit')).toBeNull();
  });

  it('pages next/prev and keeps drafted selections per question', () => {
    const questions = seedBatch();
    renderPanel(questions);
    fireEvent.click(
      screen.getByTestId('questionnaire-option-1').querySelector('input') as HTMLInputElement,
    );
    fireEvent.click(screen.getByTestId('questionnaire-next'));
    expect(screen.getByTestId('question-batch-progress')).toHaveTextContent('第 2/2 题');
    expect(screen.getByTestId('questionnaire-question-text')).toHaveTextContent('问题二？');
    expect(screen.getByTestId('questionnaire-submit')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('questionnaire-prev'));
    expect(screen.getByTestId('question-batch-progress')).toHaveTextContent('第 1/2 题');
    const back = screen
      .getByTestId('questionnaire-option-1')
      .querySelector('input') as HTMLInputElement;
    expect(back.checked).toBe(true);
  });

  it('submits all answers in one go (unanswered → empty) and clears the store', async () => {
    const questions = seedBatch();
    renderPanel(questions);
    // 第 1 题不答（skipped 语义）；翻到第 2 题选 Y + 自定义文本
    fireEvent.click(screen.getByTestId('questionnaire-next'));
    fireEvent.click(
      screen.getByTestId('questionnaire-option-1').querySelector('input') as HTMLInputElement,
    );
    fireEvent.change(screen.getByTestId('question-custom'), { target: { value: '补充一下' } });
    fireEvent.click(screen.getByTestId('questionnaire-submit'));
    await waitFor(() => {
      expect(invokeMock).toHaveBeenCalledWith('questions_answer', {
        requestId: 'qb-0',
        answers: [],
        custom: null,
      });
      expect(invokeMock).toHaveBeenCalledWith('questions_answer', {
        requestId: 'qb-1',
        answers: ['Y'],
        custom: '补充一下',
      });
    });
    await waitFor(() => {
      expect(useQuestionState.getState().batchBySession['sess-1']).toBeUndefined();
      expect(useQuestionState.getState().pendingBySession['sess-1']).toBeUndefined();
    });
  });
});
