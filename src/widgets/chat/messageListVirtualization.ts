// src/widgets/chat/messageListVirtualization.ts
/**
 * §250 (2026-12-25) 长会话虚拟化（ZCode live-tail 模式）—— 纯函数/常量。
 *
 * 背景：MessageList 此前只做「尾窗裁剪」：running 会话渲染最近 60 条，非
 * running 会话（completed/failed/undefined）R96 自动展开**全部**消息 —— 长会话
 * （数百条）会一次挂载全部 Message（ReactMarkdown/Shiki/工具卡）。
 *
 * 方案：turn 行（groupMessagesIntoTurns 输出）为虚拟滚动单位，@tanstack/react-virtual
 * 只挂载视口附近行（overscan 2）+ 动态测高；**最后一行（live tail）常驻常规
 * 文档流**（ZCode 模式：流式轮不进入绝对定位虚拟行，避免测高回填导致轮尾跳动 /
 * 重挂载）。小会话（行数 < 阈值）或未提供滚动容器（单测）走原 plain 路径。
 */
import type { TurnItem } from './turnGrouping';

/** turn 行数达到该阈值才启用虚拟滚动（小会话保持 plain DOM，零回归面） */
export const VIRTUALIZE_MIN_ROWS = 24;

/** 视口外上下各多挂载的行数（ZCode ROW_OVERSCAN = 2：保留两轮滚动缓冲） */
export const ROW_OVERSCAN = 2;

/** 动态测高前的行高估算（px）；measureElement 会在挂载后回写实测值 */
export const ESTIMATED_ROW_HEIGHT = 160;

/** 距底阈值（px）—— 与 useChatStickyScroll 的 BOTTOM_THRESHOLD_PX 对齐 */
export const VIRTUAL_SCROLL_END_THRESHOLD_PX = 96;

export interface ShouldVirtualizeInput {
  /** 逻辑 turn 行数（groupMessagesIntoTurns(messages).length） */
  rowCount: number;
  /** 是否提供了 Chat 页消息滚动容器 ref（无容器则无法虚拟滚动） */
  hasScrollRef: boolean;
}

export function shouldVirtualizeMessageList(input: ShouldVirtualizeInput): boolean {
  return input.hasScrollRef && input.rowCount >= VIRTUALIZE_MIN_ROWS;
}

export interface LiveTailRowSplit<T> {
  /** 进入虚拟滚动的行（不含最后一行） */
  virtualRows: T[];
  /** 常驻常规文档流的最后一行（无行时为 null） */
  liveRow: T | null;
}

/** 拆出 live tail：最后一行永远留在虚拟列表之外（ZCode live-tail 模式）。 */
export function splitLiveTailRow<T>(rows: readonly T[]): LiveTailRowSplit<T> {
  if (rows.length === 0) return { virtualRows: [], liveRow: null };
  return {
    virtualRows: rows.slice(0, -1),
    liveRow: rows[rows.length - 1],
  };
}

/** 在 turn 行列表中定位某条消息所在的行下标（-1 = 不存在），供 jump 定位虚拟行。 */
export function findTurnRowIndex(rows: readonly TurnItem[], messageId: string): number {
  return rows.findIndex((row) =>
    row.kind === 'standalone'
      ? row.message.id === messageId
      : row.messages.some((m) => m.id === messageId),
  );
}

/**
 * 计算虚拟列表内容区（spacer）相对滚动容器顶部的偏移（scrollMargin）。
 * MessageList root 有 p-4 包边等布局偏移；virtualizer 的行坐标以滚动容器
 * 顶部为原点，行 transform 需减去该偏移。
 */
export function computeScrollMargin(spacerEl: Element | null, scrollEl: Element | null): number {
  if (!spacerEl || !scrollEl) return 0;
  const spacerRect = spacerEl.getBoundingClientRect();
  const scrollRect = scrollEl.getBoundingClientRect();
  const scrollTop = (scrollEl as HTMLElement).scrollTop ?? 0;
  return Math.max(0, Math.round(spacerRect.top - scrollRect.top + scrollTop));
}
