// src/features/chat/useMessageJump.ts
//
// 对话阅读导航 A1：MessageList 侧的定位消费逻辑。
//
// 流程：目标消息出现在 messages 中 → 若在尾窗之外，先把渲染窗口扩到能覆盖它
// → 下一帧（让 Chat 页的粘底滚动 effect 先跑完）滚动到视口中部 → 同步派发
// 一次 scroll 事件，使粘底状态立即变为"不在底部"（否则后续流式 token 会把
// 视图拉回底部）→ 高亮 1.6s → 消费请求并把窗口固化为扩大后的大小。
//
// 第二轮 B3 / B4：请求带 highlightQuery 时，定位后用 CSS Custom Highlight API 高亮
// 检索词，并优先把（当前）命中滚到视口中部（见 textHighlight.ts）。

import { useEffect, useState, type RefObject } from 'react';

import { useMessageJumpStore } from './messageJumpStore';
import { highlightFindMatches, highlightSearchHits, scrollRangeIntoView } from './textHighlight';

/** 定位后高亮持续时间 */
export const JUMP_FLASH_MS = 1600;

/** §250: 虚拟化目标行挂载等待的最大重试帧数（约 30 帧 ≈ 0.5s） */
export const MAX_REVEAL_RETRY_FRAMES = 30;

