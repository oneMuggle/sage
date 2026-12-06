import {
  BookOpen,
  Wrench,
  ChevronDown,
  FileText,
  Zap,
  CheckCircle2,
  Loader2,
  XCircle,
} from 'lucide-react';
import { memo, useMemo, useRef, useState } from 'react';

import type { Artifact } from '../../features/artifacts/artifactApi';
import { MediaAttachment } from '../../features/chat/MediaAttachment';
import { getDisplayContract } from '../../features/chat/displayMode/resolveDisplayMode';
import { canGroupToolCalls, toolGroupSummary } from '../../features/chat/displayMode/toolGrouping';
import { useDisplayMode } from '../../features/chat/displayMode/useDisplayMode';
import { getQuotableSelection } from '../../features/chat/selectionQuote';
import { useRightPanelStore } from '../../features/right-panel/rightPanelStore';
import { useChatStreamStore } from '../../features/send-message/chatStreamStore';
import { THINKING_PLACEHOLDER } from '../../features/send-message/thinkingPlaceholder';
import { copyToClipboard } from '../../shared/lib/clipboard';
import { usePluginNames } from '../../shared/lib/hooks/usePluginNames';
import { useI18n } from '../../shared/lib/i18n';
import { hasUnclosedFence, splitStableChunks } from '../../shared/lib/markdownChunks';
import { findPluginToolOwner } from '../../shared/lib/permissionInsights';
import { isInteractiveDiagram } from '../../shared/lib/richMedia';
import type {
  BlockedAction,
  Message as MessageType,
  MessageSource,
  ToolCall,
} from '../../shared/lib/store';
import { normalizeToolCallEnvelope } from '../../shared/lib/toolCallEnvelope';
import { useAgentDirectory } from '../../shared/lib/useAgentDirectory';
import { confirmDialog } from '../../shared/ui/ConfirmDialog/confirmService';
import { ContextMenu } from '../../shared/ui/ContextMenu/ContextMenu';

import { AgentToolGroup, groupToolCallsByAgent } from './AgentToolGroup';
import { BlockedCard } from './BlockedCard';
import { CompactBanner } from './CompactBanner';
import { FactReconBlock } from './FactReconBlock';
import { MediaPdfPreview } from './MediaPdfPreview';
import { MessageActionBar } from './MessageActionBar';
import { MessageClientMeta } from './MessageClientMeta';
import {
  fileChangePaths,
  FileRefLinksProvider,
  MarkdownChunk,
  renderTextWithLinks,
  ThinkingShimmer,
  ToolCallResult,
  ToolCallTitle,
} from './MessageMarkdownParts';
import { PlanningTimeline } from './PlanningTimeline';
import { RetryBanner } from './RetryBanner';
import { SvgDiagramViewer } from './SvgDiagramViewer';
import { ThinkingDisplay } from './ThinkingDisplay';
import { ToolGroupToggle } from './ToolGroupToggle';
import { TruncationNotice } from './TruncationNotice';
import { FileChangeCards } from './changes/FileChangeCard';
import { buildMessageContextMenuItems } from './messageContextMenu';
import { formatDuration, inferToolStatus, resolveToolRenderer } from './toolRenderers';

interface MessageProps {
  message: MessageType;
  onFeedback?: (messageId: string, feedback: 'up' | 'down') => void;
  knowledgeRefs?: { id: string; title: string }[];
  attachments?: { name: string; size: number; type: string; dataUrl?: string }[];
  /** P1: 该消息是否正在流式输出 (用于 ThinkingPanel 自动展开) */
  isStreaming?: boolean;
  /** M4: 从此消息分叉新会话（非破坏性，无需确认） */
  onFork?: (messageId: string) => void;
  /** W1: 回滚到此处（对话 fork + 可选工作区快照恢复，Claude Code /rewind 对标） */
  onRewind?: (messageId: string) => void;
  /** U5': 编辑此条 user 消息并重发（分叉其前缀，原会话保留） */
  onEditResend?: (messageId: string) => void;
  /** R18-A: 重新生成此条 assistant 回答（fork 前缀 + 重发前驱 user 消息） */
  onRegenerate?: (messageId: string) => void;
  /** R17-B: 删除此条消息（两步确认，历史消息；流式中的消息不显示） */
  onDelete?: (messageId: string) => void;
  /** P0-1: 引用此条消息到输入框 */
  onQuote?: (message: MessageType) => void;
  /** 对话阅读导航 A4: 划词引用回调（右键菜单「引用选区」复用同一链路） */
  onQuoteSelection?: (text: string) => void;
  /** P0-1: 将此条消息内容保存到长期记忆 */
  onSaveToMemory?: (message: MessageType) => void;
  /** P0-6: 打开记忆浏览器并定位到该条记忆（来源可回溯） */
  onOpenMemory?: (memoryId: string) => void;
  /** M2-Task 4: 打开专家知识引用（按 source_type 跳 Wiki / 项目资料 / toast） */
  onOpenKnowledgeSource?: (source: MessageSource) => void;
  /** 第二轮 B2: 截断回答的「继续生成」（MessageList 只传给会话最后一条消息） */
  onContinue?: () => void;
  /** 第二轮 C2: 回答版本切换后的回调（MessageList 只传给会话最后一条消息） */
  onAnswerVersionChange?: () => void;
  /** right-panel R1 批次 B: tool_call_id → 产物[] 映射 —— 命中的工具卡片
   * 下渲染内联产物 chip，点击直达右侧面板产物预览（对齐 Claude） */
  artifactsByToolCall?: Record<string, Artifact[]>;
  /** R19-W1: 网页访问拦截卡片动作回调 —— 由 Chat 层处理语义（发消息/跳设置/开浏览器） */
  onBlockedAction?: (action: BlockedAction) => void;
}

