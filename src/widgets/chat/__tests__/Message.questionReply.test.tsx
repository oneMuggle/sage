/**
 * Message · QuestionReplyBubbles 集成（2026-12-27）。
 *
 * assistant 消息的工具卡区块之后渲染「已作答 ask_user_question」派生的
 * 右对齐用户回复气泡；未答/无 ask 调用不渲染。
 */
import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';

import { useChatStreamStore } from '../../../features/send-message/chatStreamStore';
import { I18nProvider } from '../../../shared/lib/i18n';
import type { Message as MessageType, ToolCall } from '../../../shared/lib/store';
import { Message } from '../Message';

function assistantMsg(tool_calls: MessageType['tool_calls']): MessageType {
  return {
    id: 'm1',
    session_id: 's',
    role: 'assistant',
    content: '',
    created_at: 1,
    tool_calls,
  };
}

const answeredAsk: ToolCall = {
  id: 'tc-ask-1',
  name: 'ask_user_question',
  args: {
    question: '选择输出格式?',
    options: [{ label: 'Markdown' }, { label: 'PDF' }],
    multi_select: false,
  },
  result: '用户已回答:\n- PDF\n补充说明: 需要排版',
};

describe('Message · QuestionReplyBubbles 集成', () => {
  beforeEach(() => {
    useChatStreamStore.setState({ sessions: {} });
  });

  it('assistant 消息含已作答的 ask_user_question 工具调用时渲染应答气泡', () => {
    render(
      <I18nProvider defaultLocale="zh">
        <Message message={assistantMsg([answeredAsk])} />
      </I18nProvider>,
    );
    expect(screen.getByTestId('question-reply-bubble')).toHaveTextContent('已选：PDF');
  });

  it('未作答的 ask_user_question 不渲染应答气泡', () => {
    render(
      <I18nProvider defaultLocale="zh">
        <Message
          message={assistantMsg([{ ...answeredAsk, result: '用户未回答，请自行决定合理默认值' }])}
        />
      </I18nProvider>,
    );
    expect(screen.queryByTestId('question-reply-bubble')).toBeNull();
  });

  it('不含 ask_user_question 的消息不渲染应答气泡', () => {
    render(
      <I18nProvider defaultLocale="zh">
        <Message
          message={assistantMsg([
            { id: 'tc-bash', name: 'bash', args: { command: 'ls' }, result: 'ok' },
          ])}
        />
      </I18nProvider>,
    );
    expect(screen.queryByTestId('question-reply-bubble')).toBeNull();
  });
});
