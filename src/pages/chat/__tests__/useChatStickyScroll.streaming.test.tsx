/**
 * 2026-12-24 (§249): 订阅拆分后 messages prop 不再随流式内容变化 ——
 * useChatStickyScroll 通过 store 订阅（非 React 渲染路径）跟随流式增量自动滚底，
 * 用户上翻后不再强制滚底。
 */
import { act, render } from '@testing-library/react';
import { useEffect } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useChatStreamStore } from '../../../features/send-message/chatStreamStore';
import type { Message } from '../../../shared/lib/store';
import { useChatStickyScroll } from '../useChatStickyScroll';

const SESS = 'sess-scroll';
const MSG = 'msg-scroll';

let contentHeight = 0;

function Harness({ messages }: { messages: Message[] }) {
  const { scrollRef } = useChatStickyScroll({
    currentSessionId: SESS,
    messages,
    streamingMessageId: MSG,
    taskBoard: null,
  });
  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    Object.defineProperty(el, 'scrollHeight', {
      configurable: true,
      get: () => contentHeight,
    });
  });
  return <div ref={scrollRef} data-testid="scroll" />;
}

beforeEach(() => {
  contentHeight = 0;
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => setTimeout(() => cb(0), 0));
  useChatStreamStore.getState().resetAll();
  useChatStreamStore.getState().startStream(SESS, MSG, { initialContent: '' });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('useChatStickyScroll 流式 store 订阅（§249）', () => {
  /** 等挂载时 layout effect 调度的滚底 rAF 执行完（rAF 桩＝setTimeout 0）。 */
  async function flushRaf(): Promise<void> {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
  }

  it('消息数组不变、仅流式内容 flush 时仍自动滚底', async () => {
    const messages: Message[] = [];
    const { getByTestId } = render(<Harness messages={messages} />);
    await flushRaf();
    const el = getByTestId('scroll') as HTMLDivElement;
    el.scrollTop = 0;
    contentHeight = 640;

    await act(async () => {
      useChatStreamStore.getState().applyStreamDelta(SESS, MSG, { contentDelta: '增量' });
    });
    await flushRaf();
    expect(el.scrollTop).toBe(640);
  });

  it('内容等长替换（引用变化）也触发滚底（不依赖长度签名）', async () => {
    const messages: Message[] = [];
    const { getByTestId } = render(<Harness messages={messages} />);
    await flushRaf();
    const el = getByTestId('scroll') as HTMLDivElement;
    contentHeight = 300;

    await act(async () => {
      useChatStreamStore
        .getState()
        .applyStreamDelta(SESS, MSG, { contentDelta: 'AB', replaceContent: true });
    });
    await flushRaf();
    expect(el.scrollTop).toBe(300);

    contentHeight = 520;
    await act(async () => {
      // 等长替换（长度仍为 2）：streaming 对象换引用 → 仍应滚底
      useChatStreamStore
        .getState()
        .applyStreamDelta(SESS, MSG, { contentDelta: 'CD', replaceContent: true });
    });
    await flushRaf();
    expect(el.scrollTop).toBe(520);
  });

  it('用户上翻后（非底部）流式增量不再强制滚底', async () => {
    const messages: Message[] = [];
    const { getByTestId } = render(<Harness messages={messages} />);
    await flushRaf();
    const el = getByTestId('scroll') as HTMLDivElement;
    contentHeight = 2000;
    el.scrollTop = 0;
    // 距离底部 2000px > 96px 阈值 → wasAtBottom=false
    act(() => {
      el.dispatchEvent(new Event('scroll'));
    });

    contentHeight = 2400;
    await act(async () => {
      useChatStreamStore.getState().applyStreamDelta(SESS, MSG, {
        reasoningDelta: '思考增量',
      });
    });
    await flushRaf();
    expect(el.scrollTop).toBe(0);
  });
});
