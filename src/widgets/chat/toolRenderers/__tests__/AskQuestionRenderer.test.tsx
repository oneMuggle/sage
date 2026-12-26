/**
 * AskQuestionRenderer — ask_user_question 专用工具渲染器测试（2026-12-26）。
 *
 * 覆盖 parseAskAnswerResult 五态解析（与后端 ask_user_tool.render_answer_result
 * 的文本契约对齐）+ 组件在 pending/answered/unanswered/timed_out 下的渲染。
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';

import { I18nProvider } from '../../../../shared/lib/i18n';
import type { ToolCall } from '../../../../shared/lib/store';
import { AskQuestionRenderer, parseAskAnswerResult } from '../AskQuestionRenderer';
import { useToolDisclosureStore } from '../toolDisclosureStore';

beforeEach(() => {
  useToolDisclosureStore.getState().clear();
});

describe('parseAskAnswerResult', () => {
  it('returns pending when the tool has no result yet', () => {
    expect(parseAskAnswerResult(undefined)).toEqual({
      status: 'pending',
      answers: [],
      custom: null,
    });
  });

  it('parses a single-select answer with custom text', () => {
    const raw = '用户已回答:\n- Markdown\n补充说明: 要详细的';
    expect(parseAskAnswerResult(raw)).toEqual({
      status: 'answered',
      answers: ['Markdown'],
      custom: '要详细的',
    });
  });

  it('parses multi-select answers in original order', () => {
    const raw = '用户已回答:\n- A\n- B';
    expect(parseAskAnswerResult(raw)).toEqual({
      status: 'answered',
      answers: ['A', 'B'],
      custom: null,
    });
  });

  it('detects the unanswered soft result', () => {
    const parsed = parseAskAnswerResult('用户未回答，请自行决定合理默认值');
    expect(parsed.status).toBe('unanswered');
  });

  it('detects the timed-out soft result', () => {
    const parsed = parseAskAnswerResult(
      '用户暂未回答（已转入后台等待）。请继续推进不依赖该问题的工作。',
    );
    expect(parsed.status).toBe('timed_out');
  });

  it('falls back to unknown for unrelated text', () => {
    const parsed = parseAskAnswerResult('[参数错误] ask_user_question: xxx');
    expect(parsed.status).toBe('unknown');
  });
});

function makeTc(overrides: Partial<ToolCall> = {}): ToolCall {
  return {
    id: 'ask-1',
    name: 'ask_user_question',
    args: {
      question: '选择输出格式?',
      header: '输出格式',
      options: [
        { label: 'Markdown', description: '纯文本报告' },
        { label: 'PDF', description: '排版文档' },
      ],
      multi_select: false,
    },
    ...overrides,
  };
}

function renderRenderer(tc: ToolCall): ReturnType<typeof render> {
  return render(
    <I18nProvider>
      <AskQuestionRenderer tc={tc} />
    </I18nProvider>,
  );
}

describe('AskQuestionRenderer', () => {
  it('shows pending status and auto-expands the Q&A record while waiting', () => {
    renderRenderer(makeTc({ id: 'ask-pending' }));
    expect(screen.getByTestId('ask-question-status')).toHaveTextContent('等待回答');
    const record = screen.getByTestId('ask-question-record');
    expect(record).toHaveTextContent('选择输出格式?');
    expect(record).toHaveTextContent('Markdown');
    expect(record).toHaveTextContent('PDF');
  });

  it('shows answered status and highlights the chosen options after completion', () => {
    renderRenderer(
      makeTc({
        id: 'ask-answered',
        result: '用户已回答:\n- PDF\n补充说明: 需要排版',
      }),
    );
    expect(screen.getByTestId('ask-question-status')).toHaveTextContent('已回答');
    // 完成后自动折叠 → 点击标题展开查看只读问答记录
    fireEvent.click(screen.getByRole('button'));
    const record = screen.getByTestId('ask-question-record');
    expect(record).toHaveTextContent('补充说明: 需要排版');
    expect(screen.getByTestId('ask-answer-chosen-1')).toBeInTheDocument();
    expect(screen.queryByTestId('ask-answer-chosen-0')).toBeNull();
  });

  it('shows unanswered status when the user did not answer', () => {
    renderRenderer(
      makeTc({
        id: 'ask-unanswered',
        result: '用户未回答，请自行决定合理默认值',
      }),
    );
    expect(screen.getByTestId('ask-question-status')).toHaveTextContent('未回答');
  });

  it('shows timed-out status when the question moved to background wait', () => {
    renderRenderer(
      makeTc({
        id: 'ask-timed-out',
        result: '用户暂未回答（已转入后台等待）。请继续推进不依赖该问题的工作。',
      }),
    );
    expect(screen.getByTestId('ask-question-status')).toHaveTextContent('已转后台等待');
  });
});
