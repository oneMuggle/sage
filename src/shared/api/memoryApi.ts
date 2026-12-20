/**
 * Sage API - Memory API
 *
 * Task 2 (Win7 parity):
 * - ``getMemories`` 现在返回 ``MemoryListResponse``(envelope)而不是裸数组,
 *   与后端 ``/memory/list`` 契约一致。``items`` 字段携带记忆列表。
 * - 每条 ``Memory`` 新增可选 ``layer`` / ``source`` / ``created_at_ms``
 *   字段;UI 按这些字段决定展示分组。
 * - ``searchMemories`` / ``saveMemory`` 沿用旧 ``Memory[]`` / ``Memory``
 *   契约 — 后端工具侧契约修复对前端 IPC 入口透明。
 *
 * 批次三 step 6 (spec §4.3 line 150):
 * - ``getMemories`` 新增可选 ``offset`` 与 ``sessionId`` 参数,直接透传
 *   后端的 offset cursor 与 session 隔离过滤。
 * - 新增 ``getSessionSummaries(sessionId)`` 调用 ``/memory/summaries``
 *   拿到会话摘要列表(跨 session 视图在 spec step 5 严令禁止,所以这个
 *   方法 ``sessionId`` 必填)。
 * - ``MemoryLayer`` 扩展到 ``'working'`` / ``'session_summary'``,UI 按
 *   ``source`` 字段决定徽章样式。
 */

import { isDemoMode } from './demoFlag';
import { invoke } from './desktopInvoke';
import type {
  BatchDeleteResponse,
  EvolutionTaskName,
  EvolutionTaskTriggerResult,
  Memory,
  MemoryListResponse,
  MemoryPromoteResult,
  MemoryQualityCandidate,
  MemorySummariesListResponse,
  MemoryWriteRecord,
  MemoryWritesResponse,
  ProjectProfileEntry,
  ProjectProfileResponse,
  UserProfileEntry,
  UserProfileResponse,
} from './types';
import { QUALITY_LOW_THRESHOLD } from './types';
import { ApiException, handleApiError, withRetry } from './utils';

export interface MemoryDiagnostics {
  pid: number;
  build_id: string;
  db: {
    basename: string;
    exists: boolean;
    size_bytes: number;
    path_fingerprint: string;
    source: 'explicit_env' | 'default';
  };
}

export interface MemorySaveResponse {
  id: string | null;
  status: 'ok';
}

/** 2026-12-10 P0: 有摘要的会话（记忆页摘要选择器/统计）。 */
export interface RecentSummarySession {
  sessionId: string;
  title: string;
  summaryCount: number;
  updatedAtMs: number;
  latestContent: string;
}

export interface RecentSummarySessionsResponse {
  items: RecentSummarySession[];
  totalSessions: number;
  totalSummaries: number;
}

/** 2026-12-12 P2: 归档（软失效）记忆行。 */
export interface ArchivedMemory {
  id: string;
  content: string;
  memoryType: 'episodic' | 'semantic';
  importance: number | null;
  createdAtMs: number;
  archivedAtMs: number;
  agentId: string | null;
}

export interface ArchivedMemoriesResponse {
  items: ArchivedMemory[];
  total: number;
  page: number;
  pageSize: number;
  offset: number;
}

/** 2026-12-21 观察层（M3 observations）：综合观察（证据支撑的信念）。 */
export interface ObservationRecord {
  id: string;
  content: string;
  title?: string | null;
  scope?: string;
  projectKey?: string | null;
  agentId?: string | null;
  proofCount: number;
  sourceMemoryIds: string[];
  tags?: string[];
  createdAtMs: number;
  updatedAtMs: number;
  lastEvidenceAtMs?: number | null;
  stale: boolean;
}

export interface ObservationsResponse {
  items: ObservationRecord[];
  total: number;
  page: number;
  pageSize: number;
}

/** 观察详情：证据来源（回查记忆原文）+ 演进史（refine 前旧文本）。 */
export interface ObservationSource {
  id: string;
  layer: 'episodic' | 'semantic' | null;
  missing?: boolean;
  content?: string | null;
  title?: string | null;
  importance?: number | null;
  createdAtMs?: number | null;
  invalidAtMs?: number | null;
}

export interface ObservationHistoryEntry {
  content: string;
  replacedAtMs: number;
}

export interface ObservationDetailResponse {
  observation: ObservationRecord;
  sources: ObservationSource[];
  history: ObservationHistoryEntry[];
}

/** 2026-12-10 P0: 记忆治理面板数据。 */
export interface MemoryGovernance {
  counts: {
    episodic: number;
    semantic: number;
    summaries: number;
    workingSessions: number;
    workingMessages: number;
  };
  lastRuns: Record<string, { status: string; createdAt: number; description: string } | null>;
  policy: { qualityThreshold: number; maxMemories: number; maxSemanticMemories: number };
}

/** demo 记忆数据按需加载 (R2): 仅演示模式才拉取 demo 数据模块。 */
let demoInterceptorsPromise: Promise<typeof import('./demoInterceptors')> | null = null;
function loadDemoInterceptors(): Promise<typeof import('./demoInterceptors')> {
  demoInterceptorsPromise ??= import('./demoInterceptors');
  return demoInterceptorsPromise;
}

const MEMORY_LAYERS = ['episodic', 'semantic', 'working', 'session_summary', 'all'] as const;

