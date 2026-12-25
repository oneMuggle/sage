/**
 * 2026-12-25 (§250): 长会话虚拟化纯逻辑 —— 阈值判定 / live tail 拆分 /
 * 消息→行定位 / scrollMargin 计算。
 */
import { describe, expect, it } from 'vitest';

import type { Message } from '../../../shared/lib/store';
import {
  computeScrollMargin,
  ESTIMATED_ROW_HEIGHT,
  findTurnRowIndex,
  ROW_OVERSCAN,
  shouldVirtualizeMessageList,
  splitLiveTailRow,
  VIRTUALIZE_MIN_ROWS,
  VIRTUAL_SCROLL_END_THRESHOLD_PX,
} from '../messageListVirtualization';
import { groupMessagesIntoTurns } from '../turnGrouping';

function makeMessages(n: number): Message[] {
  return Array.from({ length: n }, (_, i) => ({
    id: `m${i + 1}`,
    session_id: 's1',
    role: i % 2 === 0 ? ('user' as const) : ('assistant' as const),
    content: `内容 ${i + 1}`,
    created_at: i,
  }));
}

describe('messageListVirtualization (§250)', () => {
  it('常量取值符合设计（阈值 24 行 / overscan 2 / 估算行高 / 距底阈值 96）', () => {
    expect(VIRTUALIZE_MIN_ROWS).toBe(24);
    expect(ROW_OVERSCAN).toBe(2);
    expect(ESTIMATED_ROW_HEIGHT).toBe(160);
    expect(VIRTUAL_SCROLL_END_THRESHOLD_PX).toBe(96);
  });

  it('shouldVirtualizeMessageList：需同时满足提供滚动容器 ref 与行数 ≥ 阈值', () => {
    expect(shouldVirtualizeMessageList({ rowCount: 24, hasScrollRef: true })).toBe(true);
    expect(shouldVirtualizeMessageList({ rowCount: 23, hasScrollRef: true })).toBe(false);
    expect(shouldVirtualizeMessageList({ rowCount: 100, hasScrollRef: false })).toBe(false);
  });

  it('splitLiveTailRow：最后一行作为 live tail，其余进入虚拟列表；空数组安全', () => {
    expect(splitLiveTailRow([])).toEqual({ virtualRows: [], liveRow: null });
    expect(splitLiveTailRow(['a'])).toEqual({ virtualRows: [], liveRow: 'a' });
    expect(splitLiveTailRow(['a', 'b', 'c'])).toEqual({
      virtualRows: ['a', 'b'],
      liveRow: 'c',
    });
    // 输入不被修改
    const rows = ['a', 'b', 'c'];
    splitLiveTailRow(rows);
    expect(rows).toEqual(['a', 'b', 'c']);
  });

  it('findTurnRowIndex：standalone 按 message.id、turn 按 messages 成员定位', () => {
    const items = groupMessagesIntoTurns([
      ...makeMessages(4),
      {
        id: 'sep-1',
        session_id: 's1',
        role: 'system' as const,
        subtype: 'topic_separator',
        content: '—— 新话题 ——',
        created_at: 9,
      },
    ]);
    // m1 与 m2 同在第一个 turn 行；m3/m4 在第二行；sep-1 是 standalone 第三行
    expect(findTurnRowIndex(items, 'm1')).toBe(0);
    expect(findTurnRowIndex(items, 'm2')).toBe(0);
    expect(findTurnRowIndex(items, 'm3')).toBe(1);
    expect(findTurnRowIndex(items, 'm4')).toBe(1);
    expect(findTurnRowIndex(items, 'sep-1')).toBe(2);
    expect(findTurnRowIndex(items, 'missing')).toBe(-1);
  });

  it('computeScrollMargin：按 spacer 与滚动容器 rect 差 + scrollTop 计算，永不为负', () => {
    const scrollEl = document.createElement('div');
    const spacerEl = document.createElement('div');
    Object.defineProperty(scrollEl, 'scrollTop', { configurable: true, value: 200 });
    scrollEl.getBoundingClientRect = () => ({ top: 100 }) as DOMRect;
    // 已滚 200px：spacer 相对视口上移 200 → top = 100 + 16 - 200
    spacerEl.getBoundingClientRect = () => ({ top: 100 + 16 - 200 }) as DOMRect;
    expect(computeScrollMargin(spacerEl, scrollEl)).toBe(16);

    // scroll 还没滚（scrollTop 0）且 spacer 在容器下方 16px
    Object.defineProperty(scrollEl, 'scrollTop', { configurable: true, value: 0 });
    spacerEl.getBoundingClientRect = () => ({ top: 116 }) as DOMRect;
    expect(computeScrollMargin(spacerEl, scrollEl)).toBe(16);

    // 缺元素 → 0
    expect(computeScrollMargin(null, scrollEl)).toBe(0);
    expect(computeScrollMargin(spacerEl, null)).toBe(0);
    // 负偏移夹到 0
    spacerEl.getBoundingClientRect = () => ({ top: 50 }) as DOMRect;
    expect(computeScrollMargin(spacerEl, scrollEl)).toBe(0);
  });
});
