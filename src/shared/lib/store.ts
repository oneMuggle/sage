import { create } from 'zustand';

import { saveCurrentSessionId } from '../../entities/session/storage';
import { invoke } from '../api/desktopInvoke';
import type { GenerationStats, MessageDisplayMeta, MessageSource, RagCitation } from '../api/types';
export type { MessageSource } from '../api/types';
import { clientLogger } from '../log/client';

import { markBootStageOnce } from './bootStages';
import type { RichMediaRef } from './richMedia';
import { sortSessions } from './sessionOrder';
import { suppressStartupSessionRestore } from './startupRestoreGuard';

// Re-export API modules for convenience
export { sessionApi, messageApi, chatApi, memoryApi } from '../api';

// ==================== 类型定义 ====================

// 会话
export interface Session {
  id: string;
  title: string;
  created_at: number;
  updated_at: number;
  last_message_at: number | null;
  message_count: number;
  is_pinned: boolean;
  is_archived?: boolean;
  /** 2026-12-19: 显式项目归属；null/缺失 = 未归属任何项目 */
  project_id?: string | null;
  metadata?: Record<string, unknown>;
  /** M4: 分叉源会话 id（非分叉会话为 null），侧栏 fork 徽标依赖此字段 */
  fork_root?: string | null;
  /** M4: 分叉点消息 id（源会话中的 id）；null = 分叉到源会话末尾 */
  forked_at_message_id?: string | null;
  /** S1 (2026-09-06): 会话运行态（后端 sessions.run_status 透传），侧栏状态徽章数据源。
   *  idle=无运行; running/suspended=活跃; completed/failed=上一轮流终态。 */
  run_status?: string;
  /** S1: 上一轮流失败原因摘要（仅 run_status='failed' 时有值），侧栏错误 tooltip */
  last_error?: string | null;
  /** S1: 最近一次运行态迁移时间（epoch ms） */
  last_run_at?: number | null;
  /** P0-4 (UI 优化方案 2026-09-13): 最后一条 user/assistant 消息预览(截断 80 字符) */
  last_message_preview?: string | null;
  /** 2026-10-28: 性能统计 - 会话总用时（分钟），从创建到最后一次消息 */
  duration_minutes?: number | null;
  /** 2026-10-29 (feat/workspace-optimization): create_session 响应里附带的工作区信息。
   *  后端在创建会话时同步解析默认工作区并绑定。null = 连 scratch 都失败。 */
  workspace_binding?: {
    path: string;
    source: string;
    is_fallback: boolean;
  } | null;
  /** 标题生成尝试次数 (后端 `sessions.title_attempts`)；用于侧栏显示"生成标题中…"过渡态 */
  title_attempts?: number;
  /** M0 (2026-11-03): 会话绑定的专家（agents.id）；'primary' = 主助手。
   *  只影响后续轮次的 persona / 工具白名单 / 模型 / 记忆策略，不触碰历史消息。 */
  specialist_id?: string;
  /** M2 (2026-11-07): 会话类型 —— 'dm'（私聊，默认）| 'group'（群聊）。 */
  conversation_type?: 'dm' | 'group';
}

// 工具调用结构（与后端 AgentEvent 保持一致）
/** R19-W1: 网页访问被拦截时后端给出的建议操作（拦截卡片按钮）。 */
export interface BlockedAction {
  /** 动作标识: open_browser | configure_credentials | configure_proxy | view_docs */
  action: string;
  /** 按钮文案（后端已本地化） */
  label: string;
  /** 可选图标（emoji） */
  icon?: string;
  /** 动作参数（如 url / domain / topic） */
  params?: Record<string, unknown>;
}