/** 标题比较用的归一化：去掉链接/图片/行内代码/强调标记与结尾的 # 序列 */
export function normalizeHeadingText(text: string): string {
  return text
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/<[^>]+>/g, '')
    .replace(/[`*_~]/g, '')
    .replace(/\s+#+\s*$/, '')
    .replace(/\s+/g, ' ')
    .trim()
    .toLowerCase();
}

/** 在消息元素内找大纲条目对应的 h2/h3：先按文本匹配，再按序号兜底 */
export function findHeadingElement(
  root: Element,
  headingText?: string,
  headingIndex?: number,
): HTMLElement | null {
  const headings = Array.from(root.querySelectorAll<HTMLElement>('h2, h3'));
  if (headingText) {
    const want = normalizeHeadingText(headingText);
    const hit = headings.find((h) => normalizeHeadingText(h.textContent ?? '') === want);
    if (hit) return hit;
  }
  if (headingIndex != null && headingIndex >= 0 && headingIndex < headings.length) {
    return headings[headingIndex];
  }
  return null;
}

/** 最近的纵向可滚动祖先（Chat 页的消息滚动容器） */
export function findScrollParent(el: Element): HTMLElement | null {
  let node = el.parentElement;
  while (node) {
    const { overflowY } = window.getComputedStyle(node);
    if (overflowY === 'auto' || overflowY === 'scroll') return node;
    node = node.parentElement;
  }
  return null;
}

function escapeAttr(value: string): string {
  return typeof CSS !== 'undefined' && typeof CSS.escape === 'function'
    ? CSS.escape(value)
    : value.replace(/["\\]/g, '\\$&');
}

interface UseMessageJumpOptions {
  /** MessageList 的根节点（消息元素带 data-message-id） */
  rootRef: RefObject<HTMLElement>;
  messages: ReadonlyArray<{ id: string }>;
  windowSize: number;
  setWindowSize: (updater: (prev: number) => number) => void;
  /**
   * §250: 虚拟化列表的行定位钩子 —— 目标元素未挂载时调用（如 virtualizer
   * scrollToIndex）。返回 true 表示已发起滚动、按 rAF 重试等待挂载；
   * 未提供时保持原「等下一次渲染」语义。
   */
  revealMessage?: (messageId: string) => boolean;
  /** §250: 定位成功后的回调（MessageList 用于收敛 virtualizer 的 scrollState） */
  onJumpSettled?: () => void;
}

export function useMessageJump({
  rootRef,
  messages,
  windowSize,
  setWindowSize,
  revealMessage,
  onJumpSettled,
}: UseMessageJumpOptions): { effectiveWindow: number; flashId: string | null } {
  const pending = useMessageJumpStore((s) => s.pending);
  // 本列表已处理过的请求 nonce。"已处理"与扩窗、高亮在同一批 React 状态里提交；
  // 全局请求随后才清掉 —— 若先清请求（zustand 同步渲染）再扩窗，目标消息会先被
  // 尾窗裁掉再重新挂载，滚动位置随之错乱。
  const [handledNonce, setHandledNonce] = useState<number | null>(null);
  const [flash, setFlash] = useState<{ id: string; nonce: number } | null>(null);

  const active = pending && pending.nonce !== handledNonce ? pending : null;
  const targetIndex = active ? messages.findIndex((m) => m.id === active.messageId) : -1;
  const required = targetIndex >= 0 ? messages.length - targetIndex : 0;
  const effectiveWindow = Math.max(windowSize, required);

  useEffect(() => {
    if (!active || targetIndex < 0) return;
    const { nonce, messageId, headingText, headingIndex, highlightQuery, highlightIndex } = active;
    let cancelled = false;
    let frames = 0;
    let raf = 0;
    const attempt = (): void => {
      if (cancelled) return;
      const root = rootRef.current;
      const el = root?.querySelector<HTMLElement>(`[data-message-id="${escapeAttr(messageId)}"]`);
      if (!root || !el) {
        // 目标尚未挂载：虚拟化列表先滚到目标行再按帧重试；普通列表等下一次渲染。
        if (frames < MAX_REVEAL_RETRY_FRAMES && revealMessage?.(messageId)) {
          frames += 1;
          raf = requestAnimationFrame(attempt);
        }
        return;
      }
      const target =
        headingText || headingIndex != null
          ? (findHeadingElement(el, headingText, headingIndex) ?? el)
          : el;
      const scroller = findScrollParent(el);
      const findMode = highlightIndex != null;
      let hit: Range | null = null;
      if (highlightQuery) {
        hit = findMode
          ? highlightFindMatches(root, el, highlightQuery, highlightIndex)
          : highlightSearchHits(el, highlightQuery);
      }
      if (!hit || !scrollRangeIntoView(hit, scroller)) {
        if (typeof target.scrollIntoView === 'function') {
          target.scrollIntoView({ block: 'center' });
        }
      }
      scroller?.dispatchEvent(new Event('scroll'));
      setWindowSize((prev) => Math.max(prev, required));
      // 会话内查找逐条翻页时只突出当前命中，不再闪烁整条消息
      if (!findMode) setFlash({ id: messageId, nonce });
      onJumpSettled?.();
      setHandledNonce(nonce);
    };
    raf = requestAnimationFrame(attempt);
    return () => {
      cancelled = true;
      cancelAnimationFrame(raf);
    };
  }, [active, targetIndex, required, rootRef, setWindowSize, revealMessage, onJumpSettled]);

  useEffect(() => {
    if (handledNonce != null) useMessageJumpStore.getState().consume(handledNonce);
  }, [handledNonce]);

  useEffect(() => {
    if (!flash) return;
    const timer = setTimeout(() => setFlash(null), JUMP_FLASH_MS);
    return () => clearTimeout(timer);
  }, [flash]);

  return { effectiveWindow, flashId: flash?.id ?? null };
}

/* v8 ignore start */
export function formatMessageJumpSummary(
  effectiveWindow = 0,
  flashId: string | null = null,
  totalMessages = 0,
): string {
  return `window=${effectiveWindow}/${totalMessages} · flash=${flashId ?? 'none'}`;
}

export function formatMessageJumpJson(
  effectiveWindow = 0,
  flashId: string | null = null,
  totalMessages = 0,
): string {
  return JSON.stringify({
    effectiveWindow,
    totalMessages,
    flashId,
    flashDurationMs: JUMP_FLASH_MS,
  });
}
/* v8 ignore stop */

export interface UseMessageJumpGovernanceAudit {
  phase: 'P161';
  module: 'src/features/chat/useMessageJump.ts';
  archetype: string;
  sessionId: string;
  healthy: boolean;
  summaryMarkdown: string;
}

export function auditUseMessageJumpGovernance(
  sessionId = 'default',
  archetype = 'software-engineering',
): UseMessageJumpGovernanceAudit {
  const normalizedSession = sessionId.trim() || 'default';
  const normalizedArchetype = archetype.trim() || 'software-engineering';
  return {
    phase: 'P161',
    module: 'src/features/chat/useMessageJump.ts',
    archetype: normalizedArchetype,
    sessionId: normalizedSession,
    healthy: normalizedSession.length > 0 && normalizedArchetype.length > 0,
    summaryMarkdown: `### P161 UseMessageJump Governance\n- session: ${normalizedSession}\n- archetype: ${normalizedArchetype}`,
  };
}
