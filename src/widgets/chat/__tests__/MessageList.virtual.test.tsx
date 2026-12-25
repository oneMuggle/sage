/**
 * 2026-12-25 (§250): MessageList 长会话虚拟化（ZCode live-tail 模式）接线测试 ——
 * mock @tanstack/react-virtual 验证：阈值 gate、虚拟行 + live tail 渲染、
 * 非挂载行不进入 DOM、jump 经 scrollToIndex 定位虚拟行、audit 快照。
 */
import { act, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { requestMessageJump, useMessageJumpStore } from '../../../features/chat/messageJumpStore';
import type { Message as MessageType } from '../../../shared/lib/store';
import { MessageList } from '../MessageList';
import {
  ESTIMATED_ROW_HEIGHT,
  ROW_OVERSCAN,
  VIRTUALIZE_MIN_ROWS,
} from '../messageListVirtualization';

const v = vi.hoisted(() => ({
  range: [0, 3] as [number, number],
  options: [] as Array<Record<string, unknown>>,
  scrollToIndex: vi.fn(),
  scrollToOffset: vi.fn(),
}));

vi.mock('@tanstack/react-virtual', () => ({
  useVirtualizer: (opts: {
    count: number;
    enabled?: boolean;
    getItemKey?: (index: number) => string | number;
  }) => {
    v.options.push(opts as unknown as Record<string, unknown>);
    const items: Array<{ index: number; key: string | number; start: number; size: number }> = [];
    if (opts.enabled !== false) {
      const [start, end] = v.range;
      for (let i = Math.max(0, start); i < Math.min(opts.count, end); i += 1) {
        items.push({
          index: i,
          key: opts.getItemKey ? opts.getItemKey(i) : i,
          start: i * ESTIMATED_ROW_HEIGHT,
          size: ESTIMATED_ROW_HEIGHT,
        });
      }
    }
    return {
      getVirtualItems: () => items,
      getTotalSize: () => opts.count * ESTIMATED_ROW_HEIGHT,
      measureElement: () => undefined,
      scrollToIndex: v.scrollToIndex,
      scrollToOffset: v.scrollToOffset,
      getScrollOffset: () => 0,
      shouldAdjustScrollPositionOnItemSizeChange: undefined,
    };
  },
}));

vi.mock('../Message', () => ({
  Message: ({ message }: { message: { id: string; content: string } }) => (
    <div data-testid={`msg-${message.id}`}>{message.content}</div>
  ),
}));

vi.mock('../../../features/chat', () => ({
  BtwOverlay: () => null,
}));

function makeMessages(n: number): MessageType[] {
  return Array.from({ length: n }, (_, i) => ({
    id: `m${i + 1}`,
    session_id: 's1',
    role: i % 2 === 0 ? ('user' as const) : ('assistant' as const),
    content: `内容 ${i + 1}`,
    created_at: i,
  }));
}

function fakeScrollRef() {
  return { current: document.createElement('div') };
}

const scrolled: Element[] = [];

// 手工 rAF 队列：测试逐帧驱动，避免 fake timers 下链式 0ms rAF 抢在 React
// 提交 mock 视口更新之前连跑多帧。
const rafQueue = new Map<number, FrameRequestCallback>();
let rafSeq = 0;

function runNextFrame(): void {
  const cbs = [...rafQueue.values()];
  rafQueue.clear();
  act(() => {
    for (const cb of cbs) cb(0);
  });
}

beforeEach(() => {
  v.range = [0, 3];
  v.options.length = 0;
  v.scrollToIndex.mockReset();
  v.scrollToOffset.mockReset();
  scrolled.length = 0;
  rafQueue.clear();
  rafSeq = 0;
  useMessageJumpStore.setState({ pending: null });
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
    rafSeq += 1;
    rafQueue.set(rafSeq, cb);
    return rafSeq;
  });
  vi.stubGlobal('cancelAnimationFrame', (id: number) => {
    rafQueue.delete(id);
  });
  Element.prototype.scrollIntoView = function (this: Element) {
    scrolled.push(this);
  };
});

afterEach(() => {
  vi.unstubAllGlobals();
  // @ts-expect-error -- jsdom 原生没有 scrollIntoView，测试结束移除桩
  delete Element.prototype.scrollIntoView;
});

