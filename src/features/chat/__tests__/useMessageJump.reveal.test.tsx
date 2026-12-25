/**
 * 2026-12-25 (§250): useMessageJump 的 revealMessage 重试 —— 虚拟化列表里
 * 目标行未挂载时，通过 revealMessage 滚动虚拟列表并按 rAF 重试直到挂载；
 * 超过重试上限放弃；未提供 revealMessage 时保持原「等下一次渲染」语义。
 */
import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { requestMessageJump, useMessageJumpStore } from '../messageJumpStore';
import { MAX_REVEAL_RETRY_FRAMES, useMessageJump } from '../useMessageJump';

const messages = [{ id: 'm1' }, { id: 'm2' }, { id: 'm3' }];

const scrolled: Element[] = [];

function flushFrames(n: number): void {
  act(() => {
    vi.advanceTimersByTime(n);
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => setTimeout(() => cb(0), 0));
  vi.stubGlobal('cancelAnimationFrame', (id: number) => clearTimeout(id));
  scrolled.length = 0;
  Element.prototype.scrollIntoView = function (this: Element) {
    scrolled.push(this);
  };
  useMessageJumpStore.setState({ pending: null });
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  // @ts-expect-error -- jsdom 原生没有 scrollIntoView，测试结束移除桩
  delete Element.prototype.scrollIntoView;
});

describe('useMessageJump revealMessage 重试（§250）', () => {
  it('目标未挂载时调用 revealMessage 并按帧重试，挂载后定位并消费请求', () => {
    const root = document.createElement('div');
    document.body.appendChild(root);
    const rootRef = { current: root };
    let calls = 0;
    const reveal = vi.fn((messageId: string): boolean => {
      calls += 1;
      if (calls >= 2) {
        const el = document.createElement('div');
        el.setAttribute('data-message-id', messageId);
        root.appendChild(el);
      }
      return true;
    });
    const setWindowSize = vi.fn();
    const onJumpSettled = vi.fn();

    const { result } = renderHook(() =>
      useMessageJump({
        rootRef,
        messages,
        windowSize: 60,
        setWindowSize,
        revealMessage: reveal,
        onJumpSettled,
      }),
    );

    act(() => {
      requestMessageJump({ messageId: 'm1' });
    });
    // 第 1 帧：未挂载 → reveal #1（未挂载）；第 2 帧：reveal #2 挂载；第 3 帧：命中并定位
    flushFrames(10);

    expect(reveal).toHaveBeenCalledTimes(2);
    expect(reveal).toHaveBeenCalledWith('m1');
    expect(scrolled).toHaveLength(1);
    expect(scrolled[0].getAttribute('data-message-id')).toBe('m1');
    expect(result.current.flashId).toBe('m1');
    expect(onJumpSettled).toHaveBeenCalledTimes(1);
    expect(useMessageJumpStore.getState().pending).toBeNull();
    root.remove();
  });

  it('重试达到上限后停止（不无限空转）', () => {
    const rootRef = { current: document.createElement('div') };
    const reveal = vi.fn(() => true);
    const setWindowSize = vi.fn();

    renderHook(() =>
      useMessageJump({
        rootRef,
        messages,
        windowSize: 60,
        setWindowSize,
        revealMessage: reveal,
      }),
    );

    act(() => {
      requestMessageJump({ messageId: 'm2' });
    });
    flushFrames(200);
    expect(reveal).toHaveBeenCalledTimes(MAX_REVEAL_RETRY_FRAMES);
    expect(scrolled).toHaveLength(0);

    // 上限后继续推进时间不再调用
    flushFrames(200);
    expect(reveal).toHaveBeenCalledTimes(MAX_REVEAL_RETRY_FRAMES);
  });

  it('未提供 revealMessage 时不重试（保持等下一次渲染的原语义）', () => {
    const rootRef = { current: document.createElement('div') };
    const setWindowSize = vi.fn();

    renderHook(() =>
      useMessageJump({
        rootRef,
        messages,
        windowSize: 60,
        setWindowSize,
      }),
    );

    act(() => {
      requestMessageJump({ messageId: 'm1' });
    });
    flushFrames(50);
    expect(scrolled).toHaveLength(0);
    // 请求仍在等待（未被消费，也未过期）
    expect(useMessageJumpStore.getState().pending?.messageId).toBe('m1');
  });
});