export interface ToolCall {
  /** 后端 tool_call.id, 用于 observing 事件精确匹配 (HIGH-3 修复) */
  id?: string;
  name: string;
  args: Record<string, unknown>;
  result?: string;
  /** P2-O (2026-12-15): 流式参数草稿标记 —— 参数未生成完时的尾部预览文本。
   *  仅存在于流式 overlay 的草稿条目（永不落库）；acting 到达后转正式 ToolCall。 */
  streamingArgs?: string;
  /** P2-O: 草稿累计参数字符数（展示"已生成 N 字符"）。 */
  streamingArgsLength?: number;
  /** M1 (2026-12-01): 前端计时——工具调用耗时毫秒（result 到达时计算） */
  durationMs?: number;
  /** M2 (2026-12-01): 产生此工具调用的智能体 ID（多智能体分组渲染用） */
  agentId?: string;
  metadata?: {
    imageData?: string; // base64 data URL for inline image display
    imageFormat?: string; // 'svg' | 'png'
    // Phase 3 (2026-09-12): multimodal tool output (TTS/ASR/image generation)
    mediaRefs?: Array<{
      id: string;
      kind: string;
      mime_type: string;
      api_url?: string;
      source?: string;
    }>;
    apiUrls?: string[];
    /** P1 (2026-11-25): 富媒体引用（URL-only），供统一渲染器消费；
     *  SVG/图表 interactive=true 时走可交互查看器。 */
    richMedia?: RichMediaRef[];
    /** R19-W1: 网页访问拦截原因枚举（antibot_cf | antibot_other | login_wall |
     *  http_4xx | http_5xx | timeout | dns | render | generic）。
     *  存在时 chat 流渲染拦截卡片而非原始结果文本。 */
    blockReason?: string;
    /** R19-W1: 被拦截的目标 URL */
    blockedUrl?: string;
    /** R19-W1: 建议操作按钮 */
    suggestedActions?: BlockedAction[];
    /** 2026-12-06: 后端 tool_result.is_error 结构化失败信号（历史消息可能缺失）。 */
    isError?: boolean;
    /** 2026-12-08: 流结束时仍未返回结果 → 标记中止（避免永久 spinner）。 */
    aborted?: boolean;
  };
}

// 消息
export interface Message {
  id: string;
  session_id: string;
  role: 'user' | 'assistant' | 'system' | 'tool';
  content: string;
  created_at: number;
  model?: string;
  provider?: string;
  /** wire 上是 JSON 字符串 (session_repo 原样存取), 流式路径是数组 */
  tool_calls?: ToolCall[] | string | null;
  tool_call_id?: string;
  /** M2 (2026-11-07): assistant 行的实际发言专家（群聊气泡显示头像/名字）。 */
  sender_agent_id?: string | null;
  memory_applied?: number;
  /** R17-E: 记忆召回明细（memory_used 流事件携带，可展开查看） */
  memory_refs?: { id: string; memory_type: string; preview: string }[];
  /** R38: 本轮自动激活的技能列表（skill_activated 流事件携带） */
  activated_skills?: { name: string; triggers_matched: string[] }[];
  /** R38: 自动压缩信息（compact_triggered 流事件携带） */
  compact_info?: { before: number; after: number; removed: number };
  /** r71: 附件检索注入溯源（attachment_rag_used 流事件携带 / get_messages 回读；wire 可为 null） */
  rag_citations?: RagCitation[] | null;
  /** R81: 检索类工具命中来源（sources_used 流事件携带 / get_messages 回读；wire 可为 null） */
  sources?: MessageSource[] | null;
  reasoning_content?: string | null; // LLM 思考/推理过程（2026-09 step-by-step: 允许 null 表示该步无 reasoning 累积）
  /** 2026-09 step-by-step: 多步 ReAct 中每条 assistant 消息的步序号。null=旧消息/单步。 */
  step_index?: number | null;
  /** Task 5 (2026-09-17): 消息子类型 —— 'topic_separator' 渲染为分隔线。 */
  subtype?: string | null;
  /** 第二轮 B2: LLM 终止原因（DONE 事件 / get_messages 回读）；length = 被输出上限截断 */
  finish_reason?: string | null;
  /** 第二轮 C1: 终稿生成统计（DONE 事件 / get_messages 回读） */
  generation_stats?: GenerationStats | null;
  /** 用户消息展示元数据（附件 @文件引用 / office 引用）；落库后回读。 */
  client_meta?: MessageDisplayMeta | null;
}

