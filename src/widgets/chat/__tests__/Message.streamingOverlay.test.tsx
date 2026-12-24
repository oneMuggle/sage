/**
 * 2026-12-24 (§249): 流式气泡叶子自订阅 overlay ——
 * Message 在 isStreaming 时从 chatStreamStore 槽位合并 content/reasoning/tool_calls，
 * store 内容 flush 只重渲染正在流式的那个气泡；流结束/非流式消息回落 base message。
 */
import { act, render } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';

import { useChatStreamStore } from '../../../features/send-message/chatStreamStore';
import { I18nProvider } from '../../../shared/lib/i18n';
import type { Message as MessageType } from '../../../shared/lib/store';
import { Message } from '../Message';

const SESS = 'sess-overlay';
const MSG = 'stream-msg-1';

const base: MessageType = {
  id: MSG,
  session_id: SESS,
  role: 'assistant',
  content: '',
  created_at: 1,
};

function renderMessage(message: MessageType, isStreaming = false) {
  return render(
    <I18nProvider>
      <Message message={message} isStreaming={isStreaming} />
    </I18nProvider>,
  );
}

beforeEach(() => {
  useChatStreamStore.getState().resetAll();
});

describe('Message 流式气泡自订阅 overlay（§249）', () => {
  it('isStreaming 时从 stream store 槽位合并 content；增量 flush 立即反映', () => {
    useChatStreamStore.getState().startStream(SESS, MSG, { initialContent: '' });
    const { container } = renderMessage(base, true);

    act(() => {
      useChatStreamStore.getState().applyStreamDelta(SESS, MSG, { contentDelta: '你好' });
    });
    expect(container.textContent).toContain('你好');

    act(() => {
      useChatStreamStore.getState().applyStreamDelta(SESS, MSG, { contentDelta: '，世界' });
    });
    expect(container.textContent).toContain('你好，世界');
    // 覆盖 base content（base 仍为空串）
    expect(base.content).toBe('');
  });

  it('流结束后回落 base message 内容（槽位清空 → overlay 不再匹配）', () => {
    useChatStreamStore.getState().startStream(SESS, MSG, { initialContent: '' });
    act(() => {
      useChatStreamStore.getState().applyStreamDelta(SESS, MSG, { contentDelta: '流式中' });
    });
    const { container, rerender } = renderMessage(base, true);
    expect(container.textContent).toContain('流式中');

    act(() => {
      useChatStreamStore.getState().clearStream(SESS, MSG);
    });
    rerender(
      <I18nProvider>
        <Message message={{ ...base, content: '落库正文' }} isStreaming={false} />
      </I18nProvider>,
    );
    expect(container.textContent).toContain('落库正文');
    expect(container.textContent).not.toContain('流式中');
  });

  it('非流式消息即使 id 与会话相同也不消费 overlay', () => {
    useChatStreamStore.getState().startStream(SESS, MSG, { initialContent: '' });
    act(() => {
      useChatStreamStore.getState().applyStreamDelta(SESS, MSG, { contentDelta: '流式内容' });
    });
    const { container } = renderMessage({ ...base, content: '持久化正文' }, false);
    expect(container.textContent).toContain('持久化正文');
    expect(container.textContent).not.toContain('流式内容');
  });
});