// MEDIUM-5: React.memo 包装,自定义比较函数避免 ReactMarkdown 重解析
// - 仅当 message 引用变、isStreaming 变化、knowledgeRefs/attachments 引用变时才重渲染
// - 在每个 content_delta 触发 N 条历史消息重渲染的场景下,这是关键优化
function MessageComponent({
  message,
  onFeedback,
  knowledgeRefs,
  attachments,
  isStreaming,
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
  onContinue,
  onAnswerVersionChange,
  artifactsByToolCall,
  onBlockedAction,
}: MessageProps) {
  const { t } = useI18n();
  const bubbleRef = useRef<HTMLDivElement | null>(null);
  const isUser = message.role === 'user';
  const isAssistant = message.role === 'assistant';
  // M2 (2026-11-07) 群聊：assistant 气泡显示实际发言专家的头像与名字。
  const agentDirectory = useAgentDirectory();
  const senderAgent = message.sender_agent_id
    ? agentDirectory.get(message.sender_agent_id)
    : undefined;
  const senderAvatar = (() => {
    const ui = senderAgent?.persona_ui as Record<string, unknown> | undefined;
    const avatar = ui?.avatar;
    return typeof avatar === 'string' && avatar.trim() ? avatar.trim() : '🤖';
  })();
  const isSystem = message.role === 'system';
  const isError = message.content?.startsWith('[错误') ?? false;
  // 2026-10-20: LLM 重试可视化 —— 从流式 store 读当前消息的重试信息。
  // 只有「正在流式的这条消息」才显示横幅，故需 messageId 匹配。
  // 2026-10-21: 选择器只取 retryInfo，避免每次 setStreamingMeta({state}) 都
  // 把整个 streaming 对象换引用导致 Message 重渲染（ReactMarkdown 很重）。
  const retryInfo = useChatStreamStore((s) => {
    if (!isAssistant || !isStreaming || !message.session_id) return null;
    const slot = s.sessions[message.session_id]?.streaming;
    return slot && slot.messageId === message.id ? (slot.retryInfo ?? null) : null;
  });
  // 2026-10-26: 首字等待计时器 —— 从流式 store 读取开始时间，传给 ThinkingShimmer
  // 显示已等待秒数。与 retryInfo 同理，只在当前流式消息且是占位符时读取。
  const streamingStartTime = useChatStreamStore((s) => {
    if (!isAssistant || !isStreaming || !message.session_id) return undefined;
    const slot = s.sessions[message.session_id]?.streaming;
    return slot && slot.messageId === message.id ? slot.startTime : undefined;
  });
  // 2026-09-13 P0: 首个 token 到达前 content 是哨兵占位值 — 渲染 shimmer
  // 骨架而非把 "🤔 思考中…" 当 markdown 静态文本展示。agent 中间态文案
  // (思考/调用工具) 会覆盖占位值，覆盖后自动回退 markdown 渲染。
  const isThinkingPlaceholder =
    isAssistant && isStreaming === true && message.content === THINKING_PLACEHOLDER;
  // 2026-10-20: 重试期间内容仍是哨兵占位 — 只显示横幅，跳过气泡本体；
  // 否则哨兵会被当 markdown 静态文本渲染（与 2026-09-13 P0 修复意图冲突）。
  const showRetryBannerOnly = isAssistant && retryInfo !== null && isThinkingPlaceholder;
  // 2026-09 step-by-step: 多步 run 中,中间步骤可能 content="" 但有
  // tool_calls / reasoning_content。气泡只在有内容时渲染;其他部件
  // (ThinkingPanel / tool_calls) 始终渲染,确保中间步骤不会"空泡"。
  const showBubble = isUser || isSystem || (isAssistant && Boolean((message.content ?? '').trim()));

  // P1 流式分块: 已确定前缀切稳定块（memo 化跳过重解析），只有 live 尾块
  // 随 delta 全量 re-parse；非流式整体单块渲染，DOM 与旧实现一致。
  const displayContent = useMemo(
    () => message.content.replace(/<img\s+[^>]*src=["']data:[^"']*["'][^>]*\/?>/gi, ''),
    [message.content],
  );
  const chunks = useMemo(
    () =>
      isStreaming === true
        ? splitStableChunks(displayContent)
        : { stable: [], live: displayContent },
    [displayContent, isStreaming],
  );
  // 未闭合围栏: live 尾块里的半截代码降级纯文本，闭合后自动恢复高亮/mermaid
  const unclosedFence = useMemo(
    () => isStreaming === true && hasUnclosedFence(displayContent),
    [displayContent, isStreaming],
  );
  // 2026-09 修复: 历史消息的 tool_calls 从后端原样加载时是 JSON 字符串
  // (session_repo 不做 parse), 直接 .map 会崩。双态归一化。
  // R19-W1: 归一化拦截信封 —— 历史回读时 metadata 只存在于 result JSON 串内，
  // 需提升到 tc.metadata 才能渲染拦截卡片（直播路径由 chatStreamStore 同源处理）。
  const toolCalls: ToolCall[] = useMemo(() => {
    const raw = message.tool_calls;
    let list: ToolCall[] = [];
    if (Array.isArray(raw)) {
      list = raw;
    } else if (typeof raw === 'string' && raw) {
      try {
        const parsed = JSON.parse(raw) as unknown;
        if (Array.isArray(parsed)) list = parsed as ToolCall[];
      } catch {
        list = [];
      }
    }
    return list.map(normalizeToolCallEnvelope);
  }, [message.tool_calls]);
  // M2 (2026-12-01): 多智能体分组——当工具调用携带 agentId 时按智能体分组渲染
  const agentGroups = useMemo(() => groupToolCallsByAgent(toolCalls), [toolCalls]);
  // R111: 转录通用卡的插件归属后缀供数（仅带工具调用的消息启用；
  // 名单经模块级缓存合并取数，读不到则不标）。
  const pluginNames = usePluginNames(toolCalls.length > 0);
  // R38: 技能激活明细展开态
  const [skillsExpanded, setSkillsExpanded] = useState(false);
  const activatedSkills = message.activated_skills ?? [];
  // R81: 统一参考来源 —— 记忆召回 + 附件检索溯源 + 工具命中(web/wiki/MCP)
  // 收编为一个折叠区块（类文章引用列表），N=0 时整个 chip 不渲染。
  const [sourcesExpanded, setSourcesExpanded] = useState(false);
  const [pdfPreview, setPdfPreview] = useState<{
    mediaId: string;
    filename: string;
    page?: number;
  } | null>(null);
  // 思考展示档位（detail / trace / result）→ 渲染契约
  // （工具分组阈值 / 折叠默认态 / 是否展示思考面板）
  const { mode } = useDisplayMode(message.session_id, message.id);
  const contract = useMemo(() => getDisplayContract(mode), [mode]);
  const [toolGroupExpanded, setToolGroupExpanded] = useState(contract.toolGroupDefaultExpanded);
  // result 档：思考过程与可折叠工具调用统一收进一条汇总条，点一次就地展开完整明细。
  const [resultDetailExpanded, setResultDetailExpanded] = useState(false);
  const canGroup = useMemo(
    () =>
      canGroupToolCalls(
        toolCalls,
        Boolean(isStreaming),
        contract.toolGroupThreshold,
        artifactsByToolCall,
      ),
    [toolCalls, isStreaming, contract.toolGroupThreshold, artifactsByToolCall],
  );
  const isResultMode = mode === 'result';
  // 工具调用是否被收进汇总条：canGroup 已排除「被拦截 / 含图像媒体 / 产出 artifact」
  // 的特殊调用 —— 这些调用在任何档位下都逐条可见（spec §3.4）。
  const hidesToolCalls = isResultMode && canGroup;
  const showToolGroupToggle = canGroup && !isResultMode;
  // result 档只认 resultDetailExpanded：toolGroupExpanded 是挂载时的契约初值
  // （trace/detail 默认展开），若沿用会让切到 result 档的已挂载消息继续逐条显示工具卡片，
  // 与汇总条「已隐藏」的文案矛盾（验收标准 #1：切换对历史消息立即生效）。
  const showToolCards = !canGroup || (isResultMode ? resultDetailExpanded : toolGroupExpanded);
  const summary = useMemo(() => toolGroupSummary(toolCalls, canGroup), [toolCalls, canGroup]);
  // R113: 折叠组头的归属去重集（与逐卡 R111 同源同名单）——
  // 折叠态下也能一眼看出组内涉及的插件；按首次出现排序。
  const toolGroupOwners = useMemo(() => {
    if (!canGroup) return [] as string[];
    const owners = new Set<string>();
    for (const tc of toolCalls) {
      const owner = findPluginToolOwner(tc.name, pluginNames);
      if (owner) owners.add(owner);
    }
    return [...owners];
  }, [canGroup, toolCalls, pluginNames]);
  const memoryRefs = message.memory_refs ?? [];
  const ragCitations = message.rag_citations ?? [];
  const toolSources = message.sources ?? [];
  // R86: @memory: 实体引用命中（kind='memory'）——与记忆召回同渲染进记忆分组
  const memorySources = toolSources.filter((s) => s.kind === 'memory');
  const knowledgeSources = toolSources.filter((s) => s.kind === 'knowledge');
  const wikiSources = toolSources.filter((s) => s.kind === 'wiki');
  const webSources = toolSources.filter((s) => s.kind === 'web');
  const mcpSources = toolSources.filter((s) => s.kind === 'tool');
  const sourcesTotal = memoryRefs.length + ragCitations.length + toolSources.length;
  // 各分组在统一编号里的起始偏移（列表带 [1][2]… 序号, 类文章引用）
  const ragOffset = memoryRefs.length + memorySources.length;
  const wikiOffset = ragOffset + ragCitations.length;
  const knowledgeOffset = wikiOffset + wikiSources.length;
  const webOffset = knowledgeOffset + knowledgeSources.length;
  const toolOffset = webOffset + webSources.length;

  // 右键菜单 spec 打开时求值（选区/流式状态取当下值），与渲染树解耦避免 token 路径重算。
  const buildContextMenuItems = () => {
    const quotable = getQuotableSelection(window.getSelection(), bubbleRef.current);
    const selectionText = quotable?.text ?? null;
    const copy = (text: string) =>
      void copyToClipboard(text, {
        successMessage: t('contextMenu.common.copied'),
        errorMessage: t('contextMenu.common.copyFailed'),
      });
    return buildMessageContextMenuItems({
      message,
      sessionId: message.session_id,
      t,
      isStreaming,
      selectionText,
      onCopySelection: () => {
        if (selectionText) copy(selectionText);
      },
      onQuoteSelection: () => {
        if (selectionText) onQuoteSelection?.(selectionText);
      },
      onCopy: () => copy(bubbleRef.current?.textContent ?? message.content),
      onCopyMarkdown: () => copy(message.content),
      onQuote: onQuote ? () => onQuote(message) : undefined,
      onEditResend: onEditResend ? () => onEditResend(message.id) : undefined,
      onRegenerate: onRegenerate ? () => onRegenerate(message.id) : undefined,
      onFeedback: onFeedback ? (feedback) => onFeedback(message.id, feedback) : undefined,
      onFork: onFork ? () => onFork(message.id) : undefined,
      onRewind: onRewind ? () => onRewind(message.id) : undefined,
      onSaveToMemory: onSaveToMemory ? () => onSaveToMemory(message) : undefined,
      onDelete: onDelete
        ? async () => {
            const confirmed = await confirmDialog({
              title: t('contextMenu.message.deleteTitle'),
              message: t('contextMenu.message.deleteBody'),
              confirmLabel: t('common.delete'),
              danger: true,
            });
            if (confirmed) onDelete(message.id);
          }
        : undefined,
    });
  };

  // R38: 系统消息（如压缩通知）居中渲染，无头像/气泡
  // 必须在所有 Hooks 之后 return，否则违反 React Hooks 规则
  if (isSystem && message.compact_info) {
    return (
      <div className="flex justify-center my-3">
        <CompactBanner info={message.compact_info} sessionId={message.session_id} />
      </div>
    );
  }

  return (
    <div
      data-testid={isAssistant ? 'chat-message-assistant' : undefined}
      className={`flex gap-3 mb-5 w-full animate-message-enter ${isUser ? 'flex-row-reverse' : ''}`}
    >
      {/* 头像 */}
      <div
        className={`w-7 h-7 rounded-radius-sm flex-shrink-0 flex items-center justify-center text-ui-sm font-semibold ${
          isAssistant ? 'bg-primary/10 text-primary' : 'bg-bg text-muted border border-border'
        }`}
      >
        {senderAgent ? senderAvatar : isAssistant ? 'S' : isSystem ? '⏰' : 'U'}
      </div>

      <div className={`flex-1 ${isUser ? 'flex flex-col items-end' : ''}`}>
        {/* M2: 群聊发言者标注（仅群聊消息有 sender_agent_id） */}
        {senderAgent && (
          <div
            className="mb-1 flex items-center gap-1 text-ui-xs text-muted"
            data-testid={`message-sender-${message.sender_agent_id}`}
          >
            <span aria-hidden="true">{senderAvatar}</span>
            <span className="truncate">{senderAgent.name}</span>
          </div>
        )}

        {/* R38: 压缩续接行 —— 横幅置于气泡上方，摘要正文/Thinking/
            copy/regenerate/delete 等正文与 affordance 全部保留。 */}
        {message.compact_info && <CompactBanner info={message.compact_info} />}

        {/* U5 (2026-09-18): 插话标注 —— 区分"新一轮提问"与"上一轮进行中补充"，
            后者在下一迭代边界才进入 LLM 上下文，不标出来用户会以为它被忽略了。 */}
        {message.subtype === 'steering' && (
          <span
            data-testid="steering-badge"
            className="mb-1 px-1.5 py-0.5 rounded text-ui-2xs bg-primary/10 text-primary self-end"
          >
            {t('chat.steering_badge')}
          </span>
        )}

        {/* 思考展示档位 —— detail/trace 直接渲染思考面板；result 收进汇总条，点一次展开明细 */}
        <ThinkingDisplay
          isAssistant={isAssistant}
          reasoning={message.reasoning_content}
          isStreaming={isStreaming}
          mode={mode}
          contract={contract}
          resultDetailExpanded={resultDetailExpanded}
          hiddenToolCount={hidesToolCalls ? toolCalls.length : 0}
          onToggleResultDetail={() => setResultDetailExpanded((v) => !v)}
        />

        {/* 2026-11-25: 规划过程实时可见 —— 内联在 assistant 气泡内，
            位于思考面板之下、重试横幅之上。仅在当前流式输出的气泡里渲染。 */}
        {isAssistant && (
          <PlanningTimeline sessionId={message.session_id ?? null} messageId={message.id} />
        )}

        {/* 2026-11-27: 事实侦察可折叠区块 —— 让用户核对侦察到的事实是否正确完整。
            实时数据来自规划进度的 scout 阶段（仅当前流式气泡），
            落库数据来自 client_meta.scout_facts（刷新会话后仍在）。 */}
        {isAssistant && (
          <FactReconBlock
            sessionId={message.session_id ?? null}
            messageId={message.id}
            persistedFacts={message.client_meta?.scout_facts}
          />
        )}

        {/* 2026-10-20: LLM 重试横幅 —— 置于思考面板之下、工具调用之上。
            重试期间气泡内仍是占位符，横幅承担"系统正在自动恢复"的告知职责。 */}
        {isAssistant && retryInfo && <RetryBanner info={retryInfo} />}

        {/* 用户消息引用信息（附件 / @ 文件 / office 文档 / 知识库）——
            优先使用消息自带的 client_meta（刷新后由 get_messages 回读），
            兼容旧调用方通过 props 传入的映射。 */}
        <MessageClientMeta
          message={message}
          isUser={isUser}
          knowledgeRefs={knowledgeRefs}
          attachments={attachments}
        />

        {/* 工具调用展示（ReAct 模式）— 在消息内容之前，因为工具调用先于最终回答 */}
        {toolCalls.length > 0 && (showToolGroupToggle || showToolCards) && (
          <div className="mb-2 flex flex-col gap-1.5">
            {showToolGroupToggle && (
              <ToolGroupToggle
                count={toolCalls.length}
                summary={summary}
                owners={toolGroupOwners}
                expanded={toolGroupExpanded}
                onToggle={() => setToolGroupExpanded((v) => !v)}
              />
            )}
            {showToolCards &&
              (() => {
                const renderOne = (tc: ToolCall, idx: number) => {
                  const hasImage = tc.metadata?.imageData;
                  const mediaRefIds = new Set((tc.metadata?.mediaRefs ?? []).map((ref) => ref.id));
                  const extraRichMedia = (tc.metadata?.richMedia ?? []).filter(
                    (media) => !mediaRefIds.has(media.id),
                  );
                  const changePaths = message.session_id ? fileChangePaths(tc) : [];
                  const isBlocked = Boolean(tc.metadata?.blockReason);
                  const SpecializedRenderer = resolveToolRenderer(tc.name);
                  const pluginOwner = findPluginToolOwner(tc.name, pluginNames);
                  // 2026-12-05：耗时已在 chatStreamStore 打点写入 durationMs，
                  // 通用卡此前不渲染（仅专用卡有）。复用既有格式化（<1s 不显示）。
                  const durationLabel =
                    tc.durationMs != null ? formatDuration(tc.durationMs) : null;
                  // D1（2026-12-05）：通用工具卡补运行态 —— running 显示
                  // spinner，完成/失败切换对勾/红叉（专用卡已有同款状态）。
                  const toolStatus = inferToolStatus(tc);

                  const extras = (
                    <>
                      {tc.id && artifactsByToolCall?.[tc.id]?.length ? (
                        <div className="flex flex-wrap gap-1 px-2 pb-1.5">
                          {artifactsByToolCall[tc.id].map((art) => (
                            <button
                              key={art.id}
                              className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-border bg-surface hover:bg-bg-hover text-ui-2xs text-primary transition-colors"
                              onClick={() => useRightPanelStore.getState().selectArtifact(art.id)}
                              title="在右侧面板中查看"
                              data-testid="message-artifact-chip"
                            >
                              <FileText className="w-3 h-3 shrink-0" />
                              <span className="truncate max-w-48">{art.name}</span>
                            </button>
                          ))}
                        </div>
                      ) : null}
                      {hasImage && (
                        <div className="px-2 pb-2">
                          <img
                            src={tc.metadata!.imageData}
                            alt={`Diagram from ${tc.name}`}
                            className="max-w-full rounded border border-border"
                            style={{ maxHeight: '400px', backgroundColor: '#ffffff' }}
                          />
                        </div>
                      )}
                      {tc.metadata?.mediaRefs && tc.metadata.mediaRefs.length > 0 && (
                        <div className="px-2 pb-2">
                          {tc.metadata.mediaRefs.map((ref, refIdx) => (
                            <MediaAttachment
                              key={ref.id || refIdx}
                              url={ref.api_url ?? `/api/v1/media/${ref.id}`}
                              mimeType={ref.mime_type}
                              caption={`${ref.kind} — ${ref.source || tc.name}`}
                            />
                          ))}
                        </div>
                      )}
                      {extraRichMedia.length > 0 && (
                        <div className="px-2 pb-2">
                          {extraRichMedia.map((media) =>
                            isInteractiveDiagram(media) ? (
                              <SvgDiagramViewer
                                key={media.id}
                                apiUrl={media.api_url}
                                mimeType={media.mime_type}
                                title={media.title ?? undefined}
                              />
                            ) : (
                              <MediaAttachment
                                key={media.id}
                                url={media.api_url}
                                mimeType={media.mime_type}
                                caption={media.title ?? undefined}
                              />
                            ),
                          )}
                        </div>
                      )}
                    </>
                  );

                  if (SpecializedRenderer && !isBlocked) {
                    return (
                      <div key={`${tc.name}-${idx}`} className="flex flex-col gap-1.5">
                        <SpecializedRenderer tc={tc} />
                        {changePaths.length > 0 && (
                          <FileChangeCards sessionId={message.session_id} paths={changePaths} />
                        )}
                        {extras}
                      </div>
                    );
                  }

                  return (
                    <div
                      key={`${tc.name}-${idx}`}
                      className="flex flex-col gap-1.5 rounded border border-border bg-bg-subtle text-ui-sm"
                    >
                      <div className="flex flex-wrap items-center gap-1.5 px-2 py-1.5">
                        {toolStatus === 'running' ? (
                          <Loader2
                            data-testid="tool-status"
                            aria-label="运行中"
                            className="w-3 h-3 text-info animate-spin shrink-0"
                          />
                        ) : toolStatus === 'error' ? (
                          <XCircle
                            data-testid="tool-status"
                            aria-label="失败"
                            className="w-3 h-3 text-error shrink-0"
                          />
                        ) : (
                          <CheckCircle2
                            data-testid="tool-status"
                            aria-label="完成"
                            className="w-3 h-3 text-success shrink-0"
                          />
                        )}
                        <Wrench className="w-3 h-3 text-primary shrink-0" />
                        <ToolCallTitle name={tc.name} args={tc.args} />
                        <span className="font-mono text-ui-xs text-muted">{tc.name}</span>
                        {durationLabel && (
                          <span
                            data-testid="tool-duration"
                            className="text-ui-2xs tabular-nums text-muted shrink-0"
                          >
                            {durationLabel}
                          </span>
                        )}
                        {pluginOwner ? (
                          <span
                            className="text-ui-xs text-muted shrink-0"
                            data-testid={`tool-call-plugin-owner-${idx}`}
                          >
                            {t('permission.from_plugin')}: {pluginOwner}
                          </span>
                        ) : null}
                      </div>
                      {changePaths.length > 0 && (
                        <FileChangeCards sessionId={message.session_id} paths={changePaths} />
                      )}
                      {isBlocked && (
                        <BlockedCard
                          blockReason={tc.metadata!.blockReason!}
                          blockedUrl={tc.metadata?.blockedUrl}
                          suggestedActions={tc.metadata?.suggestedActions}
                          errorMessage={typeof tc.result === 'string' ? tc.result : undefined}
                          onAction={onBlockedAction}
                        />
                      )}
                      {!isBlocked && tc.result !== undefined && tc.result !== '' && !hasImage && (
                        <div className="px-2 pb-1.5">
                          <ToolCallResult result={tc.result} />
                        </div>
                      )}
                      {extras}
                    </div>
                  );
                };

                if (agentGroups) {
                  return agentGroups.map((group) => (
                    <AgentToolGroup
                      key={group.agentId}
                      agentId={group.agentId}
                      count={group.toolCalls.length}
                      hasRunning={group.hasRunning}
                    >
                      {group.toolCalls.map(({ tc, idx }) => renderOne(tc, idx))}
                    </AgentToolGroup>
                  ));
                }
                return toolCalls.map((tc, idx) => renderOne(tc, idx));
              })()}
          </div>
        )}

        {/* 消息气泡 — 2026-09 step-by-step: 空内容时不渲染,避免空白气泡。
            2026-10-21: 重试期间内容仍是哨兵占位时跳过气泡,
            否则哨兵会被当 markdown 静态文本渲染(与 P0 修复冲突)。 */}
        {showBubble && !showRetryBannerOnly && (
          <ContextMenu items={buildContextMenuItems}>
            <div
              ref={bubbleRef}
              data-error={isError ? 'true' : undefined}
              data-quote-scope="message-body"
              className={`max-w-2xl px-3.5 py-2.5 rounded-radius-sm text-ui-caption leading-relaxed ${
                isUser
                  ? 'bg-primary text-text-inverse'
                  : isError
                    ? 'bg-error/10 border border-error/40 text-error'
                    : 'bg-surface border border-border'
              }`}
            >
              {/* Message content with Markdown */}
              {isAssistant ? (
                isThinkingPlaceholder ? (
                  <ThinkingShimmer startTime={streamingStartTime} />
                ) : (
                  <FileRefLinksProvider
                    sessionId={message.session_id ?? null}
                    text={displayContent}
                    enabled={!isStreaming}
                  >
                    <div className="max-w-none max-w-3xl mx-auto w-full">
                      {/* P2: 阅读宽度约束 48rem 居中（对标主流 AI 应用），宽屏下
                        长文不再一行拉满；表格/代码块仍在容器内滚动 */}
                      {chunks.stable.map((md, i) => (
                        <MarkdownChunk key={i} md={md} />
                      ))}
                      <MarkdownChunk md={chunks.live} plainFences={unclosedFence || undefined} />
                      {/* 流式生成光标 — 跟随内容尾部闪烁（reduced-motion 全局关闭） */}
                      {isStreaming && (
                        <span
                          className="stream-cursor"
                          aria-hidden="true"
                          data-testid="stream-cursor"
                        />
                      )}
                    </div>
                  </FileRefLinksProvider>
                )
              ) : (
                <p className="whitespace-pre-wrap">{renderTextWithLinks(message.content)}</p>
              )}
            </div>
          </ContextMenu>
        )}

        {/* 底部信息 */}
        <div className="flex items-center gap-2 mt-1 text-ui-2xs text-muted">
          {/* R81: 统一参考来源 chip（记忆 + 附件检索 + 工具命中收编，
              原 memory-used / rag-citations 两个分散 chip 合并为此处） */}
          {sourcesTotal > 0 && (
            <button
              type="button"
              onClick={() => setSourcesExpanded((v) => !v)}
              className="inline-flex items-center gap-0.5 text-primary hover:underline"
              title={t('chat.sources_toggle')}
              data-testid="message-sources-toggle"
            >
              <BookOpen className="w-3 h-3" />
              {t('chat.sources_count').replace('{n}', String(sourcesTotal))}
              <ChevronDown
                className={`w-3 h-3 transition-transform ${sourcesExpanded ? 'rotate-180' : ''}`}
              />
            </button>
          )}
          {/* R38: 技能激活展示 */}
          {activatedSkills.length > 0 && (
            <button
              type="button"
              onClick={() => setSkillsExpanded((v) => !v)}
              className="inline-flex items-center gap-0.5 text-amber-600 dark:text-amber-400 hover:underline"
              title={t('chat.skills_toggle')}
              data-testid="skill-activated-toggle"
            >
              <Zap className="w-3 h-3" />
              {activatedSkills.length} {t('chat.skills_activated')}
              <ChevronDown
                className={`w-3 h-3 transition-transform ${skillsExpanded ? 'rotate-180' : ''}`}
              />
            </button>
          )}
          <span>
            {new Date(message.created_at).toLocaleTimeString([], {
              hour: '2-digit',
              minute: '2-digit',
            })}
          </span>
        </div>

        {/* R81: 统一参考来源区块 —— 记忆 / 附件检索 / 知识库 / 网页 / 工具，
            每条带统一序号 [n]（类文章引用），供用户核对来源可靠性。 */}
        {sourcesExpanded && sourcesTotal > 0 && (
          <div
            className="mt-1 p-2 rounded-radius-sm bg-bg-subtle border border-border text-ui-sm space-y-2"
            data-testid="message-sources-list"
          >
            {(memoryRefs.length > 0 || memorySources.length > 0) && (
              <div className="space-y-1">
                <div className="text-ui-xs font-medium text-muted uppercase tracking-wide">
                  {t('chat.sources_group_memory')}
                </div>
                {memoryRefs.map((ref, i) => (
                  <div key={`mem-${ref.id}-${i}`} className="flex items-start gap-1.5">
                    <span className="text-muted flex-shrink-0 font-mono">[{i + 1}]</span>
                    <span className="px-1 rounded bg-primary/10 text-primary flex-shrink-0">
                      {ref.memory_type}
                    </span>
                    {/* P0-6: 此前只展示 memory_type + 截断 preview，用户无法核对
                        "它凭什么引用了这条记忆"。可点击回溯记忆库并高亮定位。 */}
                    {onOpenMemory ? (
                      <button
                        type="button"
                        data-testid={`message-memory-ref-${ref.id}`}
                        onClick={() => onOpenMemory(ref.id)}
                        className="text-left text-text-secondary break-all hover:text-primary hover:underline"
                        title={t('chat.sources_open_memory')}
                      >
                        {ref.preview}
                      </button>
                    ) : (
                      <span className="text-text-secondary break-all">{ref.preview}</span>
                    )}
                  </div>
                ))}
                {/* R86: @memory: 实体引用命中，序号与记忆召回连续 */}
                {memorySources.map((s, i) => (
                  <div key={`memsrc-${s.title}-${i}`} className="flex items-start gap-1.5">
                    <span className="text-muted flex-shrink-0 font-mono">
                      [{memoryRefs.length + i + 1}]
                    </span>
                    <span className="px-1 rounded bg-primary/10 text-primary flex-shrink-0">
                      @memory
                    </span>
                    <span className="text-text-secondary break-all">{s.snippet || s.title}</span>
                  </div>
                ))}
              </div>
            )}

            {ragCitations.length > 0 && (
              <div className="space-y-1">
                <div className="text-ui-xs font-medium text-muted uppercase tracking-wide">
                  {t('chat.sources_group_attachment')}
                </div>
                {ragCitations.map((c, i) => (
                  <div key={`rag-${c.media_id}-${i}`} className="space-y-0.5">
                    <div className="flex items-start gap-1.5">
                      <span className="text-muted flex-shrink-0 font-mono">
                        [{ragOffset + i + 1}]
                      </span>
                      <span className="text-text-secondary font-mono break-all">
                        {c.filename || c.media_id}
                      </span>
                    </div>
                    {(c.chunks ?? []).length > 0 && (
                      <div className="pl-5 text-muted font-mono flex flex-wrap gap-x-2 gap-y-0.5">
                        {(c.chunks ?? []).map((ch) => {
                          const pageEnd = ch.page_end ?? ch.page_start;
                          const pageLabel = ch.page_start
                            ? pageEnd && pageEnd !== ch.page_start
                              ? ` · 第${ch.page_start}-${pageEnd}页`
                              : ` · 第${ch.page_start}页`
                            : '';
                          const chunkText = `#${ch.index} (${ch.score.toFixed(2)})${pageLabel}`;
                          if (!ch.page_start) {
                            return <span key={ch.index}>{chunkText}</span>;
                          }
                          return (
                            <button
                              key={ch.index}
                              type="button"
                              data-testid={`rag-chunk-page-${c.media_id}-${ch.index}`}
                              title={t('chat.attachment_status.open_pdf')}
                              onClick={() =>
                                setPdfPreview({
                                  mediaId: c.media_id,
                                  filename: c.filename || c.media_id,
                                  page: ch.page_start,
                                })
                              }
                              className="hover:text-primary hover:underline transition-colors"
                            >
                              {chunkText}
                            </button>
                          );
                        })}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}

            {wikiSources.length > 0 && (
              <div className="space-y-1">
                <div className="text-ui-xs font-medium text-muted uppercase tracking-wide">
                  {t('chat.sources_group_wiki')}
                </div>
                {wikiSources.map((s, i) => (
                  <div key={`wiki-${s.path}-${i}`} className="space-y-0.5">
                    <div className="flex items-start gap-1.5">
                      <span className="text-muted flex-shrink-0 font-mono">
                        [{wikiOffset + i + 1}]
                      </span>
                      <span className="text-text-secondary font-mono break-all">
                        {s.title || s.path}
                      </span>
                      {s.score != null && (
                        <span className="text-muted flex-shrink-0">({s.score.toFixed(2)})</span>
                      )}
                    </div>
                    {s.snippet && <div className="pl-5 text-muted break-all">{s.snippet}</div>}
                  </div>
                ))}
              </div>
            )}

            {knowledgeSources.length > 0 && (
              <div className="space-y-1">
                <div className="text-ui-xs font-medium text-muted uppercase tracking-wide">
                  {t('chat.sources_group_knowledge')}
                </div>
                {knowledgeSources.map((s, i) => {
                  const key = `k-${s.binding_id}-${s.source_type}-${s.path ?? s.material_id ?? i}`;
                  const isPrivate = s.source_type === 'specialist_private';
                  const hintKey = isPrivate
                    ? 'chat.sources_open_knowledge_private'
                    : s.source_type === 'project_material'
                      ? 'chat.sources_open_knowledge_material'
                      : 'chat.sources_open_knowledge_wiki';
                  return (
                    <div key={key} className="space-y-0.5">
                      <div className="flex items-start gap-1.5">
                        <span className="text-muted flex-shrink-0 font-mono">
                          [{knowledgeOffset + i + 1}]
                        </span>
                        <span className="px-1 rounded bg-primary/10 text-primary flex-shrink-0">
                          {s.binding_name || s.source_type}
                        </span>
                        <button
                          type="button"
                          data-testid={`message-knowledge-ref-${i}`}
                          onClick={() => onOpenKnowledgeSource?.(s)}
                          className="text-left text-text-secondary font-mono break-all hover:text-primary hover:underline"
                          title={t(hintKey)}
                        >
                          {s.title || s.path || s.material_id || s.binding_name}
                        </button>
                        {s.score != null && (
                          <span className="text-muted flex-shrink-0">({s.score.toFixed(2)})</span>
                        )}
                      </div>
                      {s.snippet && <div className="pl-5 text-muted break-all">{s.snippet}</div>}
                    </div>
                  );
                })}
              </div>
            )}

            {webSources.length > 0 && (
              <div className="space-y-1">
                <div className="text-ui-xs font-medium text-muted uppercase tracking-wide">
                  {t('chat.sources_group_web')}
                </div>
                {webSources.map((s, i) => (
                  <div key={`web-${s.url}-${i}`} className="space-y-0.5">
                    <div className="flex items-start gap-1.5">
                      <span className="text-muted flex-shrink-0 font-mono">
                        [{webOffset + i + 1}]
                      </span>
                      {s.url ? (
                        <a
                          href={s.url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="text-primary hover:underline break-all"
                        >
                          {s.title || s.url}
                        </a>
                      ) : (
                        <span className="text-text-secondary break-all">{s.title}</span>
                      )}
                    </div>
                    {s.snippet && <div className="pl-5 text-muted break-all">{s.snippet}</div>}
                  </div>
                ))}
              </div>
            )}

            {mcpSources.length > 0 && (
              <div className="space-y-1">
                <div className="text-ui-xs font-medium text-muted uppercase tracking-wide">
                  {t('chat.sources_group_tool')}
                </div>
                {mcpSources.map((s, i) => (
                  <div key={`tool-${s.server}-${s.tool}-${i}`} className="space-y-0.5">
                    <div className="flex items-start gap-1.5">
                      <span className="text-muted flex-shrink-0 font-mono">
                        [{toolOffset + i + 1}]
                      </span>
                      <span className="px-1 rounded bg-amber-500/10 text-amber-600 dark:text-amber-400 flex-shrink-0">
                        {s.server}/{s.tool}
                      </span>
                    </div>
                    {s.preview && <div className="pl-5 text-muted break-all">{s.preview}</div>}
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {/* R38: 技能激活明细（skill_activated 流事件携带，可展开） */}
        {skillsExpanded && activatedSkills.length > 0 && (
          <div
            className="mt-1 p-2 rounded-radius-sm bg-bg-subtle border border-border text-ui-sm space-y-1"
            data-testid="skill-activated-list"
          >
            {activatedSkills.map((skill) => (
              <div key={skill.name} className="flex flex-col gap-0.5">
                <div className="flex items-start gap-1.5">
                  <span className="px-1 rounded bg-amber-500/10 text-amber-600 dark:text-amber-400 flex-shrink-0">
                    技能
                  </span>
                  <span className="text-text-secondary break-all">{skill.name}</span>
                </div>
                {/* MEDIUM-3: 展示命中的触发词（extract_triggers 已小写化） */}
                {skill.triggers_matched && skill.triggers_matched.length > 0 && (
                  <div className="ml-5 flex flex-wrap gap-1">
                    {skill.triggers_matched.map((trigger, idx) => (
                      <span
                        key={idx}
                        className="px-1 py-0.5 rounded bg-bg-hover text-text-muted text-ui-xs"
                      >
                        {trigger}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}

        {/* 第二轮 B2: 触达输出上限被截断时提示；最后一条消息附带「继续生成」 */}
        {isAssistant && !isStreaming && (
          <TruncationNotice finishReason={message.finish_reason} onContinue={onContinue} />
        )}

        {/* Action buttons */}
        <MessageActionBar
          message={message}
          isStreaming={isStreaming}
          onFeedback={onFeedback}
          onFork={onFork}
          onRewind={onRewind}
          onEditResend={onEditResend}
          onRegenerate={onRegenerate}
          onDelete={onDelete}
          onQuote={onQuote}
          onSaveToMemory={onSaveToMemory}
          onAnswerVersionChange={onAnswerVersionChange}
        />
        {pdfPreview && (
          <MediaPdfPreview
            mediaId={pdfPreview.mediaId}
            filename={pdfPreview.filename}
            page={pdfPreview.page}
            onClose={() => setPdfPreview(null)}
          />
        )}
      </div>
    </div>
  );
}

export const Message = memo(MessageComponent, (prev, next) => {
  // 自定义比较:仅当 message 对象引用变化 / isStreaming 变化 / 关联数据变化时重渲染
  // ReactMarkdown 和 Prism SyntaxHighlighter 很重,跳过能显著降低 token 级重渲染成本
  return (
    prev.message === next.message &&
    prev.isStreaming === next.isStreaming &&
    prev.onContinue === next.onContinue &&
    prev.onAnswerVersionChange === next.onAnswerVersionChange &&
    prev.onFeedback === next.onFeedback &&
    prev.knowledgeRefs === next.knowledgeRefs &&
    prev.attachments === next.attachments &&
    prev.onFork === next.onFork &&
    prev.onEditResend === next.onEditResend &&
    prev.onRegenerate === next.onRegenerate &&
    prev.onDelete === next.onDelete &&
    prev.onQuote === next.onQuote &&
    prev.onQuoteSelection === next.onQuoteSelection &&
    prev.onSaveToMemory === next.onSaveToMemory &&
    prev.onOpenKnowledgeSource === next.onOpenKnowledgeSource &&
    prev.artifactsByToolCall === next.artifactsByToolCall &&
    prev.onBlockedAction === next.onBlockedAction
  );
});
export function formatMessageAuditSummary(message: MessageType, isStreaming = false): string {
  const toolCount = Array.isArray(message.tool_calls) ? message.tool_calls.length : 0;
  return `${message.id} · role=${message.role} · streaming=${isStreaming} · tools=${toolCount} · chars=${(message.content ?? '').length}`;
}

export function formatMessageAuditJson(message: MessageType, isStreaming = false): string {
  const toolCount = Array.isArray(message.tool_calls) ? message.tool_calls.length : 0;
  return JSON.stringify(
    {
      id: message.id,
      role: message.role,
      isStreaming,
      toolCallCount: toolCount,
      contentLength: (message.content ?? '').length,
    },
    null,
    2,
  );
}