// 状态接口
interface StoreState {
  // 会话状态
  sessions: Session[];
  currentSessionId: string | null;
  messages: Message[];

  // 加载状态
  isLoading: boolean;

  // 会话列表首屏加载状态：区分「正在加载」/「加载失败」/「真正为空」。
  // 初始为 true —— Sidebar 的 loadSessions 在 mount 后才触发，若初始为
  // false，首帧会把空数组渲染成「尚无会话」，与数据未加载不可区分。
  sessionsLoading: boolean;
  /** 会话列表最近一次加载失败信息；非 null 时侧栏展示可重试错误态 */
  sessionsError: string | null;

  // TM2 (DSH 对标 R11): 上下文水位（随 context_pressure 流事件更新；
  // 切换会话时清空——水位是 per-request 的临时量）
  contextPressure: {
    session_id: string;
    pressure: number;
    total_tokens: number;
    budget_tokens: number;
  } | null;
  setContextPressure: (
    cp: {
      session_id: string;
      pressure: number;
      total_tokens: number;
      budget_tokens: number;
    } | null,
  ) => void;

  // 操作方法
  /** 加载会话列表。force=true：调用方刚做过变更（新建/归档/分叉等），
   *  必须拿到变更后的结果 —— 若有 in-flight 请求则排队一次跟进刷新。 */
  loadSessions: (force?: boolean) => Promise<void>;
  /** 会话列表是否还有下一页（侧栏滚动触底时追加加载） */
  sessionsHasMore: boolean;
  /** 正在追加加载下一页（单飞行锁） */
  sessionsLoadingMore: boolean;
  loadMoreSessions: () => Promise<void>;
  setCurrentSessionId: (id: string | null) => void;
  createSession: (
    skipBinding?: boolean,
    options?: {
      participantIds?: string[];
      conversationType?: 'dm' | 'group';
      title?: string;
    },
  ) => Promise<string>;
  deleteSession: (id: string) => Promise<void>;
  /** U4': 原地更新会话元数据 (如重命名),避免整表 reload 抖动 */
  updateSession: (id: string, patch: Partial<Session>) => void;
  /** 新会话入列（项目绑定/草稿复用路径）：去重并按与后端一致的规则插入 */
  addSession: (session: Session) => void;
  /** 运行开始：本地即时标记 running 并按后端排序规则置顶（流末 loadSessions 对账） */
  markSessionRunning: (id: string) => void;

  loadMessages: (sessionId: string) => Promise<void>;
  /**
   * 追加一条消息；给 `beforeId` 时插到该消息之前（锚点不存在则退回 append）。
   * 插话回显用：DB 里 steering 行的 created_at 早于本轮 assistant 行，
   * 本地乐观副本必须落在同一相对位置，否则流末对账时气泡会跳位。
   */
  addMessage: (message: Message, beforeId?: string) => void;
  /** PR-6: 用同一 id 的新对象替换某条消息 (流式 chat 结束时写回最终 content) */
  updateMessage: (id: string, patch: Partial<Message>) => void;
  /** client_message_id 协议: DONE 携带服务端 id 后, 把乐观占位 id 原地替换 */
  replaceMessageId: (oldId: string, newId: string) => void;
  /** R17-B: 本地移除一条消息（配合 messageApi.delete 的删除入口） */
  removeMessage: (id: string) => void;
  clearMessages: () => void;
}

// ==================== Zustand Store ====================

const messageLoadGenerations = new Map<string, number>();
let latestMessageLoadToken = 0;

/** 会话列表分页大小（与后端/Electron 默认 limit 对齐）。 */
const SESSIONS_PAGE_SIZE = 100;

