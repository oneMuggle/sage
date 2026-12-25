import { useVirtualizer } from '@tanstack/react-virtual';
import { ChevronUp, Sparkles } from 'lucide-react';
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from 'react';

import type { Artifact } from '../../features/artifacts/artifactApi';
import { useArtifacts } from '../../features/artifacts/useArtifacts';
import { BtwOverlay } from '../../features/chat';
import { useMessageJump } from '../../features/chat/useMessageJump';
import type { MessageSource } from '../../shared/api/types/chatAndEventTypes';
import { useOptionalT } from '../../shared/lib/i18n';
import type { BlockedAction, Message as MessageType } from '../../shared/lib/store';

import { ChatFindBar } from './ChatFindBar';
import { Message } from './Message';
import { SelectionQuoteButton } from './SelectionQuoteButton';
import { TopicSeparator } from './TopicSeparator';
import { TurnGroup } from './TurnGroup';
import {
  computeScrollMargin,
  ESTIMATED_ROW_HEIGHT,
  findTurnRowIndex,
  ROW_OVERSCAN,
  shouldVirtualizeMessageList,
  splitLiveTailRow,
  VIRTUAL_SCROLL_END_THRESHOLD_PX,
} from './messageListVirtualization';
import { groupMessagesIntoTurns, type TurnItem } from './turnGrouping';

/** U11 (批次 C-3): 尾窗渲染步长 —— "加载更早"每次多显示的条数 */
const WINDOW_STEP = 60;

/** 对话阅读导航 A1: 定位命中后的短暂高亮（JUMP_FLASH_MS 后移除） */
const JUMP_FLASH_CLASS = 'rounded-radius-sm ring-2 ring-primary/50 bg-primary/5 transition-shadow';

/** §250: 虚拟化行高估算（模块级常量函数：避免每次渲染换引用让 virtual-core 重算） */
function estimateTurnRowHeight(): number {
  return ESTIMATED_ROW_HEIGHT;
}

/** §250: virtualizer 上 jump 定位 / scrollState 收敛用到的最小接口 */
interface VirtualScrollHandle {
  scrollToIndex: (index: number, opts?: { align?: 'start' | 'center' | 'end' | 'auto' }) => void;
  scrollToOffset: (offset: number, opts?: { align?: 'start' | 'center' | 'end' | 'auto' }) => void;
}

export interface MessageListAuditInput {
  totalCount: number;
  visibleCount: number;
  hiddenCount: number;
  turnCount: number;
  streaming: boolean;
}

export function formatMessageListAuditSnapshot(input: MessageListAuditInput): string {
  return `total=${input.totalCount}|visible=${input.visibleCount}|hidden=${input.hiddenCount}|turns=${input.turnCount}|streaming=${input.streaming ? 1 : 0}`;
}

export function formatMessageListAuditJson(input: MessageListAuditInput): string {
  return JSON.stringify({
    totalCount: input.totalCount,
    visibleCount: input.visibleCount,
    hiddenCount: input.hiddenCount,
    turnCount: input.turnCount,
    streaming: input.streaming,
  });
}