type MemoryLayer = (typeof MEMORY_LAYERS)[number];

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** 后端 snake_case 观察行 → 前端 camelCase（失败字段给安全默认）。 */
function mapObservationRecord(raw: Record<string, unknown>): ObservationRecord {
  const sourceIds = Array.isArray(raw.source_memory_ids)
    ? raw.source_memory_ids.map(String)
    : [];
  return {
    id: String(raw.id ?? ''),
    content: String(raw.content ?? ''),
    title: typeof raw.title === 'string' ? raw.title : null,
    scope: typeof raw.scope === 'string' ? raw.scope : undefined,
    projectKey: typeof raw.project_key === 'string' ? raw.project_key : null,
    agentId: typeof raw.agent_id === 'string' ? raw.agent_id : null,
    proofCount: Number(raw.proof_count) || 0,
    sourceMemoryIds: sourceIds,
    tags: Array.isArray(raw.tags) ? raw.tags.map(String) : [],
    createdAtMs: Number(raw.created_at) || 0,
    updatedAtMs: Number(raw.updated_at) || 0,
    lastEvidenceAtMs:
      raw.last_evidence_at != null ? Number(raw.last_evidence_at) || null : null,
    stale: raw.stale === true,
  };
}

function asNonNegativeInteger(value: unknown, fallback: number): number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0 ? value : fallback;
}

function asPositiveInteger(value: unknown, fallback: number): number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 1 ? value : fallback;
}

function asLayer(value: unknown, fallback: MemoryLayer): MemoryLayer {
  return typeof value === 'string' && (MEMORY_LAYERS as readonly string[]).includes(value)
    ? (value as MemoryLayer)
    : fallback;
}

const VALID_MEMORY_LAYERS: ReadonlySet<Memory['layer']> = new Set([
  'episodic',
  'semantic',
  'working',
  'session_summary',
]);

const VALID_MEMORY_SOURCES: ReadonlySet<Memory['source']> = new Set([
  'episodic',
  'semantic',
  'working',
  'session_summary',
]);

const VALID_MEMORY_TYPES: ReadonlySet<Memory['memory_type']> = new Set([
  'episodic',
  'semantic',
  'working',
  'session_summary',
]);

const VALID_SUMMARY_STATUSES: ReadonlySet<NonNullable<Memory['status']>> = new Set([
  'pending',
  'ready',
  'failed',
]);

const VALID_MEMORY_SCOPES: ReadonlySet<NonNullable<Memory['scope']>> = new Set([
  'user',
  'project',
  'global',
]);

function asOptionalString(value: unknown): string | undefined {
  return typeof value === 'string' ? value : undefined;
}

function asNumber(value: unknown, fallback: number): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback;
}

function asStringArray(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string') : [];
}

/**
 * 单条 Memory 的元素级 narrow(spec §4.3 step 6 强化)。
 *
 * 后端按契约应给完整 envelope,但 renderer 必须 **不信任** 任何字段:
 * 缺字段或类型错不抛错,而是用 fallback,保证 UI 永远不会因为一条坏行
 * 整体崩溃。同时根据 layer/source/memory_type 决定是否清掉 status /
 * error_message(session_summary 之外不该携带)。
 */
function coerceMemoryItem(raw: unknown): Memory {
  const empty: Memory = {
    id: '',
    content: '',
    importance: 0,
    tags: [],
    created_at: 0,
    access_count: 0,
  };
  if (!isRecord(raw)) {
    return empty;
  }
  const id = asOptionalString(raw.id) ?? '';
  const content = asOptionalString(raw.content) ?? '';
  const summary = asOptionalString(raw.summary);
  const memoryTypeRaw = asOptionalString(raw.memory_type);
  const layerRaw = asOptionalString(raw.layer);
  const sourceRaw = asOptionalString(raw.source);
  const memoryType =
    memoryTypeRaw && VALID_MEMORY_TYPES.has(memoryTypeRaw as Memory['memory_type'])
      ? (memoryTypeRaw as Memory['memory_type'])
      : undefined;
  const layer =
    layerRaw && VALID_MEMORY_LAYERS.has(layerRaw as Memory['layer'])
      ? (layerRaw as Memory['layer'])
      : memoryType;
  const source =
    sourceRaw && VALID_MEMORY_SOURCES.has(sourceRaw as Memory['source'])
      ? (sourceRaw as Memory['source'])
      : layer;
  const sessionId = asOptionalString(raw.session_id);
  const sourceTurnId = asOptionalString(raw.source_turn_id);
  const scopeRaw = asOptionalString(raw.scope);
  const scope =
    scopeRaw && VALID_MEMORY_SCOPES.has(scopeRaw as NonNullable<Memory['scope']>)
      ? (scopeRaw as NonNullable<Memory['scope']>)
      : undefined;
  const projectKey = asOptionalString(raw.project_key);
  const agentId = asOptionalString(raw.agent_id);
  const statusRaw = asOptionalString(raw.status);
  const status =
    statusRaw && VALID_SUMMARY_STATUSES.has(statusRaw as NonNullable<Memory['status']>)
      ? (statusRaw as NonNullable<Memory['status']>)
      : undefined;
  const errorMessage = status === 'failed' ? asOptionalString(raw.error_message) : undefined;

  const createdAt = asNumber(raw.created_at, 0);
  const createdAtMs = asNumber(raw.created_at_ms, createdAt > 0 ? createdAt * 1000 : 0);
  const accessedAt = asNumber(raw.accessed_at, 0);
  const accessCount = asNumber(raw.access_count, 0);

  return {
    id,
    content,
    summary,
    memory_type: memoryType,
    layer,
    source,
    session_id: sessionId,
    source_turn_id: sourceTurnId,
    scope,
    project_key: projectKey,
    agent_id: agentId,
    status,
    error_message: errorMessage,
    importance: asNumber(raw.importance, 0),
    tags: asStringArray(raw.tags),
    created_at: createdAt,
    created_at_ms: createdAtMs > 0 ? createdAtMs : undefined,
    accessed_at: accessedAt > 0 ? accessedAt : undefined,
    access_count: accessCount,
  };
}