// 会话列表首屏加载的单飞锁 —— Sidebar 挂载与 backend:ready 重放会并发
// 触发 loadSessions，重复请求会互相覆盖结果并提前结束 loading 态。
// 注意：单飞只合并"无变化的重复刷新"；force=true 的变更方会排队一次
// 跟进刷新（见 loadSessions），否则 await 拿到的可能是变更前的旧结果。
let sessionsLoadInflight: Promise<void> | null = null;
let sessionsQueuedRefresh: Promise<void> | null = null;

export function mergeLoadedMessages(
  loadedMessages: Message[],
  localMessages: Message[],
  sessionId: string,
): Message[] {
  const sessionMessages = loadedMessages.filter((message) => message.session_id === sessionId);
  const loadedIds = new Set(sessionMessages.map((message) => message.id));
  // 2026-09 修复 (计数感知去重): 流自然结束后, 后端已用服务端 id 持久化本轮,
  // 而本地乐观副本用前端随机 UUID —— 仅按 id 去重会把两份拼在一起, 最后一轮
  // 消息重复显示。按 (role, content) 匹配且计数感知: 服务端每有一条同内容
  // 消息, 只允许"认领"一份本地副本; 服务端确实没有的(如本轮未落库)才保留。
  const serverKeyCount = new Map<string, number>();
  for (const m of sessionMessages) {
    const key = `${m.role}\u0000${m.content}`;
    serverKeyCount.set(key, (serverKeyCount.get(key) ?? 0) + 1);
  }
  // R38 (2026-09-18): 压缩通知单独去重。本地合成的即时通知是 role=system，
  // 持久化的续接摘要行是 role=assistant 且 content 是 LLM 写的摘要 ——
  // (role, content) 双双不同，上面的计数去重无法命中，同一压缩会留下两条
  // 通知。改为按 compact_info 深度相等剔除本地那条。
  const serverCompactKeys = new Set(
    sessionMessages.filter((m) => m.compact_info).map((m) => JSON.stringify(m.compact_info)),
  );
  const mergedMessages = [
    ...sessionMessages,
    ...localMessages.filter((message) => {
      if (message.session_id !== sessionId || loadedIds.has(message.id)) return false;
      // R38: 本地合成压缩通知与持久化续接行按 compact_info 去重
      if (message.compact_info && serverCompactKeys.has(JSON.stringify(message.compact_info))) {
        return false;
      }
      const key = `${message.role}\u0000${message.content}`;
      const remaining = serverKeyCount.get(key) ?? 0;
      if (remaining > 0) {
        serverKeyCount.set(key, remaining - 1);
        return false;
      }
      return true;
    }),
  ];

  return mergedMessages;
}

