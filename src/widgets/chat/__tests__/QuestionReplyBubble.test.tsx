/**
 * QuestionReplyBubbles — 应答写回气泡测试（2026-12-27）。
 *
 * 覆盖：answered 气泡（单选+补充 / 多选保序 / 仅自定义文本）、
 * 未答/超时/pending 不渲染、多 ask 调用多条、非 ask 工具忽略。
 */
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { I18nProvider } from '../../../shared/lib/i18n';
import type { ToolCall } from '../../../shared/lib/store';
import { QuestionReplyBubbles } from '../QuestionReplyBubble';

function makeAsk(overrides: Partial<ToolCall> = {}): ToolCall {
  return {
    id: 'ask-1',
    name: 'ask_user_question',
    args: {
      question: '选择输出格式?',
      options: [{ label: 'Markdown' }, { label: 'PDF' }],
      multi_select: false,
    },
    result: '用户已回答:\n- PDF\n补充说明: 需要排版',
    ...overrides,
  };
}

function renderBubbles(toolCalls: ToolCall[]): ReturnType<typeof render> {
  return render(
    <I18nProvider>
      <QuestionReplyBubbles toolCalls={toolCalls} />
    </I18nProvider>,
  );
}

describe('QuestionReplyBubbles', () => {
  it('renders a reply bubble with question, selected answer and custom note', () => {
    renderBubbles([makeAsk()]);
    const bubble = screen.getByTestId('question-reply-bubble');
    expect(bubble).toHaveTextContent('回复提问');
    expect(bubble.querySelector('[title="选择输出格式?"]')).not.toBeNull();
    expect(screen.getByTestId('question-reply-answers')).toHaveTextContent('已选：PDF');
    expect(screen.getByTestId('question-reply-custom')).toHaveTextContent('补充：需要排版');
  });

  it('renders multi-select answers in result order', () => {
    renderBubbles([
      makeAsk({
        result: '用户已回答:\n- A\n- B',
      }),
    ]);
    expect(screen.getByTestId('question-reply-answers')).toHaveTextContent('已选：A、B');
    expect(screen.queryByTestId('question-reply-custom')).toBeNull();
  });

  it('renders a custom-only answer without an answers row', () => {
    renderBubbles([
      makeAsk({
        result: '用户已回答:\n补充说明: 只要文字',
      }),
    ]);
    expect(screen.queryByTestId('question-reply-answers')).toBeNull();
    expect(screen.getByTestId('question-reply-custom')).toHaveTextContent('补充：只要文字');
  });

  it('does not render for pending / unanswered / timed-out asks', () => {
    const { container } = renderBubbles([
      makeAsk({ id: 'a-pending', result: undefined }),
      makeAsk({ id: 'a-unanswered', result: '用户未回答，请自行决定合理默认值' }),
      makeAsk({ id: 'a-timed', result: '用户暂未回答（已转入后台等待）。继续推进。' }),
    ]);
    expect(container).toBeEmptyDOMElement();
  });

  it('ignores non-ask tool calls', () => {
    renderBubbles([
      { id: 'b-1', name: 'bash', args: { command: 'ls' }, result: '用户已回答:\n- X' },
    ]);
    expect(screen.queryByTestId('question-reply-bubble')).toBeNull();
  });

  it('renders one bubble per answered ask call', () => {
    renderBubbles([
      makeAsk({ id: 'q1', result: '用户已回答:\n- PDF' }),
      makeAsk({ id: 'q2', result: '用户已回答:\n- Markdown' }),
    ]);
    expect(screen.getAllByTestId('question-reply-bubble')).toHaveLength(2);
  });
});