function coerceMemoryListResponse(raw: unknown): MemoryListResponse {
  if (Array.isArray(raw)) {
    const items = (raw as unknown[]).map(coerceMemoryItem);
    return {
      items,
      total: items.length,
      page: 1,
      page_size: items.length,
      offset: 0,
      layer: 'all',
      source_breakdown: { episodic: 0, semantic: 0, working: 0, session_summary: 0 },
    };
  }
  if (!isRecord(raw)) {
    return {
      items: [],
      total: 0,
      page: 1,
      page_size: 0,
      offset: 0,
      layer: 'all',
      source_breakdown: { episodic: 0, semantic: 0, working: 0, session_summary: 0 },
    };
  }

  const items = Array.isArray(raw.items) ? (raw.items as unknown[]).map(coerceMemoryItem) : [];
  const breakdown = isRecord(raw.source_breakdown) ? raw.source_breakdown : {};
  return {
    items,
    total: asNonNegativeInteger(raw.total, items.length),
    page: asPositiveInteger(raw.page, 1),
    page_size: asNonNegativeInteger(raw.page_size, items.length),
    offset: asNonNegativeInteger(raw.offset, 0),
    layer: asLayer(raw.layer, 'all'),
    source_breakdown: {
      working: asNonNegativeInteger(breakdown.working, 0),
      session_summary: asNonNegativeInteger(breakdown.session_summary, 0),
      episodic: asNonNegativeInteger(breakdown.episodic, 0),
      semantic: asNonNegativeInteger(breakdown.semantic, 0),
    },
  };
}

function coerceSummariesListResponse(raw: unknown): MemorySummariesListResponse {
  const fallback: MemorySummariesListResponse = {
    session_id: '',
    items: [],
    total: 0,
    page: 1,
    page_size: 0,
    offset: 0,
  };
  if (!isRecord(raw)) {
    return fallback;
  }
  const sessionId = typeof raw.session_id === 'string' ? raw.session_id : '';
  const items = Array.isArray(raw.items) ? (raw.items as unknown[]).map(coerceMemoryItem) : [];
  // spec §4.3 step 5:session_id 必须一致;否则视为坏响应,扔掉 items,
  // 防止"我在看会话 A、列表给我返回会话 B 的摘要"的串味。
  const consistent = items.every((m) => !m.session_id || m.session_id === sessionId);
  return {
    session_id: sessionId,
    items: consistent ? items : [],
    total: consistent ? asNonNegativeInteger(raw.total, items.length) : 0,
    page: asPositiveInteger(raw.page, 1),
    page_size: asNonNegativeInteger(raw.page_size, consistent ? items.length : 0),
    offset: asNonNegativeInteger(raw.offset, 0),
  };
}

async function triggerEvolutionTaskRequest(
  name: EvolutionTaskName,
): Promise<EvolutionTaskTriggerResult> {
  try {
    const raw = await invoke<unknown>('scheduled_evolution_run', { name });
    const body = (raw ?? {}) as Record<string, unknown>;
    if (body.ok === false) {
      throw new Error(typeof body.detail === 'string' ? body.detail : `${name} 任务启动失败`);
    }
    return {
      name,
      ok: true,
      // 后端 202 异步契约：started=false 表示已在运行，本次幂等 attach
      started: body.started !== false,
      run: (body.run ?? null) as EvolutionTaskTriggerResult['run'],
    };
  } catch (error) {
    throw handleApiError(error);
  }
}