describe('MessageList 长会话虚拟化（§250）', () => {
  it('行数低于阈值时即使有 scrollRef 也走 plain 渲染', () => {
    const { container } = render(
      <MessageList messages={makeMessages(10)} scrollRef={fakeScrollRef()} />,
    );
    expect(screen.getByTestId('msg-m1')).toBeInTheDocument();
    expect(screen.getByTestId('msg-m10')).toBeInTheDocument();
    expect(container.querySelector('[data-testid="message-list-virtual-spacer"]')).toBeNull();
    expect(v.options.every((o) => o.enabled === false)).toBe(true);
  });

  it('长会话虚拟化：只挂载虚拟行 + live tail；audit 显示全量可见、无加载更早', () => {
    // 60 条交替消息 → 30 个 turn 行（≥ 24 阈值）
    const { container } = render(
      <MessageList messages={makeMessages(60)} scrollRef={fakeScrollRef()} runStatus="completed" />,
    );
    expect(container.querySelector('[data-testid="message-list-virtual-spacer"]')).not.toBeNull();
    // mock 视口 [0,3) → 行 0..2（m1..m6）挂载
    expect(screen.getByTestId('msg-m1')).toBeInTheDocument();
    expect(screen.getByTestId('msg-m6')).toBeInTheDocument();
    // 远处历史不进 DOM
    expect(screen.queryByTestId('msg-m20')).toBeNull();
    expect(screen.queryByTestId('msg-m50')).toBeNull();
    // live tail（最后一行 turn 29 = m59,m60）常规流渲染
    const liveTail = container.querySelector('[data-live-tail="true"]');
    expect(liveTail).not.toBeNull();
    expect(liveTail!.textContent).toContain('内容 60');
    // 虚拟化下没有「加载更早」按钮
    expect(screen.queryByTestId('load-earlier')).toBeNull();
    // audit：全量可见（hidden=0）且 turns=30
    expect(
      container.querySelector(
        '[data-message-list-audit="total=60|visible=60|hidden=0|turns=30|streaming=0"]',
      ),
    ).not.toBeNull();
    // virtualizer 配置：enabled / count=29（30 行 - live tail 1）/ overscan /
    // anchorTo=end（仅保留 key 变化锚定视口）+ scrollEndThreshold=-1（禁用
    // virtual-core 虚拟距底 wasAtEnd —— 贴底补偿改由真实容器距离谓词承担）
    const last = v.options[v.options.length - 1];
    expect(last).toMatchObject({
      enabled: true,
      count: 29,
      overscan: ROW_OVERSCAN,
      anchorTo: 'end',
      scrollEndThreshold: -1,
    });
    expect(last.followOnAppend).toBeUndefined();
    // 阈值常量与设计一致
    expect(VIRTUALIZE_MIN_ROWS).toBe(24);
  });

  it('新轮追加后 live tail 跟随最新轮，旧轮进入虚拟列表', () => {
    const scrollRef = fakeScrollRef();
    const messages = makeMessages(60);
    const { container, rerender } = render(
      <MessageList messages={messages} scrollRef={scrollRef} />,
    );
    expect(container.querySelector('[data-live-tail="true"]')!.textContent).toContain('内容 60');

    const next: MessageType[] = [
      ...messages,
      { id: 'm61', session_id: 's1', role: 'user', content: '内容 61', created_at: 60 },
      { id: 'm62', session_id: 's1', role: 'assistant', content: '内容 62', created_at: 61 },
    ];
    rerender(<MessageList messages={next} scrollRef={scrollRef} />);
    expect(container.querySelector('[data-live-tail="true"]')!.textContent).toContain('内容 62');
    const last = v.options[v.options.length - 1];
    expect(last.count).toBe(30); // 31 行 - live tail
  });

  it('jump 到未挂载的虚拟行：scrollToIndex 定位后挂载并闪框、消费请求', () => {
    const scrollRef = fakeScrollRef();
    const messages = makeMessages(60);
    const utils = render(
      <MessageList messages={messages} scrollRef={scrollRef} runStatus="completed" />,
    );
    // m20 在第 10 个 turn 行（行下标 9），mock 视口 [0,3) 未挂载
    expect(screen.queryByTestId('msg-m20')).toBeNull();
    v.scrollToIndex.mockImplementation((index: number) => {
      v.range = [index, index + 3];
    });

    act(() => {
      requestMessageJump({ messageId: 'm20' });
    });
    // 帧 1：未挂载 → revealMessage → virtualizer.scrollToIndex(9, center)
    runNextFrame();
    expect(v.scrollToIndex).toHaveBeenCalledWith(9, { align: 'center' });
    expect(screen.queryByTestId('msg-m20')).toBeNull();

    // 模拟 virtualizer 滚动后提交新视口（行 9..11 挂载）
    utils.rerender(<MessageList messages={messages} scrollRef={scrollRef} runStatus="completed" />);
    expect(screen.getByTestId('msg-m20')).toBeInTheDocument();

    // 帧 2：重试命中 → 定位/闪框/消费请求
    runNextFrame();

    const wrapper = document.querySelector('[data-message-id="m20"]');
    expect(wrapper).not.toBeNull();
    expect(wrapper).toHaveAttribute('data-jump-flash', 'true');
    expect(scrolled).toContain(wrapper);
    // 定位完成后收敛 reveal 的 scrollState（scrollToOffset 当前位置）
    expect(v.scrollToOffset).toHaveBeenCalledWith(0);
    expect(useMessageJumpStore.getState().pending).toBeNull();
  });

  it('live tail 为 standalone（topic_separator）时仍有 data-message-id 且可跳转闪框', () => {
    const scrollRef = fakeScrollRef();
    const base = makeMessages(59);
    const next: MessageType[] = [
      ...base,
      {
        id: 'sep-1',
        session_id: 's1',
        role: 'system',
        subtype: 'topic_separator',
        content: '—— 新话题 ——',
        created_at: 60,
      },
    ];
    const { container } = render(
      <MessageList messages={next} scrollRef={scrollRef} runStatus="completed" />,
    );
    const liveTail = container.querySelector('[data-live-tail="true"]');
    expect(liveTail).not.toBeNull();
    // live tail 的 standalone wrapper 带 data-message-id（与虚拟行/plain 一致）
    expect(liveTail!.querySelector('[data-message-id="sep-1"]')).not.toBeNull();

    act(() => {
      requestMessageJump({ messageId: 'sep-1' });
    });
    runNextFrame();

    const wrapper = document.querySelector('[data-message-id="sep-1"]');
    expect(wrapper).toHaveAttribute('data-jump-flash', 'true');
    expect(scrolled).toContain(wrapper);
    // live tail 本就挂载，不需要 scrollToIndex
    expect(v.scrollToIndex).not.toHaveBeenCalled();
    expect(useMessageJumpStore.getState().pending).toBeNull();
  });
});