interface MessageListProps {
  messages: MessageType[];
  /** right-panel R1 批次 B: 当前会话 ID —— 拉取产物列表建立
   * tool_call_id → 产物[] 映射，供消息内联产物 chip 点击直达预览 */
  sessionId?: string | null;
  /** §250: Chat 页消息滚动容器 ref —— 提供且 turn 行数 ≥ 阈值时启用虚拟滚动 */
  scrollRef?: RefObject<HTMLElement | null>;
  /** R96: 当前会话运行状态 —— 非 running 时切换会话自动展开全部消息 */
  runStatus?: string;
  knowledgeRefs?: Record<string, { id: string; title: string }[]>;
  attachments?: Record<string, { name: string; size: number; type: string; dataUrl?: string }[]>;
  /** P1: 当前正在流式输出的消息 ID (用于 ThinkingPanel 自动展开) */
  streamingMessageId?: string | null;
  /** M4: 消息级分叉回调（提供时 user/assistant 消息显示分叉按钮） */
  onFork?: (messageId: string) => void;
  /** W1: 消息级回滚回调（对话 fork + 可选快照恢复） */
  onRewind?: (messageId: string) => void;
  /** U5': 编辑重发回调（提供时 user 消息显示编辑按钮） */
  onEditResend?: (messageId: string) => void;
  /** R18-A: 重新生成回调（提供时 assistant 消息显示重新生成按钮） */
  onRegenerate?: (messageId: string) => void;
  /** R17-B: 消息删除回调（提供时历史消息显示两步确认删除按钮） */
  onDelete?: (messageId: string) => void;
  /** P0-1: 引用到对话回调（提供时 user/assistant 消息显示"引用到对话"） */
  onQuote?: (message: MessageType) => void;
  /** 对话阅读导航 A4: 划词引用回调（提供时在消息正文选中文本会浮出"引用"按钮） */
  onQuoteSelection?: (text: string) => void;
  /** P0-1: 保存此条消息到长期记忆（提供时 user/assistant 消息显示"保存到记忆"按钮） */
  onSaveToMemory?: (message: MessageType) => void;
  /** P0-6: 打开记忆浏览器并定位到该条记忆 */
  onOpenMemory?: (memoryId: string) => void;
  /** M2-Task 4: 打开专家知识引用（按 source_type 跳 Wiki / 项目资料 / toast） */
  onOpenKnowledgeSource?: (message: MessageSource) => void;
  /** R44: 空态建议提示词点击回调 */
  onSuggestionClick?: (prompt: string) => void;
  /** R19-W1: 网页访问拦截卡片动作回调（透传给 Message → BlockedCard） */
  onBlockedAction?: (action: BlockedAction) => void;
  /** 第二轮 B2: 继续生成（只传给最后一条消息，且仅在没有流式输出时） */
  onContinue?: () => void;
  /** 第二轮 C2: 回答版本切换后的回调（同上，只传给最后一条消息） */
  onAnswerVersionChange?: () => void;
}