export const memoryApi = {
  async getMemoryDiagnostics(): Promise<MemoryDiagnostics> {
    try {
      return await invoke<MemoryDiagnostics>('get_memory_diagnostics');
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /**
   * 搜索记忆
   */
  async searchMemories(
    query: string,
    memoryType?: 'episodic' | 'semantic',
    sessionId?: string,
  ): Promise<Memory[]> {
    // 演示模式 (2026-08-27): 关键词包含匹配过滤 demo 集合
    if (isDemoMode()) {
      const { searchDemoMemories } = await loadDemoInterceptors();
      return searchDemoMemories(query, memoryType);
    }
    // 查询词原文直传: 转义会破坏检索匹配
    return withRetry(async () => {
      try {
        return await invoke<Memory[]>('search_memory', {
          query,
          memoryType: memoryType || null,
          sessionId: sessionId || null,
          limit: 20,
        });
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /**
   * 保存记忆
   *
   * ``agentId``: M3-Task 7 资产中心手动追加 —— 给定时写入该专家私有层；
   * 缺省/null = 共享层（历史行为不变）。
   */
  async saveMemory(
    content: string,
    memoryType: 'episodic' | 'semantic',
    importance: number = 5,
    tags?: string[],
    sessionId?: string,
    agentId?: string | null,
    title?: string,
  ): Promise<MemorySaveResponse> {
    // 内容/标签原文直传: 记忆会进入 LLM 上下文并落库, 转义是数据污染
    // (XSS 由渲染层 React 转义负责, 不在此处处理)。
    // 验证重要性值
    const safeImportance = Math.min(10, Math.max(1, Number(importance) || 5));

    return withRetry(async () => {
      try {
        return await invoke<MemorySaveResponse>('save_memory', {
          content,
          memoryType,
          importance: safeImportance,
          tags: Array.isArray(tags) ? tags : [],
          sessionId: sessionId || null,
          agentId: agentId || null,
          // 2026-11-17: 标题可选；空串/null 由后端按内容确定性生成。
          title: title || null,
        });
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /**
   * 更新单条记忆（2026-11-17 记忆详情化）。
   *
   * 仅 episodic / semantic 行可编辑；成功时返回后端 enrich 后的完整记录，
   * 调用方直接用它替换列表项，无需重新拉全量列表。
   */
  async updateMemory(
    id: string,
    patch: { content?: string; title?: string; tags?: string[]; importance?: number },
  ): Promise<Memory> {
    if (!id || typeof id !== 'string') {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: '无效的记忆ID',
        details: { memoryId: id },
      });
    }
    return withRetry(async () => {
      try {
        return await invoke<Memory>('update_memory', { id, ...patch });
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /**
   * 删除记忆
   */
  async deleteMemory(id: string): Promise<void> {
    // 验证记忆ID
    if (!id || typeof id !== 'string') {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: '无效的记忆ID',
        details: { memoryId: id },
      });
    }

    return withRetry(async () => {
      try {
        await invoke('delete_memory', { id });
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /**
   * 把一条私有记忆提升到共享层（M3-Task 7）。
   *
   * 后端把该行的 ``agent_id`` 置 NULL（共享层）并写一条审计行；归属变更
   * 与审计同事务提交 —— 审计写失败则整体回滚，不会留下"已公开但无记录"
   * 的记忆。已在共享层的记忆走幂等分支（``already_shared``）。
   */
  async promoteMemory(id: string): Promise<MemoryPromoteResult> {
    if (!id || typeof id !== 'string') {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: '无效的记忆ID',
        details: { memoryId: id },
      });
    }

    return withRetry(async () => {
      try {
        return await invoke<MemoryPromoteResult>('promote_memory', { id });
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /**
   * 获取记忆列表(Task 2 起返回 envelope;step 6 起支持 offset / sessionId)。
   *
   * Backwards-compat:如果后端误返回旧 flat list,自动包成 envelope,避免
   * ``resp.items`` undefined 引起 UI 崩溃。详见 ``coerceMemoryListResponse``。
   *
   * ``memoryType`` 取值扩展到 ``'working'`` / ``'session_summary'`` /
   * ``'all'``(step 6 起 ``'all'`` 是默认,合并四层)。
   * ``sessionId`` 透传到后端做 session 隔离(spec step 5 严禁跨 session 串味)。
   * ``offset`` 透传后端 offset cursor,避免调用方自己再做 page→offset 换算。
   */
  async getMemories(
    memoryType?:
      | 'long_term'
      | 'episodic'
      | 'semantic'
      | 'working'
      | 'session_summary'
      | 'all',
    page: number = 1,
    pageSize: number = 20,
    options?: {
      offset?: number;
      sessionId?: string | null;
      agentId?: string | null;
      signal?: AbortSignal;
    },
  ): Promise<MemoryListResponse> {
    // 验证分页参数
    const safePage = Math.max(1, Number(page) || 1);
    const safePageSize = Math.min(100, Math.max(1, Number(pageSize) || 20));
    const safeOffset =
      options?.offset !== undefined && options.offset !== null
        ? Math.max(0, Math.floor(Number(options.offset) || 0))
        : null;
    const safeSessionId =
      options?.sessionId && typeof options.sessionId === 'string' && options.sessionId.trim()
        ? options.sessionId.trim()
        : null;
    // M3-Task 6: agent 维度过滤（管理视图精确匹配，透传给 Electron → 后端 agent_id query）
    const safeAgentId =
      options?.agentId && typeof options.agentId === 'string' && options.agentId.trim()
        ? options.agentId.trim()
        : null;

    return withRetry(async () => {
      try {
        if (options?.signal?.aborted) {
          throw new DOMException('Aborted', 'AbortError');
        }
        const raw = await invoke<unknown>('get_memories', {
          memoryType: memoryType || null,
          page: safePage,
          pageSize: safePageSize,
          offset: safeOffset,
          sessionId: safeSessionId,
          agentId: safeAgentId,
        });
        if (options?.signal?.aborted) {
          throw new DOMException('Aborted', 'AbortError');
        }
        return coerceMemoryListResponse(raw);
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /**
   * 获取指定会话的摘要列表(批次三 step 6 新增,spec §4.3 line 150)。
   *
   * ``sessionId`` 必填 — spec step 5 严禁"全部 session 的摘要"视图,所以
   * 这里强行校验,空串直接抛参数错。
   *
   * 返回的 ``items`` 已包含 ``source='session_summary'`` / ``status`` /
   * ``error_message``,UI 可直接按 ``status`` 渲染失败徽章。
   */
  async getSessionSummaries(
    sessionId: string,
    page: number = 1,
    pageSize: number = 20,
    options?: { signal?: AbortSignal },
  ): Promise<MemorySummariesListResponse> {
    if (!sessionId || typeof sessionId !== 'string' || !sessionId.trim()) {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: 'session_id is required for /memory/summaries',
        details: { sessionId },
      });
    }
    const safePage = Math.max(1, Number(page) || 1);
    const safePageSize = Math.min(100, Math.max(1, Number(pageSize) || 20));

    return withRetry(async () => {
      try {
        if (options?.signal?.aborted) {
          throw new DOMException('Aborted', 'AbortError');
        }
        const raw = await invoke<unknown>('get_session_summaries', {
          sessionId: sessionId.trim(),
          page: safePage,
          pageSize: safePageSize,
        });
        if (options?.signal?.aborted) {
          throw new DOMException('Aborted', 'AbortError');
        }
        return coerceSummariesListResponse(raw);
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /** 2026-12-10 P0: 最近有摘要的会话（记忆页摘要选择器 + 摘要总数统计）。 */
  async getRecentSummarySessions(limit: number = 20): Promise<RecentSummarySessionsResponse> {
    return withRetry(async () => {
      try {
        const raw = await invoke<unknown>('get_recent_summary_sessions', {
          limit: Math.min(100, Math.max(1, Math.floor(Number(limit) || 20))),
        });
        const itemsRaw = isRecord(raw) && Array.isArray(raw.items) ? raw.items : [];
        return {
          items: itemsRaw.filter(isRecord).map(
            (r): RecentSummarySession => ({
              sessionId: asOptionalString(r.session_id) ?? '',
              title: asOptionalString(r.title) ?? '',
              summaryCount: asNumber(r.summary_count, 0),
              updatedAtMs: asNumber(r.updated_at_ms, 0),
              latestContent: asOptionalString(r.latest_content) ?? '',
            }),
          ),
          totalSessions: isRecord(raw) ? asNumber(raw.total_sessions, 0) : 0,
          totalSummaries: isRecord(raw) ? asNumber(raw.total_summaries, 0) : 0,
        };
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /** 2026-12-10 P0: 记忆治理统计（计数/最近运行/策略值）。 */
  async getGovernance(): Promise<MemoryGovernance> {
    return withRetry(async () => {
      try {
        const raw = await invoke<unknown>('get_memory_governance');
        const rec = isRecord(raw) ? raw : {};
        const counts = isRecord(rec.counts) ? rec.counts : {};
        const lastRunsRaw = isRecord(rec.last_runs) ? rec.last_runs : {};
        const policy = isRecord(rec.policy) ? rec.policy : {};
        const lastRuns: MemoryGovernance['lastRuns'] = {};
        for (const [name, v] of Object.entries(lastRunsRaw)) {
          lastRuns[name] = isRecord(v)
            ? {
                status: String(v.status ?? ''),
                createdAt: asNumber(v.created_at, 0),
                description: String(v.description ?? ''),
              }
            : null;
        }
        return {
          counts: {
            episodic: asNumber(counts.episodic, 0),
            semantic: asNumber(counts.semantic, 0),
            summaries: asNumber(counts.summaries, 0),
            workingSessions: asNumber(counts.working_sessions, 0),
            workingMessages: asNumber(counts.working_messages, 0),
          },
          lastRuns,
          policy: {
            qualityThreshold: asNumber(policy.quality_threshold, 0.55),
            maxMemories: asNumber(policy.max_memories, 1000),
            maxSemanticMemories: asNumber(policy.max_semantic_memories, 500),
          },
        };
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /** 2026-12-12 P2: 归档（软失效）记忆只读列表。 */
  async getArchivedMemories(
    page = 1,
    pageSize = 20,
    options?: { signal?: AbortSignal },
  ): Promise<ArchivedMemoriesResponse> {
    const safePage = Math.max(1, Math.floor(Number(page) || 1));
    const safeSize = Math.min(100, Math.max(1, Math.floor(Number(pageSize) || 20)));
    return withRetry(async () => {
      try {
        if (options?.signal?.aborted) {
          throw new DOMException('Aborted', 'AbortError');
        }
        const raw = await invoke<unknown>('get_archived_memories', {
          page: safePage,
          pageSize: safeSize,
        });
        if (options?.signal?.aborted) {
          throw new DOMException('Aborted', 'AbortError');
        }
        const rec = isRecord(raw) ? raw : {};
        const itemsRaw = Array.isArray(rec.items) ? rec.items : [];
        return {
          items: itemsRaw.filter(isRecord).map(
            (r): ArchivedMemory => ({
              id: asOptionalString(r.id) ?? '',
              content: asOptionalString(r.content) ?? '',
              memoryType: asOptionalString(r.memory_type) === 'semantic' ? 'semantic' : 'episodic',
              importance: typeof r.importance === 'number' ? r.importance : null,
              createdAtMs: asNumber(r.created_at_ms, 0),
              archivedAtMs: asNumber(r.archived_at_ms, 0),
              agentId: asOptionalString(r.agent_id) ?? null,
            }),
          ),
          total: asNumber(rec.total, 0),
          page: asNumber(rec.page, safePage),
          pageSize: asNumber(rec.page_size, safeSize),
          offset: asNumber(rec.offset, 0),
        };
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /** 2026-12-12 P3: 恢复单条归档记忆（软失效 → active，可再次进入召回）。 */
  async restoreArchivedMemory(
    memoryType: 'episodic' | 'semantic',
    memoryId: string,
  ): Promise<{ restored: boolean }> {
    return withRetry(async () => {
      try {
        const raw = await invoke<unknown>('restore_archived_memory', {
          memoryType,
          memoryId,
        });
        const rec = isRecord(raw) ? raw : {};
        return { restored: rec.restored === true };
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /** 2026-12-21 观察层：综合观察分页列表（证据支撑的信念）。 */
  async getObservations(page = 1, pageSize = 20): Promise<ObservationsResponse> {
    const safePage = Math.max(1, Math.floor(Number(page) || 1));
    const safeSize = Math.min(100, Math.max(1, Math.floor(Number(pageSize) || 20)));
    return withRetry(async () => {
      try {
        const raw = await invoke<unknown>('get_observations', {
          page: safePage,
          pageSize: safeSize,
        });
        const rec = isRecord(raw) ? raw : {};
        const itemsRaw = Array.isArray(rec.items) ? rec.items : [];
        return {
          items: itemsRaw.filter(isRecord).map(mapObservationRecord),
          total: Number(rec.total) || 0,
          page: Number(rec.page) || safePage,
          pageSize: Number(rec.page_size) || safeSize,
        };
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /** 观察详情：证据来源记忆原文 + 演进史（refine 前旧文本）。 */
  async getObservationDetail(id: string): Promise<ObservationDetailResponse> {
    if (!id || typeof id !== 'string') {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: '无效的观察ID',
        details: { observationId: id },
      });
    }
    return withRetry(async () => {
      try {
        const raw = await invoke<unknown>('get_observation_detail', { id });
        const rec = isRecord(raw) ? raw : {};
        const obsRaw = isRecord(rec.observation) ? rec.observation : {};
        const sourcesRaw = Array.isArray(rec.sources) ? rec.sources : [];
        const historyRaw = Array.isArray(rec.history) ? rec.history : [];
        return {
          observation: mapObservationRecord(obsRaw),
          sources: sourcesRaw.filter(isRecord).map((s) => ({
            id: String(s.id ?? ''),
            layer:
              s.layer === 'episodic' || s.layer === 'semantic'
                ? (s.layer as 'episodic' | 'semantic')
                : null,
            missing: s.missing === true,
            content: typeof s.content === 'string' ? s.content : null,
            title: typeof s.title === 'string' ? s.title : null,
            importance: typeof s.importance === 'number' ? s.importance : null,
            createdAtMs: s.created_at != null ? Number(s.created_at) || null : null,
            invalidAtMs: s.invalid_at != null ? Number(s.invalid_at) || null : null,
          })),
          history: historyRaw.filter(isRecord).map((h) => ({
            content: String(h.content ?? ''),
            replacedAtMs: Number(h.replaced_at) || 0,
          })),
        };
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /**
   * 立即触发任意进化维护任务（reflection / pruning / consolidation 等）。
   *
   * 2026-11-26 起为**异步触发**语义：立即返回运行快照，进度与结果经
   * `scheduled_evolution_tasks` 轮询（见 evolutionRunStore）。
   * `started=false` 表示该任务已在运行，本次请求幂等 attach 到当前 run。
   *
   * 刻意**不走 withRetry**：手动触发的重任务是用户主动行为，失败后自动重跑
   * 既是重复开销也违背“立即执行”的语义；失败原因由调用方 toast 引导。
   */
  async runEvolutionTask(name: EvolutionTaskName): Promise<EvolutionTaskTriggerResult> {
    return triggerEvolutionTaskRequest(name);
  },

  // ---- 对标 S2 (2026-09-13): 写入台账 / 撤销 / 用户画像 ------------------

  /**
   * 本会话最近的记忆写入（游标增量）。失败静默返回空 —— 纯增强信息，
   * 不重试、不打扰用户。
   */
  async getRecentWrites(
    sessionId: string,
    afterSeq: number = 0,
    limit: number = 20,
  ): Promise<MemoryWritesResponse> {
    const empty: MemoryWritesResponse = { items: [], latest_seq: afterSeq };
    if (!sessionId || isDemoMode()) return empty;
    try {
      const raw = await invoke<unknown>('get_recent_memory_writes', {
        sessionId,
        afterSeq: Math.max(0, Math.floor(afterSeq) || 0),
        limit: Math.min(50, Math.max(1, Math.floor(limit) || 20)),
      });
      if (!isRecord(raw)) return empty;
      const items = Array.isArray(raw.items)
        ? (raw.items as unknown[]).filter(isRecord).map(
            (r): MemoryWriteRecord => ({
              seq: asNumber(r.seq, 0),
              id: asOptionalString(r.id) ?? '',
              kind: r.kind === 'profile' ? 'profile' : 'memory',
              content: asOptionalString(r.content) ?? '',
              category: asOptionalString(r.category) ?? 'fact',
              memory_type: asOptionalString(r.memory_type) ?? 'auto',
              session_id: asOptionalString(r.session_id) ?? sessionId,
              created_at: asNumber(r.created_at, 0),
            }),
          )
        : [];
      return { items: items.filter((i) => i.id), latest_seq: asNumber(raw.latest_seq, afterSeq) };
    } catch {
      return empty;
    }
  },

  /** 撤销一次刚发生的记忆写入（后端按台账 kind 路由到记忆层 / 画像库）。 */
  async undoWrite(sessionId: string, id: string): Promise<void> {
    if (!id || !sessionId) {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: '无效的记忆写入 ID',
        details: { sessionId, id },
      });
    }
    try {
      await invoke('undo_memory_write', { sessionId, id });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async getUserProfile(): Promise<UserProfileResponse> {
    const empty: UserProfileResponse = { items: [], categories: [], snapshot: '', char_limit: 0 };
    if (isDemoMode()) return empty;
    try {
      const raw = await invoke<unknown>('get_user_profile', {});
      if (!isRecord(raw)) return empty;
      const items = Array.isArray(raw.items)
        ? (raw.items as unknown[]).filter(isRecord).map(coerceProfileEntry)
        : [];
      return {
        items: items.filter((i) => i.id),
        categories: asStringArray(raw.categories),
        snapshot: asOptionalString(raw.snapshot) ?? '',
        char_limit: asNumber(raw.char_limit, 0),
      };
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async createUserProfile(
    content: string,
    category: string = 'preference',
    importance: number = 5,
  ): Promise<UserProfileEntry | null> {
    try {
      const raw = await invoke<unknown>('create_user_profile', {
        content,
        category,
        importance: Math.min(10, Math.max(1, Math.round(Number(importance) || 5))),
      });
      return isRecord(raw) && isRecord(raw.item) ? coerceProfileEntry(raw.item) : null;
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async updateUserProfile(
    id: string,
    patch: { content?: string; category?: string; importance?: number },
  ): Promise<UserProfileEntry | null> {
    try {
      const raw = await invoke<unknown>('update_user_profile', { id, ...patch });
      return isRecord(raw) && isRecord(raw.item) ? coerceProfileEntry(raw.item) : null;
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async deleteUserProfile(id: string): Promise<void> {
    try {
      await invoke('delete_user_profile', { id });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  // ---- P2 项目画像（项目级 MEMORY.md）----------------------------------

  /**
   * 项目画像列表。归属二选一：显式 ``projectKey`` 优先，否则由后端从
   * ``sessionId`` 的工作区绑定解析；两者都拿不到时返回空。
   */
  async getProjectProfile(options: {
    projectKey?: string;
    sessionId?: string;
  }): Promise<ProjectProfileResponse> {
    const empty: ProjectProfileResponse = {
      project_key: '',
      items: [],
      categories: [],
      snapshot: '',
      char_limit: 0,
      projects: [],
    };
    if (isDemoMode()) return empty;
    try {
      const raw = await invoke<unknown>('get_project_profile', {
        projectKey: options.projectKey,
        sessionId: options.sessionId,
      });
      if (!isRecord(raw)) return empty;
      const items = Array.isArray(raw.items)
        ? (raw.items as unknown[]).filter(isRecord).map(coerceProjectProfileEntry)
        : [];
      return {
        project_key: asOptionalString(raw.project_key) ?? '',
        items: items.filter((i) => i.id),
        categories: asStringArray(raw.categories),
        snapshot: asOptionalString(raw.snapshot) ?? '',
        char_limit: asNumber(raw.char_limit, 0),
        projects: asStringArray(raw.projects),
      };
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async createProjectProfile(
    content: string,
    options: {
      projectKey?: string;
      sessionId?: string;
      category?: string;
      importance?: number;
    } = {},
  ): Promise<ProjectProfileEntry | null> {
    try {
      const raw = await invoke<unknown>('create_project_profile', {
        content,
        projectKey: options.projectKey,
        sessionId: options.sessionId,
        category: options.category ?? 'convention',
        importance: Math.min(10, Math.max(1, Math.round(Number(options.importance) || 5))),
      });
      return isRecord(raw) && isRecord(raw.item) ? coerceProjectProfileEntry(raw.item) : null;
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async deleteProjectProfile(id: string): Promise<void> {
    try {
      await invoke('delete_project_profile', { id });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /**
   * Task 4.3: 拉取质量分低于阈值的候选记忆 (最差优先)。
   *
   * 后端 GET /memory/quality-candidates 只返 is_valid=1 / invalid_at IS NULL 的
   * episodic + semantic 行。threshold 默认 0.55（2026-12-10 校准）, limit 默认 50。
   * 返回值带 ``total``：截断前候选总数，供记忆页「低质量」统计卡使用。
   */
  async getQualityCandidates(
    limit: number = 50,
    threshold: number = QUALITY_LOW_THRESHOLD,
    maxRatio: number = 0,
  ): Promise<{ items: MemoryQualityCandidate[]; total: number }> {
    const safeLimit = Math.min(200, Math.max(1, Math.floor(Number(limit) || 50)));
    const rawThreshold = Number(threshold);
    const safeThreshold = Number.isFinite(rawThreshold)
      ? Math.min(1, Math.max(0, rawThreshold))
      : QUALITY_LOW_THRESHOLD;
    // P4: 分位预算（0 = 不限，保持旧口径）。
    const rawRatio = Number(maxRatio);
    const safeRatio = Number.isFinite(rawRatio) ? Math.min(1, Math.max(0, rawRatio)) : 0;

    return withRetry(async () => {
      try {
        const raw = await invoke<unknown>('get_quality_candidates', {
          limit: safeLimit,
          threshold: safeThreshold,
          maxRatio: safeRatio,
        });
        if (!isRecord(raw) || !Array.isArray(raw.items)) return { items: [], total: 0 };
        const items = (raw.items as unknown[]).filter(isRecord).map((r): MemoryQualityCandidate => {
          const memoryTypeRaw = asOptionalString(r.memory_type);
          return {
            id: asOptionalString(r.id) ?? '',
            content: asOptionalString(r.content) ?? '',
            memory_type: memoryTypeRaw === 'semantic' ? 'semantic' : 'episodic',
            importance: asNumber(r.importance, 0),
            quality_score: asNumber(r.quality_score, 0),
            created_at_ms: asNumber(r.created_at_ms, 0),
            access_count: asNumber(r.access_count, 0),
          };
        });
        return { items, total: asNumber(raw.total, items.length) };
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /**
   * Task 4.3: 批量删除用户选中的记忆 (上限 50 条)。
   *
   * 全部走 MemoryManager.delete_memory:episodic 软删除 / semantic 硬删除,
   * 并写 memories_evolution_log 审计 (operation='batch_delete')。
   */
  async batchDeleteMemories(
    items: Array<{ id: string; memory_type: 'episodic' | 'semantic' | 'working' }>,
  ): Promise<BatchDeleteResponse> {
    if (!Array.isArray(items) || items.length === 0) {
      return { deleted: 0, failed: [] };
    }
    if (items.length > 50) {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: '单次批量删除上限 50 条',
        details: { count: items.length },
      });
    }

    return withRetry(async () => {
      try {
        const raw = await invoke<unknown>('batch_delete_memories', { items });
        if (!isRecord(raw)) return { deleted: 0, failed: [] };
        const failedRaw = Array.isArray(raw.failed) ? (raw.failed as unknown[]) : [];
        return {
          deleted: asNonNegativeInteger(raw.deleted, 0),
          failed: failedRaw.filter(isRecord).map((r) => ({
            id: asOptionalString(r.id) ?? '',
            reason: asOptionalString(r.reason) ?? '',
          })),
        };
      } catch (error) {
        throw handleApiError(error);
      }
    });
  },

  /**
   * Task 4.5 —— 用户对一条记忆标记 👍/👎/neutral。
   *
   * 与 submitRecallFeedback 的区别:
   * - submitRecallFeedback: 按一次召回 log_id 回填 memory_recall_log (A/B 指标)
   * - submitMemoryFeedback: 按一条记忆落 memories_feedback (记忆本身是否有用)
   *
   * reason 可选,自由文本,上限 500 字 (后端截断)。
   */
  async submitMemoryFeedback(
    memoryId: string,
    feedback: 'up' | 'down' | 'neutral',
    options: {
      memoryType?: 'episodic' | 'semantic';
      reason?: string;
    } = {},
  ): Promise<{ status: string; memory_id: string; memory_type: string; feedback: string }> {
    if (!memoryId) {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: 'memoryId 必填',
      });
    }
    if (!['up', 'down', 'neutral'].includes(feedback)) {
      throw new ApiException({
        error: 'VALIDATION_ERROR',
        message: `非法 feedback: ${feedback}`,
        details: { feedback },
      });
    }
    try {
      const raw = await invoke<unknown>('submit_memory_feedback', {
        memoryId,
        feedback,
        memoryType: options.memoryType ?? 'episodic',
        ...(options.reason ? { reason: options.reason } : {}),
      });
      if (!isRecord(raw)) {
        return {
          status: 'ok',
          memory_id: memoryId,
          memory_type: options.memoryType ?? 'episodic',
          feedback,
        };
      }
      return {
        status: asOptionalString(raw.status) ?? 'ok',
        memory_id: asOptionalString(raw.memory_id) ?? memoryId,
        memory_type: asOptionalString(raw.memory_type) ?? options.memoryType ?? 'episodic',
        feedback: asOptionalString(raw.feedback) ?? feedback,
      };
    } catch (error) {
      throw handleApiError(error);
    }
  },
};

function coerceProjectProfileEntry(r: Record<string, unknown>): ProjectProfileEntry {
  return {
    ...coerceProfileEntry(r),
    project_key: asOptionalString(r.project_key) ?? '',
  };
}

function coerceProfileEntry(r: Record<string, unknown>): UserProfileEntry {
  return {
    id: asOptionalString(r.id) ?? '',
    content: asOptionalString(r.content) ?? '',
    category: asOptionalString(r.category) ?? 'preference',
    importance: asNumber(r.importance, 5),
    source: asOptionalString(r.source) ?? 'manual',
    created_at: asNumber(r.created_at, 0),
    updated_at: asNumber(r.updated_at, 0),
  };
}

export function formatMemoryListSummary(res: MemoryListResponse): string {
  const layer = res.layer || 'all';
  return `${layer} · ${res.items.length}/${res.total} items · page ${res.page}`;
}

export function formatMemoryListJson(res: MemoryListResponse): string {
  return JSON.stringify(
    {
      schema: 'sage.shared.memory_list.v1',
      layer: res.layer || 'all',
      page: res.page,
      pageSize: res.page_size,
      total: res.total,
      itemCount: res.items.length,
      sourceBreakdown: res.source_breakdown,
    },
    null,
    2,
  );
}

export function auditMemoryApiGovernance(): string {
  return JSON.stringify(
    {
      schema: 'sage.shared.api.memory_api.governance.v1',
      phase: 'P176',
      supportedLayers: MEMORY_LAYERS,
      sampleSummary: formatMemoryListSummary({
        items: [],
        total: 0,
        page: 1,
        page_size: 20,
        layer: 'all',
        source_breakdown: { working: 0, session_summary: 0, episodic: 0, semantic: 0 },
      }),
    },
    null,
    2,
  );
}
