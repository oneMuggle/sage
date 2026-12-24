import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';

import {
  useChatStreamStore,
  type StreamingState,
  type TaskBoardState,
} from '../../features/send-message/chatStreamStore';
import { restoreRunToBoard } from '../../features/send-message/orchestrationEvents';
import type { StreamingToolDraft } from '../../features/send-message/toolCallDraft';
import { orchRunClient } from '../../shared/api/orchRunClient';
import type { Message as MessageType, ToolCall } from '../../shared/lib/store';

const BOTTOM_THRESHOLD_PX = 96;

export function useChatStickyScroll({
  currentSessionId,
  messages,
  streamingMessageId,
  taskBoard,
}: {
  currentSessionId: string | null;
  messages: MessageType[];
  streamingMessageId: string | null;
  taskBoard: TaskBoardState | null | undefined;
}) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const wasAtBottomRef = useRef(true);
  const lastMsgLengthRef = useRef(0);
  const scrollRafRef = useRef<number | null>(null);
  const programmaticTopRef = useRef<number | null>(null);
  const [showScrollToBottom, setShowScrollToBottom] = useState(false);
  const lastMsg = messages[messages.length - 1];
  const previousMessagesRef = useRef<typeof messages>([]);

  // 单帧内合并的滚底调度（layout effect 与流式 store 订阅共用）。
  const scheduleScroll = useCallback((): void => {
    if (scrollRafRef.current !== null) return;
    scrollRafRef.current = requestAnimationFrame(() => {
      scrollRafRef.current = null;
      const el = scrollRef.current;
      if (!el) return;
      const top = el.scrollHeight;
      programmaticTopRef.current = top;
      el.scrollTop = top;
    });
  }, []);

  useEffect(() => {
    wasAtBottomRef.current = true;
    lastMsgLengthRef.current = 0;
    previousMessagesRef.current = [];
    setShowScrollToBottom(false);
  }, [currentSessionId]);

  useLayoutEffect(() => {
    const prevLength = lastMsgLengthRef.current;
    const currentLength = messages.length;
    const previousMessages = previousMessagesRef.current;
    const addedUserMessage =
      currentLength > prevLength &&
      messages.slice(previousMessages.length).some((message) => message.role === 'user');
    lastMsgLengthRef.current = currentLength;
    previousMessagesRef.current = messages;

    if (!addedUserMessage && !wasAtBottomRef.current) return;
    scheduleScroll();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- messages 本身不加入 deps
  }, [
    messages.length,
    lastMsg?.content,
    lastMsg?.reasoning_content,
    lastMsg?.tool_calls?.length,
    streamingMessageId,
    scheduleScroll,
  ]);

  // 2026-12-24 (§249): §249 订阅拆分后 messages prop 不再随流式内容变化 ——
  // 通过 store 订阅（非 React 渲染路径）跟随流式内容/推理/工具增量自动滚底。
  // 引用比较（streaming 对象 / 工具数组 / 草稿数组）：等长替换与草稿参数增长
  // 也会换引用，不像长度签名会漏；无长字符串比较成本。
  useEffect(() => {
    if (!currentSessionId || !streamingMessageId) return;
    let lastStreaming: StreamingState | null = null;
    let lastToolCalls: ToolCall[] | null = null;
    let lastDrafts: StreamingToolDraft[] | null = null;
    const unsub = useChatStreamStore.subscribe((state) => {
      const slots = state.sessions[currentSessionId];
      const streaming = slots?.streaming;
      if (!streaming || streaming.messageId !== streamingMessageId) return;
      const toolCalls = slots.streamingToolCalls;
      const drafts = slots.streamingToolDrafts;
      if (streaming === lastStreaming && toolCalls === lastToolCalls && drafts === lastDrafts) {
        return;
      }
      lastStreaming = streaming;
      lastToolCalls = toolCalls;
      lastDrafts = drafts;
      if (!wasAtBottomRef.current) return;
      scheduleScroll();
    });
    return unsub;
  }, [currentSessionId, streamingMessageId, scheduleScroll]);

  useEffect(
    () => () => {
      if (scrollRafRef.current !== null) {
        cancelAnimationFrame(scrollRafRef.current);
        scrollRafRef.current = null;
      }
    },
    [],
  );

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;

    const onScroll = () => {
      if (programmaticTopRef.current !== null && el.scrollTop !== programmaticTopRef.current) {
        programmaticTopRef.current = null;
        if (scrollRafRef.current !== null) {
          cancelAnimationFrame(scrollRafRef.current);
          scrollRafRef.current = null;
        }
      }
      const distance = el.scrollHeight - el.clientHeight - el.scrollTop;
      const atBottom = distance <= BOTTOM_THRESHOLD_PX;
      wasAtBottomRef.current = atBottom;
      setShowScrollToBottom(!atBottom);
    };
    el.addEventListener('scroll', onScroll, { passive: true });
    onScroll();
    return () => {
      el.removeEventListener('scroll', onScroll);
    };
  }, [streamingMessageId]);

  useEffect(() => {
    if (taskBoard && !taskBoard.dispatchedAt && scrollRef.current) {
      const planCard = scrollRef.current.querySelector('[data-testid="plan-card"]');
      if (planCard && typeof planCard.scrollIntoView === 'function') {
        planCard.scrollIntoView({ behavior: 'smooth', block: 'center' });
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 仅跟踪 runId + dispatchedAt 变化
  }, [taskBoard?.runId, taskBoard?.dispatchedAt]);

  useEffect(() => {
    if (!currentSessionId) return;
    let cancelled = false;
    const { getState } = useChatStreamStore;
    const slots = getState().sessions[currentSessionId];
    if (slots?.streaming || slots?.taskBoard) return;
    orchRunClient
      .listSessionRuns(currentSessionId)
      .then((resp) => {
        if (cancelled) return;
        const run = resp.runs[0];
        if (!run) return;
        const restored = restoreRunToBoard(run);
        if (!restored) return;
        const board: TaskBoardState = {
          runId: run.run_id,
          plan: restored.plan,
          statuses: restored.statuses,
          progress: restored.progress,
          dispatchedAt: restored.dispatchedAt,
          confirmedAt: restored.confirmedAt,
          endedAt: restored.endedAt,
        };
        useChatStreamStore.getState().setTaskBoard(currentSessionId, board);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [currentSessionId]);

  const scrollToLatest = () => {
    const el = scrollRef.current;
    if (!el) return;
    el.scrollTop = el.scrollHeight;
    wasAtBottomRef.current = true;
    setShowScrollToBottom(false);
  };

  return {
    scrollRef,
    showScrollToBottom,
    scrollToLatest,
  };
}

export function auditUseChatStickyScrollGovernance(
  state: {
    stickToBottom?: boolean;
    scrollThresholdPx?: number;
    isStreaming?: boolean;
  } = {},
): {
  module: 'src/pages/chat/useChatStickyScroll.ts';
  phase: 'P142';
  stickToBottom: boolean;
  scrollThresholdPx: number;
  isStreaming: boolean;
  healthy: boolean;
} {
  const stickToBottom = state.stickToBottom !== false;
  const scrollThresholdPx =
    typeof state.scrollThresholdPx === 'number' && Number.isFinite(state.scrollThresholdPx)
      ? Math.max(0, Math.trunc(state.scrollThresholdPx))
      : 80;
  const isStreaming = Boolean(state.isStreaming);
  return {
    module: 'src/pages/chat/useChatStickyScroll.ts',
    phase: 'P142',
    stickToBottom,
    scrollThresholdPx,
    isStreaming,
    healthy: scrollThresholdPx >= 0,
  };
}