export const useStore = create<StoreState>((set, _get) => ({
  // 初始状态
  sessions: [],
  currentSessionId: null,
  messages: [],
  contextPressure: null,
  setContextPressure: (cp) => set({ contextPressure: cp }),
  isLoading: false,
  sessionsLoading: true,
  sessionsError: null,
  sessionsHasMore: false,
  sessionsLoadingMore: false,

  // 加载会话列表（首页；已加载过多页时按已加载条数刷新，避免滚动位置被重置）
  loadSessions: (force = false) => {
    const run = async (): Promise<void> => {
      set({ sessionsLoading: true, sessionsError: null });
      try {
        const limit = Math.max(SESSIONS_PAGE_SIZE, _get().sessions.length);
        const sessions = await invoke<Session[]>('list_sessions', { limit, offset: 0 });
        // 边界校验：IPC 异常响应（undefined/非数组）不得写入 sessions ——
        // 否则按数组消费 store 的组件/动作会连锁抛错；保留上一次有效列表。
        if (!Array.isArray(sessions)) {
          clientLogger.warn('store.loadSessions: non-array response ignored', {
            responseType: typeof sessions,
          });
          set({ sessionsLoading: false });
          return;
        }
        set({
          sessions,
          sessionsHasMore: sessions.length >= limit,
          sessionsLoadingMore: false,
          sessionsLoading: false,
        });
        markBootStageOnce('sessions_loaded');
      } catch (error) {
        set({ sessionsLoading: false, sessionsError: String(error) });
        clientLogger.error('store.loadSessions failed', { error: String(error) });
      }
    };

    if (sessionsLoadInflight && !force) {
      return sessionsLoadInflight;
    }
    if (sessionsLoadInflight && force) {
      // 变更方要求最新结果：在现有请求之后排队一次跟进刷新，并把它的
      // promise 返回给调用方（await 语义即"看到变更后的列表"）。
      if (!sessionsQueuedRefresh) {
        sessionsQueuedRefresh = sessionsLoadInflight.then(() => {
          const follow = run();
          sessionsLoadInflight = follow;
          void follow.finally(() => {
            if (sessionsLoadInflight === follow) sessionsLoadInflight = null;
            sessionsQueuedRefresh = null;
          });
          return follow;
        });
      }
      return sessionsQueuedRefresh;
    }

    const flight = run();
    sessionsLoadInflight = flight;
    void flight.finally(() => {
      if (sessionsLoadInflight === flight) sessionsLoadInflight = null;
    });
    return flight;
  },

  // 追加下一页（单飞行锁；按 id 去重，容忍并发变更导致的 offset 漂移）
  loadMoreSessions: async () => {
    const state = _get();
    if (state.sessionsLoadingMore || !state.sessionsHasMore) return;
    set({ sessionsLoadingMore: true });
    try {
      const page = await invoke<Session[]>('list_sessions', {
        limit: SESSIONS_PAGE_SIZE,
        offset: state.sessions.length,
      });
      const current = _get().sessions;
      const seen = new Set(current.map((s) => s.id));
      const merged = [...current, ...page.filter((s) => !seen.has(s.id))];
      set({
        sessions: merged,
        sessionsHasMore: page.length === SESSIONS_PAGE_SIZE,
        sessionsLoadingMore: false,
      });
    } catch (error) {
      set({ sessionsLoadingMore: false });
      clientLogger.error('store.loadMoreSessions failed', { error: String(error) });
    }
  },

  // 设置当前会话
  setCurrentSessionId: (id) => {
    if (_get().currentSessionId !== id) {
      latestMessageLoadToken += 1;
      // TM2: 切换会话清空水位（per-request 临时量，不跨会话残留）
      set({ currentSessionId: id, isLoading: false, contextPressure: null });
    }
    void saveCurrentSessionId(id);
  },

  // 创建会话
  // 2026-11-20 (feat/default-workspace): skipBinding=true 时后端调 resolve_to_default()，
  // 将会话绑定到默认工作区 ~/Sage/（source="default"）。用于前端用户选择"默认工作区"的场景，
  // 此时所有工作区相关工具均可用。语义对齐主流 AI 应用 (Cursor 用 $HOME / Cline 用 ~/Desktop)。
  // 旧行为（skipBinding=true → 无工作区 → 工具全失效）已废弃。
  createSession: async (
    skipBinding = false,
    options?: { participantIds?: string[]; conversationType?: 'dm' | 'group'; title?: string },
  ) => {
    // 用户明确新建会话：尊重该动作，启动期的"恢复上次会话"不得再把
    // 用户拽回旧会话。
    suppressStartupSessionRestore();
    try {
      // 2026-10-29 (feat/workspace-optimization): 把 Electron 嗅探到的 cwd 项目根
      // 作为决策链的低优先级参考输入传给后端；后端统一走 DefaultWorkspaceResolver，
      // 前端不再自行推导或 auto-bind。
      let detectedRoot: string | null = null;
      if (!skipBinding) {
        // skipBinding=true 时不嗅探，避免 detected_root 触发自动绑定
        try {
          detectedRoot = (await window.electronAPI?.getDetectedProjectRoot?.()) ?? null;
        } catch (err: unknown) {
          clientLogger.warn('store.createSession: getDetectedProjectRoot failed', {
            error: String(err),
          });
        }
      }
      const session = await invoke<Session>('create_session', {
        title: options?.title ?? '新对话',
        detectedRoot,
        skipWorkspaceBinding: skipBinding,
        ...(options?.participantIds?.length ? { participant_ids: options.participantIds } : {}),
        ...(options?.conversationType ? { conversation_type: options.conversationType } : {}),
      });
      set((state) => ({
        // 2026-11-19 实时排序：与 addSession/markSessionRunning 共享同一排序规则，
        // 消除"本地 prepend 顺序与后端 SQL 顺序暂时不一致"的窗口。
        sessions: sortSessions([session, ...state.sessions]),
        currentSessionId: session.id,
      }));
      return session.id;
    } catch (error) {
      clientLogger.error('store.createSession failed', { error: String(error) });
      throw error;
    }
  },

  // U4': 原地更新会话元数据 (重命名等)——不 reload,侧栏/聊天头部即时同步
  updateSession: (id, patch) => {
    set((state) => ({
      sessions: state.sessions.map((s) => (s.id === id ? { ...s, ...patch } : s)),
    }));
  },

  // 2026-11-19 实时排序：新会话入列。id 已存在则 no-op；排序规则与后端
  // SessionRepository.list() 严格一致（pinned → running → updated_at）。
  addSession: (session) => {
    set((state) => {
      if (state.sessions.some((s) => s.id === session.id)) return {};
      return { sessions: sortSessions([session, ...state.sessions]) };
    });
  },

  // 2026-11-19 实时排序：运行开始立即置顶。后端 run_started 事件与流末
  // loadSessions() 以服务端真值对账；last_error 清空与服务端语义一致
  // （update_run_status 传 error=None 时清旧错误）。
  markSessionRunning: (id) => {
    set((state) => {
      const target = state.sessions.find((s) => s.id === id);
      if (!target) return {};
      const updated: Session = {
        ...target,
        run_status: 'running',
        last_message_at: Date.now(),
        last_error: null,
      };
      return {
        sessions: sortSessions(state.sessions.map((s) => (s.id === id ? updated : s))),
      };
    });
  },

  // 删除会话
  deleteSession: async (id) => {
    try {
      await invoke('delete_session', { id });
      set((state) => ({
        sessions: state.sessions.filter((s) => s.id !== id),
        currentSessionId: state.currentSessionId === id ? null : state.currentSessionId,
        messages: state.currentSessionId === id ? [] : state.messages,
      }));
    } catch (error) {
      clientLogger.error('store.deleteSession failed', { error: String(error) });
    }
  },

  // 加载消息
  loadMessages: async (sessionId) => {
    const generation = (messageLoadGenerations.get(sessionId) ?? 0) + 1;
    messageLoadGenerations.set(sessionId, generation);
    const requestToken = ++latestMessageLoadToken;

    try {
      set({ isLoading: true });
      // 2026-09 修复: 缺省 limit=100 会把长会话截断在前 100 条且无翻页
      // 补偿 —— 与 fork/export/compact 的全量读取同口径 (仓库内既有实践)。
      const loadedMessages = await invoke<Message[]>('get_messages', {
        sessionId,
        limit: 100000,
      });
      set((state) => {
        const isLatestRequest = messageLoadGenerations.get(sessionId) === generation;
        if (!isLatestRequest || state.currentSessionId !== sessionId) {
          return requestToken === latestMessageLoadToken ? { isLoading: false } : {};
        }

        return {
          messages: mergeLoadedMessages(loadedMessages, state.messages, sessionId),
          isLoading: false,
        };
      });
      markBootStageOnce('messages_loaded');
    } catch (error) {
      clientLogger.error('store.loadMessages failed', { error: String(error) });
      set(() => (requestToken === latestMessageLoadToken ? { isLoading: false } : {}));
    }
  },

  // 添加消息。
  // 会话守卫 (2026-09 修复): 只把属于当前会话的消息追加进可见列表。
  // messages 是单数组而非按会话分桶, 后台会话 (U5 忙时队列 flush /
  // 并行流 / reattach) 的乐观消息若无条件 append, 会实时"长"进用户
  // 正在看的会话; 这些消息由后端持久化, 切回时经 loadMessages 正常装载。
  addMessage: (message, beforeId) => {
    set((state) => {
      if (state.currentSessionId != null && message.session_id !== state.currentSessionId) {
        return state;
      }
      const anchorIdx = beforeId ? state.messages.findIndex((m) => m.id === beforeId) : -1;
      if (anchorIdx < 0) return { messages: [...state.messages, message] };
      const next = [...state.messages];
      next.splice(anchorIdx, 0, message);
      return { messages: next };
    });
  },

  // PR-6: 按 id 替换 (流式 chat 把占位 assistant 写回最终 content)
  updateMessage: (id, patch) => {
    set((state) => ({
      messages: state.messages.map((m) => (m.id === id ? { ...m, ...patch } : m)),
    }));
  },

  // client_message_id 协议: DONE 携带服务端 id 后原地替换乐观占位 id ——
  // 此后 loadMessages 对账按 id 精确命中, 不再依赖 (role, content) 计数兜底。
  replaceMessageId: (oldId, newId) => {
    set((state) => ({
      messages: state.messages.map((m) => (m.id === oldId ? { ...m, id: newId } : m)),
    }));
  },

  // R17-B: 本地移除一条消息
  removeMessage: (id) => {
    set((state) => ({
      messages: state.messages.filter((m) => m.id !== id),
    }));
  },

  // 清空消息
  clearMessages: () => {
    set({ messages: [] });
  },
}));

