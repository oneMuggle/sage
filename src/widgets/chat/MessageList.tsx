import { ChevronUp, Sparkles } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';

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
import { groupMessagesIntoTurns } from './turnGrouping';

/** U11 (批次 C-3): 尾窗渲染步长 —— "加载更早"每次多显示的条数 */
const WINDOW_STEP = 60;

/** 对话阅读导航 A1: 定位命中后的短暂高亮（JUMP_FLASH_MS 后移除） */
const JUMP_FLASH_CLASS = 'rounded-radius-sm ring-2 ring-primary/50 bg-primary/5 transition-shadow';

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
  /** P0-1: 保存此条消息到长期记忆（提供时 user/assistant 消息显示"保存到记忆"） */
  onSaveToMemory?: (message: MessageType) => void;
  /** P0-6: 打开记忆浏览器并定位到该条记忆 */
  onOpenMemory?: (memoryId: string) => void;
  /** M2-Task 4: 打开专家知识引用（按 source_type 跳 Wiki / 项目资料 / toast） */
  onOpenKnowledgeSource?: (source: MessageSource) => void;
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

  // 对话阅读导航 A1: 消费"定位到消息"请求 —— 目标在尾窗外时临时扩窗，
  // 定位后高亮并把窗口固化为扩大后的大小。
  const rootRef = useRef<HTMLDivElement>(null);
  const { effectiveWindow, flashId } = useMessageJump({
    rootRef,
    messages,
    windowSize,
    setWindowSize,
  });

  const hiddenCount = Math.max(0, messages.length - effectiveWindow);
  const visible = messages.slice(messages.length - effectiveWindow);
  const lastId = messages[messages.length - 1]?.id;

  // ZCode 启发: 将连续 assistant/tool 消息分组为 Turn，支持折叠
  const turnItems = useMemo(() => groupMessagesIntoTurns(visible), [visible]);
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

  return (
    <>
      {/* 第二轮 B4: 会话内查找栏（Ctrl/Cmd+F），在列表根节点之外，自身文字不参与匹配 */}
      <ChatFindBar messages={messages} />
      <div ref={rootRef} data-message-list-audit={auditSnapshot} className="p-4 space-y-4">
        {auditControls}
        {hiddenCount > 0 && (
          <button
            data-testid="load-earlier"
            className="mx-auto flex items-center gap-1 px-3 py-1.5 text-xs border border-border rounded-radius-sm text-text-secondary hover:bg-bg-hover transition-colors"
            onClick={() => setWindowSize((w) => w + WINDOW_STEP)}
          >
            <ChevronUp className="w-3 h-3" />
            {t('chat.empty.load_earlier').replace('{n}', String(hiddenCount))}
          </button>
        )}
        {turnItems.map((item) => {
          if (item.kind === 'standalone') {
            const message = item.message;
            return (
              <div
                key={item.id}
                data-message-id={message.id}
                data-jump-flash={flashId === message.id ? 'true' : undefined}
                className={flashId === message.id ? JUMP_FLASH_CLASS : undefined}
              >
                {message.subtype === 'topic_separator' ? (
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
                    onContinue={
                      message.id === lastId && !streamingMessageId ? onContinue : undefined
                    }
                    onAnswerVersionChange={
                      message.id === lastId && !streamingMessageId
                        ? onAnswerVersionChange
                        : undefined
                    }
                  />
                )}
              </div>
            );
          }

          // kind === 'turn'
          return (
            <div key={item.id}>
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
            </div>
          );
        })}
      </div>
      <BtwOverlay />
      {onQuoteSelection && <SelectionQuoteButton rootRef={rootRef} onQuote={onQuoteSelection} />}
    </>
  );
}
