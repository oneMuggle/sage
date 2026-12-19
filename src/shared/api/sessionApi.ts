/**
 * Sage API - Session API
 */

import { emitSessionModelOverrideChanged } from '../lib/effectiveChatModel';

import { invoke } from './desktopInvoke';
import type {
  ConversationParticipant,
  Message,
  Session,
  SessionCompactResult,
  RecapResponse,
  SessionExportResult,
  SessionLineage,
  SessionRetreatResult,
} from './types';
import { ApiException, handleApiError, isValidSessionId, withRetry } from './utils';

export const sessionApi = {
  async create(
    title: string = '新对话',
    options?: {
      participantIds?: string[];
      specialistId?: string;
      conversationType?: 'dm' | 'group';
    },
  ): Promise<Session> {
    // 标题原文直传: React 渲染层负责转义, 此处转义会让标题以 HTML 实体形式落库
    return withRetry(async () => {
      try {
        const session = await invoke<Session>('create_session', {
          title,
          ...(options?.participantIds?.length ? { participant_ids: options.participantIds } : {}),
          ...(options?.specialistId ? { specialist_id: options.specialistId } : {}),
          ...(options?.conversationType ? { conversation_type: options.conversationType } : {}),
        });
        return session;
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /**
   * 会话列表（分页）。
   *
   * - 缺省参数保持既有行为：第一页 100 条、只含未归档；
   * - `archived: true` 只返回已归档会话（侧栏归档视图）。
   */
  async list(opts?: { limit?: number; offset?: number; archived?: boolean }): Promise<Session[]> {
    return withRetry(async () => {
      try {
        // 只下发显式参数；无参调用保持 invoke('list_sessions') 的既有形状。
        const args: Record<string, unknown> = {};
        if (opts?.limit != null) args.limit = opts.limit;
        if (opts?.offset != null) args.offset = opts.offset;
        if (opts?.archived != null) args.archived = opts.archived;
        if (Object.keys(args).length === 0) {
          return await invoke<Session[]>('list_sessions');
        }
        return await invoke<Session[]>('list_sessions', args);
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  async get(id: string): Promise<Session> {
    // 验证会话ID
    if (!isValidSessionId(id)) {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: '无效的会话ID格式',
        details: { sessionId: id },
      });
    }

    return withRetry(async () => {
      try {
        return await invoke<Session>('get_session', { id });
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  async delete(id: string): Promise<void> {
    // 验证会话ID
    if (!isValidSessionId(id)) {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: '无效的会话ID格式',
        details: { sessionId: id },
      });
    }

    return withRetry(async () => {
      try {
        await invoke('delete_session', { id });
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  async getMessages(sessionId: string, limit = 100000): Promise<Message[]> {
    // 验证会话ID
    if (!isValidSessionId(sessionId)) {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: '无效的会话ID格式',
        details: { sessionId },
      });
    }

    return withRetry(async () => {
      try {
        // 2026-11-05: 后端缺省 limit=100 会按 created_at ASC 截断（归档视图
        // 只能看到最早 100 条且无翻页）；与 store.loadMessages 同口径全量读取。
        return await invoke<Message[]>('get_messages', { sessionId, limit });
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /**
   * M4: 压缩会话上下文。
   *
   * 刻意**不走 withRetry**：失败路径（502）意味着 LLM 摘要出错，
   * 重试只会浪费 token；低于地板时后端返回 ok=true/compacted=false。
   */
  async compact(sessionId: string): Promise<SessionCompactResult> {
    if (!isValidSessionId(sessionId)) {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: '无效的会话ID格式',
        details: { sessionId },
      });
    }
    try {
      return await invoke<SessionCompactResult>('session_compact', { sessionId });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /**
   * Recap (2026-11-08): 生成会话进度总结（对标 Claude Code /recap）。
   *
   * 刻意**不走 withRetry**：失败路径（502）意味着 LLM 摘要出错，
   * 重试只会浪费 token。返回 {ok, recap?, reason?, error?, message?}。
   */
  async recap(sessionId: string): Promise<RecapResponse> {
    if (!isValidSessionId(sessionId)) {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: '无效的会话ID格式',
        details: { sessionId },
      });
    }
    try {
      return await invoke<RecapResponse>('session_recap', { sessionId });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /**
   * Task 11 (2026-09-17): 撤回自动话题切换。
   *
   * 删掉最后一个 topic_separator,merge segments。
   * 失败时只读 false（无可删 separator）,非重试场景;不走 withRetry。
   */
  async retreatSegment(sessionId: string): Promise<SessionRetreatResult> {
    if (!isValidSessionId(sessionId)) {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: '无效的会话ID格式',
        details: { sessionId },
      });
    }
    try {
      return await invoke<SessionRetreatResult>('session_retreat_segment', { sessionId });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /**
   * R17-A2: 查询压缩谱系（压缩前缀派生的归档会话，新→旧）。
   *
   * 与 compact 同理**不走 withRetry**：只读查询，失败由调用方 toast 即可。
   */
  async getLineage(sessionId: string): Promise<SessionLineage> {
    if (!isValidSessionId(sessionId)) {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: '无效的会话ID格式',
        details: { sessionId },
      });
    }
    try {
      return await invoke<SessionLineage>('session_lineage', { sessionId });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /**
   * U4' (对标增强第五轮批次 A): 会话重命名。
   *
   * PATCH 幂等,走 withRetry;标题原文直传（对齐 #516 数据污染修正——
   * 渲染层由 React 转义,此处转义会让标题以 HTML 实体形式落库）。
   */
  async rename(sessionId: string, title: string): Promise<Session> {
    if (!isValidSessionId(sessionId)) {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: '无效的会话ID格式',
        details: { sessionId },
      });
    }
    return withRetry(async () => {
      try {
        return await invoke<Session>('session_update', { sessionId, title });
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /**
   * R18-B: 会话置顶/取消置顶。
   *
   * PATCH 幂等走 withRetry;后端 SessionUpdateIn.is_pinned 已支持,
   * IPC body 增量下发（title 不动）。
   */
  async setPinned(sessionId: string, pinned: boolean): Promise<Session> {
    if (!isValidSessionId(sessionId)) {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: '无效的会话ID格式',
        details: { sessionId },
      });
    }
    return withRetry(async () => {
      try {
        return await invoke<Session>('session_update', { sessionId, isPinned: pinned });
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /**
   * R51: 会话归档/取消归档。
   */
  async setArchived(sessionId: string, archived: boolean): Promise<Session> {
    if (!isValidSessionId(sessionId)) {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: '无效的会话ID格式',
        details: { sessionId },
      });
    }
    return withRetry(async () => {
      try {
        return await invoke<Session>('session_update', { sessionId, isArchived: archived });
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /**
   * 2026-12-19: 设置会话的项目归属（传 null 移出项目）。
   * 与工作区绑定独立：不改工具工作目录。
   */
  async setProject(sessionId: string, projectId: string | null): Promise<Session> {
    if (!isValidSessionId(sessionId)) {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: '无效的会话ID格式',
        details: { sessionId },
      });
    }
    return withRetry(async () => {
      try {
        return await invoke<Session>('session_update', { sessionId, projectId });
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /**
   * M0 (2026-11-03): 切换会话绑定的专家。
   *
   * 只影响后续轮次的 persona / 工具白名单 / 模型 / 记忆策略，不触碰历史消息。
   * `specialistId` 传 `'primary'`（或空串）即解绑回主助手。
   */
  async setSpecialist(sessionId: string, specialistId: string): Promise<Session> {
    if (!isValidSessionId(sessionId)) {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: '无效的会话ID格式',
        details: { sessionId },
      });
    }
    return withRetry(async () => {
      try {
        return await invoke<Session>('session_update', { sessionId, specialistId });
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /** M2 (2026-11-07) 群聊：列出参与者（头像 / 名字 / host / 发言顺序）。 */
  async listParticipants(sessionId: string): Promise<ConversationParticipant[]> {
    return withRetry(async () => {
      try {
        const resp = await invoke<{ participants: ConversationParticipant[] }>(
          'list_session_participants',
          { sessionId },
        );
        return resp.participants ?? [];
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /** M2：拉专家进群（幂等；首个成员为 host）。 */
  async addParticipants(sessionId: string, agentIds: string[]): Promise<ConversationParticipant[]> {
    return withRetry(async () => {
      try {
        const resp = await invoke<{ participants: ConversationParticipant[] }>(
          'add_session_participants',
          { sessionId, agentIds },
        );
        return resp.participants ?? [];
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /** M2：移除群成员。 */
  async removeParticipant(sessionId: string, agentId: string): Promise<void> {
    return withRetry(async () => {
      try {
        await invoke('remove_session_participant', { sessionId, agentId });
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /**
   * 自动归档 sweep（对标 ZCode taskAutoArchive）：归档 N 天未活跃的
   * 未置顶会话，返回归档数量。幂等（重复调用安全）→ 可走 withRetry。
   */
  async archiveStale(days: number): Promise<{ archived: number }> {
    return withRetry(async () => {
      try {
        return await invoke<{ archived: number }>('session_archive_stale', { days });
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /**
   * 永久删除全部归档会话（含消息），返回删除数量。
   *
   * 刻意**不走 withRetry**：purge 非幂等（破坏性操作，重试语义不明）。
   */
  async purgeArchived(): Promise<{ purged: number }> {
    try {
      return await invoke<{ purged: number }>('session_purge_archived');
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /**
   * M4: 从会话分叉。复制 atMessageId 及之前的消息（缺省全部）到新会话。
   *
   * U5': `options.beforeMessage` 切换为**开区间**——复制 atMessageId 之前
   * 的消息（不含本身）；编辑重发据此分叉出被编辑消息之前的前缀。
   *
   * 刻意**不走 withRetry**：fork 非幂等，重试会创建重复会话。
   */
  async fork(
    sessionId: string,
    atMessageId?: string,
    title?: string,
    options?: { beforeMessage?: boolean },
  ): Promise<Session> {
    if (!isValidSessionId(sessionId)) {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: '无效的会话ID格式',
        details: { sessionId },
      });
    }
    try {
      return await invoke<Session>('session_fork', {
        sessionId,
        atMessageId,
        title,
        beforeMessage: options?.beforeMessage,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /**
   * U18: 导出会话为自包含 HTML。
   *
   * 后端返回 JSON 信封 {html, filename}；调用方用 downloadHtmlFile()
   * 触发浏览器下载。导出是只读操作，幂等，走 withRetry。
   */
  async exportHtml(
    sessionId: string,
    theme: 'auto' | 'dark' | 'light' = 'auto',
  ): Promise<SessionExportResult> {
    if (!isValidSessionId(sessionId)) {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: '无效的会话ID格式',
        details: { sessionId },
      });
    }
    return withRetry(async () => {
      try {
        return await invoke<SessionExportResult>('export_session_html', { sessionId, theme });
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /**
   * R18-C: 导出会话为 Markdown。
   *
   * 注意: 后端 (export_routes.py) 对 html/markdown 两种 format 返回**同一**
   * 响应形状, markdown 文本复用 `html` 字段携带 (SessionExport dataclass
   * 复用)。读取 result.html 是正确行为, 不是 bug —— 改字段前先同步
   * export_routes 的响应字典。
   */
  async exportMarkdown(sessionId: string): Promise<SessionExportResult> {
    if (!isValidSessionId(sessionId)) {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: '无效的会话ID格式',
        details: { sessionId },
      });
    }
    return withRetry(async () => {
      try {
        const res = await invoke<SessionExportResult>('export_session_markdown', { sessionId });
        return res;
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  // ===== U8 (批次 B): 会话级模型覆盖 (G5 收尾) =====

  /** 读取会话的模型覆盖;未设置返回 null(跟随全局)。 */
  async getModelOverride(sessionId: string): Promise<string | null> {
    if (!isValidSessionId(sessionId)) {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: '无效的会话ID格式',
        details: { sessionId },
      });
    }
    return withRetry(async () => {
      try {
        const resp = await invoke<SessionModelWire>('session_get_model', { sessionId });
        return resp?.model ?? null;
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /** 设置会话模型覆盖;传空串清除,回到全局选择。返回生效值(清除后为 null)。 */
  async setModelOverride(sessionId: string, model: string): Promise<string | null> {
    if (!isValidSessionId(sessionId)) {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: '无效的会话ID格式',
        details: { sessionId },
      });
    }
    return withRetry(async () => {
      try {
        const resp = await invoke<SessionModelWire>('session_set_model', {
          sessionId,
          model,
        });
        const applied = resp.model ?? null;
        // ChatInput 等只读消费方需要立即刷新视觉能力判定，避免会话内
        // 切换模型后输入框仍按旧模型显示。
        emitSessionModelOverrideChanged({ sessionId, modelId: applied });
        return applied;
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  // ===== F12 (对标增强第五轮批次 B): 跨会话消息全文搜索 =====

  /**
   * 跨会话搜索 user/assistant 消息内容（LIKE 子串匹配，新→旧）。
   *
   * q 最少 2 字符（后端 422 兜底）；sessionId 缺省跨全部会话。
   */
  async searchMessages(
    query: string,
    opts?: { sessionId?: string; limit?: number },
  ): Promise<MessageSearchResult[]> {
    try {
      const resp = await invoke<MessageSearchWire>('search_messages', {
        query,
        sessionId: opts?.sessionId,
        limit: opts?.limit ?? 20,
      });
      return resp.results.map((r) => ({
        messageId: r.message_id,
        sessionId: r.session_id,
        sessionTitle: r.session_title,
        role: r.role,
        snippet: r.snippet,
        createdAt: r.created_at,
      }));
    } catch (error) {
      throw handleApiError(error);
    }
  },
};

/** U8: 后端 GET/PUT /sessions/{id}/model 的 wire 形状 */
interface SessionModelWire {
  session_id: string;
  model: string | null;
}

/** F12: 单条消息搜索命中（camelCase，渲染端消费） */
export interface MessageSearchResult {
  messageId: string;
  sessionId: string;
  sessionTitle: string;
  role: 'user' | 'assistant';
  snippet: string;
  createdAt: number;
}

/** F12: 后端 /search/messages 响应 wire 形状 */
interface MessageSearchWire {
  results: Array<{
    message_id: string;
    session_id: string;
    session_title: string;
    role: 'user' | 'assistant';
    snippet: string;
    created_at: number;
  }>;
  has_more: boolean;
}

/**
 * U18: 把导出 HTML 文本作为文件下载（Blob + 临时 <a download>）。
 *
 * Electron 渲染进程里 blob: URL 下载走 session 的 will-download 流程，
 * 弹出系统保存对话框；纯浏览器环境直接进下载目录。
 */
/** R18-C: 把导出 Markdown 文本作为文件下载（同 downloadHtmlFile 机制）。 */
export function downloadMarkdownFile(markdown: string, filename: string): void {
  const blob = new Blob([markdown], { type: 'text/markdown;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);
}

export function downloadHtmlFile(html: string, filename: string): void {
  const blob = new Blob([html], { type: 'text/html;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);
}

export function auditSessionApiGovernance(
  state: {
    sessionCount?: number;
    supportsExport?: boolean;
    supportsSearch?: boolean;
  } = {},
): {
  module: 'src/shared/api/sessionApi.ts';
  phase: 'P145';
  sessionCount: number;
  supportsExport: boolean;
  supportsSearch: boolean;
  healthy: boolean;
} {
  const sessionCount =
    typeof state.sessionCount === 'number' && Number.isFinite(state.sessionCount)
      ? Math.max(0, Math.trunc(state.sessionCount))
      : 0;
  const supportsExport = state.supportsExport !== false;
  const supportsSearch = state.supportsSearch !== false;
  return {
    module: 'src/shared/api/sessionApi.ts',
    phase: 'P145',
    sessionCount,
    supportsExport,
    supportsSearch,
    healthy: sessionCount >= 0 && supportsExport && supportsSearch,
  };
}
