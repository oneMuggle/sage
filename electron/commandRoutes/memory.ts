/**
 * Memory, embedder, user/project profiles & import/export IPC commands.
 */
import type { CommandRoute } from '../commands';

export const memoryRoutes: Record<string, CommandRoute> = {
  // B1 (P11): 记忆嵌入器状态 / 切换
  embedder_get_status: {
    method: 'GET',
    path: () => '/api/v1/memory/embedder/status',
  },
  embedder_select: {
    method: 'POST',
    path: () => '/api/v1/memory/embedder/select',
    body: (args) => ({ mode: args.mode }),
  },
  memory_export: {
    method: 'GET',
    path: () => '/api/v1/memory/export',
  },
  memory_import: {
    method: 'POST',
    path: () => '/api/v1/memory/import',
    // 信封即 body（后端 import_memory(payload) 直接收 dict）
    body: (a) => a.payload as Record<string, unknown>,
  },
  // memory
  get_memories: {
    method: 'GET',
    path: (a) => {
      const page = (a?.page as number) ?? 1;
      const pageSize = (a?.pageSize as number) ?? 20;
      const memoryType = a?.memoryType as string | null;
      const offset = a?.offset as number | null;
      const sessionId = a?.sessionId as string | null;
      // M3-Task 6: agent 维度过滤（前端 memoryApi.getMemories 传 agentId，透传给后端 agent_id query）
      const agentId = a?.agentId as string | null;
      const params = new URLSearchParams({
        page: String(page),
        page_size: String(pageSize),
      });
      if (memoryType) params.set('type', memoryType);
      // 批次三 step 6 (spec §4.3 line 150):
      // 前端 memoryApi.getMemories() 增加 offset / sessionId 透传,
      // 否则后端 4-way /memory/list 收不到 session 隔离和 offset cursor。
      if (offset !== null && offset !== undefined) {
        params.set('offset', String(offset));
      }
      if (sessionId) {
        params.set('session_id', sessionId);
      }
      if (agentId) {
        params.set('agent_id', agentId);
      }
      return `/api/v1/memory/list?${params.toString()}`;
    },
  },
  // 批次三 step 6 (spec §4.3 line 150):
  // 新增 GET /memory/summaries 端点 — 之前前端 memoryApi.getSessionSummaries()
  // 调用 invoke('get_session_summaries', ...) 找不到映射,直接 404。
  // sessionId 必填(spec step 5 严令禁止"全部 session"视图)。
  get_memory_diagnostics: {
    method: 'GET',
    path: () => '/api/v1/memory/diagnostics',
  },
  get_session_summaries: {
    method: 'GET',
    path: (a) => {
      const sessionId = a?.sessionId as string | null | undefined;
      const page = (a?.page as number) ?? 1;
      const pageSize = (a?.pageSize as number) ?? 20;
      const sid = sessionId ? String(sessionId) : '';
      const params = new URLSearchParams({
        session_id: sid,
        page: String(page),
        page_size: String(pageSize),
      });
      return `/api/v1/memory/summaries?${params.toString()}`;
    },
  },
  // 2026-12-10 P0: 有摘要的会话列表（记忆页摘要选择器 + 统计）
  get_recent_summary_sessions: {
    method: 'GET',
    path: (a) => `/api/v1/memory/summaries/recent?limit=${(a?.limit as number) ?? 20}`,
  },
  // 2026-12-10 P0: 记忆治理统计（设置页治理面板）
  get_memory_governance: {
    method: 'GET',
    path: () => '/api/v1/memory/governance',
  },
  // 2026-12-21 观察层（M3 observations）：综合观察列表（证据/proof/stale）
  get_observations: {
    method: 'GET',
    path: (a) => {
      const params = new URLSearchParams({
        page: String((a?.page as number) ?? 1),
        page_size: String((a?.pageSize as number) ?? 20),
      });
      return `/api/v1/memory/observations?${params.toString()}`;
    },
  },
  // 观察详情：证据来源记忆原文 + 演进史
  get_observation_detail: {
    method: 'GET',
    path: (a) => `/api/v1/memory/observations/${encodeURIComponent(String(a?.id ?? ''))}`,
  },
  // 2026-12-12 P2: 归档（软失效）记忆只读列表
  get_archived_memories: {
    method: 'GET',
    path: (a) => {
      const params = new URLSearchParams({
        page: String((a?.page as number) ?? 1),
        page_size: String((a?.pageSize as number) ?? 20),
      });
      return `/api/v1/memory/archived?${params.toString()}`;
    },
  },
  // 2026-12-12 P3: 恢复归档记忆（软失效 → active，可再次进入召回）
  restore_archived_memory: {
    method: 'POST',
    path: () => '/api/v1/memory/archived/restore',
    body: (a) => ({
      memory_type: a?.memoryType as string,
      memory_id: a?.memoryId as string,
    }),
  },
  delete_memory: { method: 'POST', path: () => '/api/v1/memory/delete' },
  // M3-Task 7: 把一条私有记忆提升到共享层（agent_id → NULL）+ 审计行。
  promote_memory: {
    method: 'POST',
    path: (a) => `/api/v1/memory/${encodeURIComponent(String(a?.id ?? ''))}/promote`,
    body: (a) => ({
      memoryType: a?.memoryType as string | undefined,
      reason: a?.reason as string | undefined,
    }),
  },
  // Task 4.3: 批量清理低质量记忆（2026-12-10 阈值校准 0.4→0.55）
  get_quality_candidates: {
    method: 'GET',
    path: (a) => {
      const params = new URLSearchParams({
        limit: String((a?.limit as number) ?? 50),
        threshold: String((a?.threshold as number) ?? 0.55),
      });
      // P4: 分位预算可选 —— 0/缺省不下发，保持旧契约。
      const maxRatio = Number(a?.maxRatio ?? 0);
      if (Number.isFinite(maxRatio) && maxRatio > 0) {
        params.set('max_ratio', String(maxRatio));
      }
      return `/api/v1/memory/quality-candidates?${params.toString()}`;
    },
  },
  batch_delete_memories: {
    method: 'POST',
    path: () => '/api/v1/memory/batch-delete',
    body: (a) => ({ items: a.items }),
  },
  // 对标 S2 (2026-09-13): 记忆写入台账（内联"记住了"提示 + 撤销）
  get_recent_memory_writes: {
    method: 'GET',
    path: (a) => {
      const params = new URLSearchParams({
        session_id: String(a?.sessionId ?? ''),
        after_seq: String((a?.afterSeq as number) ?? 0),
        limit: String((a?.limit as number) ?? 20),
      });
      return `/api/v1/memory/recent-writes?${params.toString()}`;
    },
  },
  undo_memory_write: {
    method: 'POST',
    path: () => '/api/v1/memory/undo-write',
    body: (a) => ({ session_id: a.sessionId, id: a.id }),
  },
  // 对标 S2: 用户画像 CRUD（"关于我"可编辑卡片）
  get_user_profile: { method: 'GET', path: () => '/api/v1/memory/profile' },
  create_user_profile: {
    method: 'POST',
    path: () => '/api/v1/memory/profile',
    body: (a) => ({ content: a.content, category: a.category, importance: a.importance }),
  },
  update_user_profile: {
    method: 'PUT',
    path: (a) => `/api/v1/memory/profile/${encodeURIComponent(String(a?.id ?? ''))}`,
    body: (a) => ({ content: a.content, category: a.category, importance: a.importance }),
  },
  delete_user_profile: {
    method: 'DELETE',
    path: (a) => `/api/v1/memory/profile/${encodeURIComponent(String(a?.id ?? ''))}`,
  },
  // P2 scope 轴: 项目画像 CRUD（项目级 MEMORY.md，归属=工作区绝对路径）
  get_project_profile: {
    method: 'GET',
    path: (a) => {
      const params = new URLSearchParams();
      if (a?.projectKey) params.set('project_key', String(a.projectKey));
      if (a?.sessionId) params.set('session_id', String(a.sessionId));
      const qs = params.toString();
      return `/api/v1/memory/project-profile${qs ? `?${qs}` : ''}`;
    },
  },
  create_project_profile: {
    method: 'POST',
    path: () => '/api/v1/memory/project-profile',
    body: (a) => ({
      content: a.content,
      category: a.category,
      importance: a.importance,
      project_key: a.projectKey,
      session_id: a.sessionId,
    }),
  },
  delete_project_profile: {
    method: 'DELETE',
    path: (a) => `/api/v1/memory/project-profile/${encodeURIComponent(String(a?.id ?? ''))}`,
  },
  // PR-C §5.4: front-end memoryApi.ts 调用 invoke('search_memory'|'save_memory'),
  // 但 commands.ts 没映射 → 前端 404。后端端点已存在 (legacy_routes.py:2479, :2490)。
  search_memory: {
    method: 'GET',
    path: (a) => {
      const params = new URLSearchParams({
        query: String(a?.query ?? ''),
        limit: String((a?.limit as number) ?? 20),
      });
      if (a?.memoryType) params.set('type', String(a.memoryType));
      if (a?.sessionId) params.set('session_id', String(a.sessionId));
      return `/api/v1/memory/search?${params.toString()}`;
    },
  },
  save_memory: {
    method: 'POST',
    path: () => '/api/v1/memory/save',
    // Body 字段: content (required), memory_type?, importance?, tags?
    // agent_id: 资产中心手动追加专家私有记忆（缺省 = 共享层）
    // title: 2026-11-17 记忆详情化 —— 用户可手填标题（缺省由后端按内容生成）
    body: (a) => ({
      content: a.content,
      memory_type: a.memoryType,
      importance: a.importance,
      tags: a.tags,
      ...(a.sessionId ? { session_id: a.sessionId } : {}),
      ...(a.agentId ? { agent_id: a.agentId } : {}),
      ...(a.title ? { title: a.title } : {}),
    }),
  },
  // 2026-11-17 记忆详情化：单条记忆编辑（内容/标题/标签/重要性）。
  update_memory: {
    method: 'PUT',
    path: (a) => `/api/v1/memory/${encodeURIComponent(String(a?.id ?? ''))}`,
    body: (a) => ({
      ...(a.content !== undefined ? { content: a.content } : {}),
      ...(a.title !== undefined ? { title: a.title } : {}),
      ...(a.tags !== undefined ? { tags: a.tags } : {}),
      ...(a.importance !== undefined ? { importance: a.importance } : {}),
    }),
  },
  // P0-2: 进化任务学到的偏好（preferences 表 pref_* 键）+ 画像快照刷新
  get_learned_preferences: {
    method: 'GET',
    path: () => '/api/v1/memory/preferences/learned',
  },
  update_learned_preference: {
    method: 'PUT',
    path: () => '/api/v1/memory/preferences/learned',
    body: (a) => ({ key: a.key, value: a.value }),
  },
  // 显式刷新 user_profile 冻结快照 —— 进化任务写入偏好时故意不 invalidate
  // (hermes 语义,保 prefix cache), 何时生效由用户决定。
  refresh_user_profile: {
    method: 'POST',
    path: () => '/api/v1/memory/profile/refresh',
    body: () => ({}),
  },
  // P0-3: 召回指标（含按 A/B 变体分组的对比）与用户反馈回填
  get_recall_metrics: {
    method: 'GET',
    path: (a) => {
      const limit = (a?.limit as number) ?? 20;
      return `/api/v1/memory/recall/metrics?limit=${limit}`;
    },
  },
  submit_recall_feedback: {
    method: 'POST',
    path: () => '/api/v1/memory/recall/feedback',
    body: (a) => ({ log_id: a.logId, feedback: a.feedback }),
  },
  // Task 4.5: 记忆级反馈（👍/👎/neutral）—— 按 memory_id 落 memories_feedback，
  // 与 submit_recall_feedback（按 log_id 回填 memory_recall_log）正交
  submit_memory_feedback: {
    method: 'POST',
    path: (a) => `/api/v1/memory/${encodeURIComponent(String(a?.memoryId ?? ''))}/feedback`,
    body: (a) => ({
      feedback: a.feedback,
      memory_type: a.memoryType ?? 'episodic',
      ...(a.reason ? { reason: a.reason } : {}),
    }),
  },
};