// ==================== 缓存策略 ====================

// 消息缓存 (内存中缓存)
const messageCache = new Map<string, { messages: Message[]; timestamp: number }>();
const MESSAGE_CACHE_TTL = 5 * 60 * 1000; // 5分钟

/**
 * 获取缓存的消息
 * @param sessionId 会话ID
 * @returns 缓存的消息或null
 */
export function getCachedMessages(sessionId: string): Message[] | null {
  const cached = messageCache.get(sessionId);
  if (cached && Date.now() - cached.timestamp < MESSAGE_CACHE_TTL) {
    return cached.messages;
  }
  messageCache.delete(sessionId);
  return null;
}

/**
 * 设置消息缓存
 * @param sessionId 会话ID
 * @param messages 消息列表
 */
export function setCachedMessages(sessionId: string, messages: Message[]): void {
  messageCache.set(sessionId, {
    messages,
    timestamp: Date.now(),
  });
}

/**
 * 清除指定会话的缓存
 * @param sessionId 会话ID
 */
export function clearCachedMessages(sessionId?: string): void {
  if (sessionId) {
    messageCache.delete(sessionId);
  } else {
    messageCache.clear();
  }
}

/**
 * 清理过期缓存
 */
export function cleanupExpiredCache(): void {
  const now = Date.now();
  for (const [key, value] of messageCache.entries()) {
    if (now - value.timestamp > MESSAGE_CACHE_TTL) {
      messageCache.delete(key);
    }
  }
}

export function formatStoreSessionSummary(
  sessions: Session[],
  currentSessionId: string | null,
  messageCount: number,
): string {
  return `${sessions.length} sessions · current ${currentSessionId ?? 'none'} · ${messageCount} messages`;
}

export function formatStoreSessionJson(
  sessions: Session[],
  currentSessionId: string | null,
  messageCount: number,
): string {
  return JSON.stringify(
    {
      schema: 'sage.shared.store_snapshot.v1',
      sessionCount: sessions.length,
      currentSessionId,
      messageCount,
      pinnedCount: sessions.filter((s) => s.is_pinned).length,
    },
    null,
    2,
  );
}

export function auditStoreGovernance(): string {
  return JSON.stringify(
    {
      schema: 'sage.shared.lib.store.governance.v1',
      phase: 'P180',
      emptySummary: formatStoreSessionSummary([], null, 0),
    },
    null,
    2,
  );
}