export function MessageList({
  messages,
  sessionId,
  scrollRef,
  runStatus,
  knowledgeRefs,
  attachments,
  streamingMessageId,
  onFork,
  onRewind,
  onEditResend,
  onRegenerate,
  onDelete,
  onQuote,
  onQuoteSelection,
  onSaveToMemory,
  onOpenMemory,
  onOpenKnowledgeSource,
  onSuggestionClick,
  onBlockedAction,
  onContinue,
  onAnswerVersionChange,
}: MessageListProps) {
  const t = useOptionalT();
  // U11: 只渲染最近 WINDOW_STEP 条, 更早的按需加载 —— 避免长会话全量
  // 重渲染(每条 Message 都可能含 ReactMarkdown/Shiki)。
  const [windowSize, setWindowSize] = useState(WINDOW_STEP);
  const firstId = messages[0]?.id;

  // right-panel R1 批次 B: 产物列表（与右侧面板共享 artifactListStore 缓存，
  // 事件驱动刷新同源）→ tool_call_id 映射，供 Message 渲染内联产物 chip。
  const { artifacts } = useArtifacts(sessionId ?? null);
  const artifactsByToolCall = useMemo(() => {
    const map: Record<string, Artifact[]> = {};
    for (const a of artifacts) {
      if (!a.tool_call_id) continue;
      (map[a.tool_call_id] ??= []).push(a);
    }
    return map;
  }, [artifacts]);

  // R96: 切会话时按运行状态决定初始窗口 —— 非 running 展开全部消息，
  // running 保持 WINDOW_STEP 避免流式更新频繁重渲染
  useEffect(() => {
    const shouldExpandAll = runStatus !== 'running';
    setWindowSize(shouldExpandAll ? Math.max(messages.length, WINDOW_STEP) : WINDOW_STEP);
    // 只在切换会话(firstId 变化)时重置, messages.length 变化不重置
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [firstId]);

  // R96: running → completed/failed 时自动展开全部消息
  useEffect(() => {
    if (runStatus !== 'running') {
      setWindowSize((prev) => Math.max(prev, messages.length));
    }
  }, [runStatus, messages.length]);

  // §250: 长会话虚拟化判定 —— 不依赖尾窗/R96（虚拟滚动本身限定挂载行数）。
  // 行单位 = TurnItem（groupMessagesIntoTurns 输出）；只有提供滚动容器 ref 时
  // 才做全量分组（plain 路径沿用尾窗分组，不重复计算）。
  // 边界：行单位是 turn —— 单 turn 内数百条消息（agent 轨迹）仍在该行内全量
  // 渲染（由 TurnGroup 折叠 + §248 content-visibility 缓解，不在本轮范围）。
  const allTurnItems = useMemo(
    () => (scrollRef != null ? groupMessagesIntoTurns(messages) : []),
    [scrollRef, messages],
  );
  const virtualize = shouldVirtualizeMessageList({
    rowCount: allTurnItems.length,
    hasScrollRef: scrollRef != null,
  });

  // 对话阅读导航 A1: 消费"定位到消息"请求 —— 目标在尾窗外时临时扩窗，
  // 定位后高亮并把窗口固化为扩大后的大小。
  const rootRef = useRef<HTMLDivElement>(null);
  const revealMessageRef = useRef<((messageId: string) => boolean) | null>(null);
  const virtualScrollRef = useRef<VirtualScrollHandle | null>(null);
  const revealMessage = useCallback((messageId: string): boolean => {
    return revealMessageRef.current ? revealMessageRef.current(messageId) : false;
  }, []);
  const settleVirtualScroll = useCallback((): void => {
    // reveal 的 scrollToIndex 会留下 virtual-core 的 scrollState（最多 reconcile
    // 5s）；用定位后的当前位置重新锚定让 reconcile 下一帧收敛并清空 —— 否则
    // 后续行高变化会把刚做的 heading/命中精确定位拉回"整行居中"。
    const handle = virtualScrollRef.current;
    if (!handle) return;
    handle.scrollToOffset(scrollRef?.current?.scrollTop ?? 0);
  }, [scrollRef]);
  const { effectiveWindow, flashId } = useMessageJump({
    rootRef,
    messages,
    windowSize,
    setWindowSize,
    revealMessage,
    onJumpSettled: settleVirtualScroll,
  });

  // §250: 虚拟化时全量行都进入虚拟列表（hiddenCount=0，无「加载更早」）；
  // plain 路径保持原尾窗语义不变。
  const hiddenCount = virtualize ? 0 : Math.max(0, messages.length - effectiveWindow);
  const visible = virtualize ? messages : messages.slice(messages.length - effectiveWindow);
  const lastId = messages[messages.length - 1]?.id;

  // ZCode 启发: 将连续 assistant/tool 消息分组为 Turn，支持折叠
  const windowedTurnItems = useMemo(
    () => (virtualize ? [] : groupMessagesIntoTurns(visible)),
    [virtualize, visible],
  );
  const turnItems = virtualize ? allTurnItems : windowedTurnItems;

  // §250: 最后一行 live tail 常驻常规文档流（ZCode live-tail 模式：流式轮不
  // 进绝对定位虚拟行，避免测高回填导致轮尾跳动/重挂载）；其余行进虚拟列表。
  const { virtualRows, liveRow } = useMemo(() => splitLiveTailRow(turnItems), [turnItems]);
  const spacerRef = useRef<HTMLDivElement>(null);
  const [scrollMargin, setScrollMargin] = useState(0);
  const getVirtualRowKey = useCallback(
    (index: number) => virtualRows[index]?.id ?? index,
    [virtualRows],
  );
  const virtualizer = useVirtualizer({
    enabled: virtualize,
    count: virtualRows.length,
    getScrollElement: () => scrollRef?.current ?? null,
    estimateSize: estimateTurnRowHeight,
    overscan: ROW_OVERSCAN,
    getItemKey: getVirtualRowKey,
    scrollMargin,
    anchorTo: 'end',
    // 负阈值 = 禁用 virtual-core 基于「虚拟列表距底距离」的 wasAtEnd 判定
    // （该距离不含 live tail：长 live tail 时会把"在 live tail 内上滚阅读"
    // 误判为贴底，行测高时整屏平移）。贴底测高补偿改由下方
    // shouldAdjustScrollPositionOnItemSizeChange 按真实容器距底距离 + 行位置
    // 谓词完成；anchorTo:'end' 仅保留「行 key 变化时锚定视口」能力。
    scrollEndThreshold: -1,
  });

  // scrollMargin：spacer 相对滚动容器顶部的偏移（p-4 包边等），布局阶段实测。
  useLayoutEffect(() => {
    if (!virtualize) return;
    const margin = computeScrollMargin(spacerRef.current, scrollRef?.current ?? null);
    setScrollMargin((prev) => (prev === margin ? prev : margin));
  }, [virtualize, firstId, sessionId, scrollRef]);

  // §250: 测高补偿谓词 + jump 定位句柄（布局阶段同步写入，不在 render 期写 ref）。
  useLayoutEffect(() => {
    virtualizer.shouldAdjustScrollPositionOnItemSizeChange = (item, delta, instance) => {
      const el = scrollRef?.current;
      if (el) {
        const distance = el.scrollHeight - el.clientHeight - el.scrollTop;
        // distance - delta：本次测高已让 DOM 长高（绝对定位子项已溢入
        // scrollHeight），校验"增长前"是否贴底，保证贴底测高补偿不丢。
        if (
          distance <= VIRTUAL_SCROLL_END_THRESHOLD_PX ||
          distance - delta <= VIRTUAL_SCROLL_END_THRESHOLD_PX
        ) {
          return true;
        }
      }
      // 非贴底：等价 virtual-core 默认口径（首测必补偿 + 仅视口上方行 +
      // 回滚方向抑制），防止上滚阅读时内容被拉回。
      const firstMeasure = !instance.itemSizeCache.has(item.key);
      return (
        item.start < (instance.scrollOffset ?? 0) &&
        (firstMeasure || instance.scrollDirection !== 'backward')
      );
    };
    revealMessageRef.current = virtualize
      ? (messageId: string): boolean => {
          const rowIndex = findTurnRowIndex(virtualRows, messageId);
          if (rowIndex < 0) return false;
          virtualizer.scrollToIndex(rowIndex, { align: 'center' });
          return true;
        }
      : null;
    virtualScrollRef.current = virtualize ? virtualizer : null;
  });

  const [copiedSnapshot, setCopiedSnapshot] = useState(false);
  const [copiedJson, setCopiedJson] = useState(false);
  const auditInput: MessageListAuditInput = {
    totalCount: messages.length,
    visibleCount: visible.length,
    hiddenCount,
    turnCount: turnItems.length,
    streaming: Boolean(streamingMessageId),
  };
  const auditSnapshot = formatMessageListAuditSnapshot(auditInput);
  const auditJson = formatMessageListAuditJson(auditInput);
  /* v8 ignore start */
  const handleCopySnapshot = async () => {
    setCopiedSnapshot(true);
    try {
      await navigator.clipboard?.writeText(auditSnapshot);
    } catch {
      // ignore clipboard errors
    }
  };
  const handleCopyJson = async () => {
    setCopiedJson(true);
    try {
      await navigator.clipboard?.writeText(auditJson);
    } catch {
      // ignore clipboard errors
    }
  };
  /* v8 ignore stop */
  const auditControls = (
    <span className="sr-only">
      <span
        role="status"
        tabIndex={0}
        data-testid="message-list-audit-copy"
        data-message-list-audit={auditSnapshot}
        aria-label="复制消息列表审计快照"
        onClick={() => void handleCopySnapshot()}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            void handleCopySnapshot();
          }
        }}
      >
        {copiedSnapshot ? '已复制' : '快照'}
      </span>
      <span
        role="status"
        tabIndex={0}
        data-testid="message-list-audit-copy-json"
        data-message-list-audit-json={auditJson}
        aria-label="复制消息列表审计 JSON"
        onClick={() => void handleCopyJson()}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            void handleCopyJson();
          }
        }}
      >
        {copiedJson ? '已复制 JSON' : 'JSON'}
      </span>
    </span>
  );

  if (messages.length === 0) {
    return (
      <div
        data-message-list-audit={auditSnapshot}
        className="flex flex-col items-center justify-center h-full text-muted"
      >
        {auditControls}
        <Sparkles className="w-8 h-8 mb-3 text-primary/40" />
        <p className="text-lg mb-1">{t('chat.empty.title')}</p>
        <p className="text-sm mb-4">{t('chat.empty.subtitle')}</p>
        {onSuggestionClick && (
          <div
            className="flex flex-col gap-2 w-full max-w-xs px-4"
            data-testid="chat-empty-suggestions"
          >
            {(
              [
                'chat.empty.suggestion_code',
                'chat.empty.suggestion_news',
                'chat.empty.suggestion_notes',
                'chat.empty.suggestion_analyze',
              ] as const
            ).map((key, idx) => {
              const prompt = t(key);
              return (
                <button
                  key={key}
                  type="button"
                  data-testid={`chat-suggestion-${idx}`}
                  onClick={() => onSuggestionClick(prompt)}
                  className="px-3 py-2 text-xs text-left rounded-radius-sm border border-border bg-surface hover:bg-bg-hover transition-colors"
                >
                  {prompt}
                </button>
              );
            })}
          </div>
        )}
      </div>
    );
  }

  const renderStandaloneMessage = (message: MessageType): ReactNode =>
    message.subtype === 'topic_separator' ? (
      <TopicSeparator content={message.content} />
    ) : (
      <Message
        message={message}
        knowledgeRefs={knowledgeRefs?.[message.id]}
        attachments={attachments?.[message.id]}
        isStreaming={message.id === streamingMessageId}
        onFork={onFork}
        onRewind={onRewind}
        onEditResend={onEditResend}
        onRegenerate={onRegenerate}
        onDelete={onDelete}
        onQuote={onQuote}
        onQuoteSelection={onQuoteSelection}
        onSaveToMemory={onSaveToMemory}
        onOpenMemory={onOpenMemory}
        onOpenKnowledgeSource={onOpenKnowledgeSource}
        artifactsByToolCall={artifactsByToolCall}
        onBlockedAction={onBlockedAction}
        onContinue={message.id === lastId && !streamingMessageId ? onContinue : undefined}
        onAnswerVersionChange={
          message.id === lastId && !streamingMessageId ? onAnswerVersionChange : undefined
        }
      />
    );

  const renderTurnItem = (item: TurnItem): ReactNode => {
    if (item.kind === 'standalone') return renderStandaloneMessage(item.message);
    return (
      <TurnGroup
        messages={item.messages}
        turnId={item.id}
        streamingMessageId={streamingMessageId}
        flashId={flashId}
        knowledgeRefs={knowledgeRefs}
        attachments={attachments}
        artifactsByToolCall={artifactsByToolCall}
        defaultExpanded={runStatus !== 'running'}
        onFork={onFork}
        onRewind={onRewind}
        onEditResend={onEditResend}
        onRegenerate={onRegenerate}
        onDelete={onDelete}
        onQuote={onQuote}
        onQuoteSelection={onQuoteSelection}
        onSaveToMemory={onSaveToMemory}
        onOpenMemory={onOpenMemory}
        onOpenKnowledgeSource={onOpenKnowledgeSource}
        onBlockedAction={onBlockedAction}
        onContinue={
          item.messages[item.messages.length - 1]?.id === lastId && !streamingMessageId
            ? onContinue
            : undefined
        }
        onAnswerVersionChange={
          item.messages[item.messages.length - 1]?.id === lastId && !streamingMessageId
            ? onAnswerVersionChange
            : undefined
        }
      />
    );
  };

  return (
    <>
      {/* 第二轮 B4: 会话内查找栏（Ctrl/Cmd+F），在列表根节点之外，自身文字不参与匹配 */}
      <ChatFindBar
        messages={messages}
        sessionId={sessionId}
        streamingMessageId={streamingMessageId}
      />
      <div
        ref={rootRef}
        data-message-list-audit={auditSnapshot}
        className={virtualize ? 'p-4' : 'p-4 space-y-4'}
      >
        {auditControls}
        {!virtualize && hiddenCount > 0 && (
          <button
            data-testid="load-earlier"
            className="mx-auto flex items-center gap-1 px-3 py-1.5 text-xs border border-border rounded-radius-sm text-text-secondary hover:bg-bg-hover transition-colors"
            onClick={() => setWindowSize((w) => w + WINDOW_STEP)}
          >
            <ChevronUp className="w-3 h-3" />
            {t('chat.empty.load_earlier').replace('{n}', String(hiddenCount))}
          </button>
        )}
        {virtualize ? (
          <>
            <div
              ref={spacerRef}
              data-testid="message-list-virtual-spacer"
              style={{
                height: `${virtualizer.getTotalSize()}px`,
                position: 'relative',
                width: '100%',
              }}
            >
              {virtualizer.getVirtualItems().map((vi) => {
                const item = virtualRows[vi.index];
                if (!item) return null;
                return (
                  <div
                    key={item.id}
                    data-index={vi.index}
                    ref={virtualizer.measureElement}
                    style={{
                      position: 'absolute',
                      top: 0,
                      left: 0,
                      width: '100%',
                      transform: `translateY(${vi.start - scrollMargin}px)`,
                    }}
                  >
                    {item.kind === 'standalone' ? (
                      <div
                        data-message-id={item.message.id}
                        data-jump-flash={flashId === item.message.id ? 'true' : undefined}
                        className={`pb-4 ${flashId === item.message.id ? JUMP_FLASH_CLASS : ''}`}
                      >
                        {renderStandaloneMessage(item.message)}
                      </div>
                    ) : (
                      <div className="pb-4">{renderTurnItem(item)}</div>
                    )}
                  </div>
                );
              })}
            </div>
            {liveRow && (
              <div key={liveRow.id} data-live-tail="true">
                {liveRow.kind === 'standalone' ? (
                  <div
                    data-message-id={liveRow.message.id}
                    data-jump-flash={flashId === liveRow.message.id ? 'true' : undefined}
                    className={flashId === liveRow.message.id ? JUMP_FLASH_CLASS : undefined}
                  >
                    {renderStandaloneMessage(liveRow.message)}
                  </div>
                ) : (
                  renderTurnItem(liveRow)
                )}
              </div>
            )}
          </>
        ) : (
          turnItems.map((item) => {
            if (item.kind === 'standalone') {
              const message = item.message;
              return (
                <div
                  key={item.id}
                  data-message-id={message.id}
                  data-jump-flash={flashId === message.id ? 'true' : undefined}
                  className={flashId === message.id ? JUMP_FLASH_CLASS : undefined}
                >
                  {renderStandaloneMessage(message)}
                </div>
              );
            }

            // kind === 'turn'
            return <div key={item.id}>{renderTurnItem(item)}</div>;
          })
        )}
      </div>
      <BtwOverlay />
      {onQuoteSelection && <SelectionQuoteButton rootRef={rootRef} onQuote={onQuoteSelection} />}
    </>
  );
}
