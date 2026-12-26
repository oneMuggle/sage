import type { LLMErrorResponse } from '../../lib/errorMapping';
import type { OfficeDocType } from '../types';

/**
 * Sage API - 类型定义
 */

// ==================== Session & Message 类型 ====================

export interface Session {
  id: string;
  title: string;
  created_at: number;
  updated_at: number;
  last_message_at: number | null;
  message_count: number;
  is_pinned: boolean;
  /** 2026-12-19: 显式项目归属；null/缺失 = 未归属任何项目 */
  project_id?: string | null;
  metadata?: Record<string, unknown>;
  /** M4: 分叉源会话 id（非分叉会话为 null），侧栏 fork 徽标依赖此字段 */
  fork_root?: string | null;
  /** M4: 分叉点消息 id（源会话中的 id）；null = 分叉到源会话末尾 */
  forked_at_message_id?: string | null;
  /** P0-4 (UI 优化方案 2026-09-13): 最后一条 user/assistant 消息预览(截断 80 字符) */
  last_message_preview?: string | null;
  /** 2026-10-28: 性能统计 - 会话总用时（分钟），从创建到最后一次消息 */
  duration_minutes?: number | null;
  /** 2026-10-29 (feat/workspace-optimization): create_session 响应里附带的工作区绑定信息。
   *  后端在创建会话时同步解析默认工作区并绑定，前端不再自行推导。null = 连 scratch 都失败。 */
  workspace_binding?: SessionWorkspaceInfo | null;
  /** 标题生成尝试次数 (后端 `sessions.title_attempts`)；用于侧栏显示"生成标题中…"过渡态 */
  title_attempts?: number;
  /** M0 (2026-11-03): 会话绑定的专家（agents.id）；'primary' = 主助手。 */
  specialist_id?: string;
  /** M2 (2026-11-07): 会话类型 —— 'dm'（私聊，默认）| 'group'（群聊）。 */
  conversation_type?: 'dm' | 'group';
}

/** M2 (2026-11-07): 群聊参与者（GET /sessions/{id}/participants 单项）。 */
export interface ConversationParticipant {
  conversation_id: string;
  agent_id: string;
  /** 展示名（agents.name；缺失回退 agent_id） */
  name: string;
  /** 头像 emoji（persona_ui.avatar；缺失回退 🤖） */
  avatar: string;
  role: 'host' | 'member';
  speak_order: number;
  enabled: boolean;
  /** 加入时间（毫秒 Unix 时间戳） */
  added_at: number;
}

/** 2026-10-29 (feat/workspace-optimization): create_session 响应里的工作区信息。 */
export interface SessionWorkspaceInfo {
  /** 解析后的绝对路径 */
  path: string;
  /** 决策链命中的来源：project | session_binding | user_preference | detected | scratch */
  source: string;
  /** 是否走了 scratch 兜底（UI 可据此提示用户"当前在临时工作区"） */
  is_fallback: boolean;
}

/** M4: POST /sessions/{id}/compact 响应 */
export interface SessionCompactResult {
  ok: boolean;
  /** 实际执行了压缩时为 true；低于地板时为 false（附 reason） */
  compacted?: boolean;
  /** 未压缩原因：below_message_floor | below_token_threshold */
  reason?: string;
  /** 失败原因：llm_not_configured | compaction_failed */
  error?: string;
  message?: string;
  before: number;
  after: number;
  removed: number;
}

/** R17-A2: GET /sessions/{id}/lineage 归档条目（压缩前缀派生的归档会话） */
export interface LineageArchive {
  archive_session_id: string;
  title: string;
  message_count: number;
  /** epoch ms；后端缺省时为 null */
  archived_at: number | string | null;
  /** 归档原因：compaction_prefix 等 */
  reason?: string | null;
}

/** R17-A2: GET /sessions/{id}/lineage 响应（archives 新→旧） */
export interface SessionLineage {
  session_id: string;
  archives: LineageArchive[];
}

/** Task 11 (2026-09-17): POST /sessions/{id}/segments/retreat 响应 */
export interface SessionRetreatResult {
  /** true = 成功删除了一个 separator 并 merge segments；false = 无可删的 separator */
  ok: boolean;
}

/** Recap (2026-11-08): POST /chat/recap 响应（对标 Claude Code /recap）。 */
export interface RecapResult {
  /** 当前进度总结 */
  progress: string;
  /** 关键决策列表 */
  decisions: string[];
  /** 建议的下一步 */
  nextSteps: string[];
  /** 未解决问题 */
  openQuestions?: string[];
}

/** Recap API 响应信封 */
export interface RecapResponse {
  ok: boolean;
  recap?: RecapResult;
  reason?: string;
  error?: string;
  message?: string;
}

/** U18: POST /sessions/{id}/export 响应（JSON 信封，html 为自包含文档文本） */
export interface SessionExportResult {
  /** 自包含导出 HTML 全文（内联 CSS/JS/marked/highlight.js，离线可开） */
  html: string;
  /** 建议下载文件名，如 sage-session-<8位id>-<时间戳>.html */
  filename: string;
  session_id: string;
  message_count: number;
  /** 实际生效主题：auto / dark / light */
  theme: string;
}

export interface SessionWorkspaceBinding {
  sessionId: string;
  workspacePath: string;
  generation: number;
  activatedAt: number;
  revokedAt: number | null;
}

export type WorkspaceSearchKind =
  | 'file'
  | 'office-ppt'
  | 'office-word'
  | 'office-excel'
  | 'office-pdf'
  // Phase 3.4 (2026-09-17): allowed_paths 搜索结果 —— 与上述 kind 同构但
  // 带 `allowed-` 前缀，前端据此区分"workspace 内"与"allowed_paths 只读"。
  | 'allowed-file'
  | 'allowed-ppt'
  | 'allowed-word'
  | 'allowed-excel'
  | 'allowed-pdf';

export interface WorkspaceSearchResult {
  name: string;
  kind: WorkspaceSearchKind;
  docType: OfficeDocType | null;
  docId: string | null;
  sizeBytes: number;
  needsImport: boolean;
  sourcePath: string | null;
}

export interface WorkspaceSearchResponse {
  results: WorkspaceSearchResult[];
  total: number;
}

export interface ChatOfficeRef {
  docId: string;
  /**
   * B4 (office-p0): widened to include 'pdf' — the backend chat_refs
   * DocTypeLiteral accepts pdf refs (OfficeToolService.read dispatches
   * read_pdf) and the workspace search no longer coalesces managed pdf
   * docs to the plain-file path. Must stay in sync with
   * widgets/chat InputCard.OfficeRefChipType.
   */
  docType: 'ppt' | 'word' | 'excel' | 'pdf';
  filename: string;
}

/**
 * 用户消息的展示元数据（client_meta）—— 只用于会话气泡回显，不参与
 * LLM 上下文。后端 messages.client_meta 以 JSON-in-TEXT 持久化。
 */
export interface MessageDisplayAttachment {
  name: string;
  size: number;
  type: string;
  /**
   * 仅本地乐观展示（拖拽/粘贴后的缩略图）；发送前由 buildMessageDisplayMeta
   * 剥离，绝不落库。
   */
  dataUrl?: string;
}

export interface MessageDisplayFileRef {
  path: string;
  name: string;
}

/**
 * 落库形态的 Office 引用（snake_case）—— Electron relay 的
 * camelToSnakeKeys 会把 docId/docType 转成 doc_id/doc_type，后端原样存入
 * messages.client_meta，回读时也是 snake_case。
 */
export interface MessageDisplayOfficeRef {
  doc_id: string;
  doc_type: 'ppt' | 'word' | 'excel' | 'pdf';
  filename: string;
  /** 发送消息时的工作区根目录 —— 历史消息在切换工作区后仍能正确打开/定位文档。 */
  workspace_path?: string;
}

export interface MessageDisplayImageOcrText {
  /** 图片文件名（与 images 对齐） */
  name: string;
  /** OCR 文本（展示用，已截断到 meta 预算内） */
  text: string;
}

/**
 * 单条侦察事实（2026-11-27）—— lite scout 产出，供「事实侦察」折叠块展示。
 *
 * 后端 `backend/orchestration/scout_facts.py` 的保守解析产物：
 * 正文与来源拆开，拆不出就整行进 `text`（绝不丢内容）。
 */
export interface ScoutFact {
  /** 事实正文（原文，去掉 bullet 前缀；来源标注已拆出到 source） */
  text: string;
  /** 来源标注（无则空串） */
  source: string;
}

/** 事实清单整体（对应 client_meta.scout_facts） */
export interface ScoutFactSection {
  /** 小节标题（相关文件 / 关键事实 / 架构与结构 / 建议起点） */
  title: string;
  items: ScoutFact[];
}

export interface ScoutFactsMeta {
  facts: ScoutFact[];
  fact_count: number;
  /** 事实条数超过展示上限时为 true */
  truncated?: boolean;
  /** P1-4（2026-12-10）：结构化侦察小节（有则前端按组渲染）。 */
  sections?: ScoutFactSection[];
  /** P2-Y（2026-12-17）：scout 产出的结构化影响简报（有则渲染影响简报子块）。 */
  impact_brief?: ImpactBriefMeta;
  /** P2-Y：注入 scout 的确定性仓库种子摘要（展示元数据）。 */
  impact_seed?: ImpactSeedMeta;
  /**
   * 2026-12-18：未检查负证据（UNKNOWN_NOT_CHECKED）—— scout 结构化输出
   * `## 未检查` 小节单独解析（不混入 facts/sections）。
   */
  unchecked?: ScoutFact[];
}

/**
 * P2-Y（2026-12-17）：代码任务影响简报 —— 后端
 * `impact_brief.parse_impact_brief` 解析 scout `## 影响简报` 小节的产物。
 * 键为规范化名，值为逐条文本；仅非空键出现。
 */
export interface ImpactBriefMeta {
  change_layer?: string[];
  objective?: string[];
  scope?: string[];
  out_of_scope?: string[];
  state_owners?: string[];
  commit_sinks?: string[];
  invariants?: string[];
  affected_files?: string[];
  affected_tests?: string[];
  acceptance_criteria?: string[];
  unresolved_questions?: string[];
  /** 未识别键 / 自由行（后端保守保留） */
  notes?: string[];
}

/** P2-Y：确定性仓库种子摘要（code 后端 scout 起点）。 */
export interface ImpactSeedMeta {
  tech_stack?: string[];
  build_commands?: string[];
  test_frameworks?: string[];
  terms?: string[];
  candidate_files?: {
    path: string;
    language?: string;
    lines?: number;
    matched_terms?: string[];
  }[];
  candidate_tests?: string[];
}

export interface MessageDisplayMeta {
  /** 随消息上传的文档附件（名称/大小/类型，不含 dataUrl） */
  attachments?: MessageDisplayAttachment[];
  /** 聊天图片（同上，不含 dataUrl） */
  images?: MessageDisplayAttachment[];
  /** 本地 OCR / 用户编辑后的图片文字（仅展示，不参与 LLM 上下文） */
  image_ocr_texts?: MessageDisplayImageOcrText[];
  /** 从消息正文提取的 `@path` 文件引用 */
  file_refs?: MessageDisplayFileRef[];
  /** `@` 菜单选择的 Office 文档 */
  office_refs?: MessageDisplayOfficeRef[];
  /** 知识库引用（当前仅展示） */
  knowledge_refs?: { id: string; title: string }[];
  /**
   * 2026-11-27: lite scout 的结构化事实清单（仅展示，不参与 LLM 上下文）。
   * 落库于首条 assistant 行的 client_meta，刷新会话后回读。
   */
  scout_facts?: ScoutFactsMeta;
  /**
   * P2-4（2026-12-12）：答案级引用接地报告 —— 终稿 URL 引用是否来自
   * 本轮检索来源（coverage / unknown_citations / [unverified] 计数）。
   * 随 citation_report 流事件写入并落终稿 assistant 行，刷新后回读。
   */
  citation_report?: CitationReportPayload;
  /**
   * P0 (2026-11-04): 后端 attachments_processed 事件回写的每附件处理状态。
   * 仅内存态（流式事件更新），用于气泡上渲染"已读取/已跳过/失败"。
   * 与 attachments 按 media_id 对齐（filename 匹配兜底）。
   */
  attachments_status?: {
    media_id: string;
    filename: string;
    mime_type: string;
    status: 'ok' | 'skipped' | 'error';
    reason?: string;
    mode?: string;
    chars?: number;
    /** 2026-11-15: PDF 页数（按注入文本页标记计数） */
    pages?: number;
    /** 2026-11-15: PDF 已抽取并落盘的插图数量 */
    figures?: number;
  }[];
}

export interface WorkspaceRevokeResponse {
  revoked: boolean;
  generation: number;
}

export interface Message {
  id: string;
  session_id: string;
  role: 'user' | 'assistant' | 'system' | 'tool';
  content: string;
  created_at: number;
  model?: string;
  provider?: string;
  /**
   * wire 上是 JSON 字符串 (session_repo 原样存取, 不做 parse), 流式路径
   * 是数组 —— 消费方必须双态兼容 (见 Message.tsx 的归一化)。
   */
  tool_calls?: ToolCall[] | string | null;
  tool_call_id?: string;
  /** M2 (2026-11-07): assistant 行的实际发言专家（群聊）；NULL = 用户/未标注。 */
  sender_agent_id?: string | null;
  /** 2026-09 step-by-step: assistant 行的步序号（0 起；多步 run 时每步一行）。 */
  step_index?: number | null;
  /** alpha.36 (Bug #4): 同一 message 行内携带的 LLM 推理过程（持久化在 DB）。 */
  reasoning_content?: string | null;
  /** Task 5 (2026-09-17): 消息子类型 —— 'topic_separator' 渲染为分隔线。 */
  subtype?: string | null;
  /** R81: r71 附件检索溯源（get_messages 回读；流式经 AgentEvent.citations）。 */
  rag_citations?: RagCitation[] | null;
  /** R81: 工具命中来源（web/wiki/MCP），终稿 assistant 行落库回读。 */
  sources?: MessageSource[] | null;
  /** 用户消息展示元数据（附件/文件引用/office 引用）；刷新后回读。 */
  client_meta?: MessageDisplayMeta | null;
}

/** R81: 统一参考来源条目 —— backend/chat/sources_extractor.py 的提取产物。 */
export interface MessageSource {
  /** R86: 新增 'memory' —— @memory: 实体引用命中（渲染进记忆分组）。
   * M2-Task 4: 新增 'knowledge' —— 专家绑定的知识库检索命中，带 loc 字段
   * 可点击跳转到对应 Wiki 页面 / 项目资料 / 专家私有知识。 */
  kind: 'web' | 'wiki' | 'tool' | 'memory' | 'knowledge';
  title?: string;
  url?: string;
  snippet?: string;
  query?: string;
  path?: string;
  score?: number | null;
  server?: string;
  tool?: string;
  preview?: string;
  /** M2-Task 4 专家知识引用字段：绑定源类型、源 ID、文档标识、片段序号。 */
  source_type?: string;
  source_id?: string;
  binding_id?: string;
  binding_name?: string;
  agent_id?: string;
  chunk_index?: number | null;
  material_id?: string | null;
  project_id?: string | null;
  loc?: Record<string, unknown> | null;
}

/** R81: 附件检索溯源（r71，原 inline 形状收敛为此类型）。 */
export interface RagCitation {
  media_id: string;
  filename?: string;
  mode: string;
  chunks?: {
    index: number;
    score: number;
    /** 2026-11-15: 命中片段对应 PDF 页码范围（反查页标记得到） */
    page_start?: number;
    page_end?: number;
  }[];
}

export interface ToolCall {
  name: string;
  args: Record<string, unknown>;
  result?: string;
}

export interface ChatRequest {
  session_id: string;
  message: string;
}

export interface ChatResponse {
  message: Message;
  session?: Session;
}

// ==================== Agent 流式事件 (PR-6) ====================

/** Agent 状态机 — 与后端 backend.core.legacy.agent_state.AgentState 一致 */
export type AgentState =
  | 'idle'
  | 'thinking'
  | 'reasoning' // 新增：携带 LLM 思考/推理过程内容
  | 'reasoning_delta' // 新增：reasoning 增量事件（流式输出）
  | 'reasoning_final' // 2026-09-02: reasoning 流末尾发的全量对齐事件,前端 replace
  | 'acting'
  | 'permission_request' // M1: 工具审批卡点 — 等待用户批准/拒绝
  | 'ask_user_question' // M2 part B: AskUserQuestion 卡点 — 等待用户选择/填写
  | 'suspended' // A4 Suspend-Resume: producer 主动让出, 等 wake 触发下一轮 (2026-09 补齐, 与后端 chat_stream_registry 一致)
  | 'observing'
  | 'content_delta'
  // 2026-12-15 (P2-O): 工具参数流式增量（ACTING 之前到达），前端渲染草稿工具卡。
  | 'tool_call_delta'
  // 2026-10-13: LLM 请求失败触发自动重试时推送,携带 retry_info 载荷,
  // 前端渲染"重试中 (2/3) | 原因: 请求超时 | 等待 2秒"提示。
  | 'retry'
  // 2026-10-26: 重试退避等待期间后端每 5s 发一次心跳,只喂前端 watchdog,
  // 前端不渲染 UI。防止长退避(30s)期间 watchdog 误杀流。
  | 'heartbeat'
  | 'done'
  | 'failed'
  // 2026-09 step-by-step: 每次 ReAct 迭代结束（OBSERVING 之后）由后端产出,
  // 前端据此把当前 streaming 气泡快照为已完成 step + 准备下一步占位。
  | 'step_done'
  // 2026-10-31: 动态迭代预算检查点 — 到达软预算且进度审计判定仍在推进时,
  // 后端自动提高上限并推送 budget_info（已延长次数 / 新上限 / 审计信号）。
  | 'iteration_checkpoint'
  // Multi-Agent Orchestration (2026-08-11)
  | 'task_plan'
  | 'task_status'
  // 进度可视化 P0-2 (2026-08-12): 整盘概览事件,在 task_plan 之后立刻
  // 推送一次,前端 taskBoard 渲染"已拆解为 N 个子任务"头部信息时不必
  // 等待 subtask 状态切换就能拿到 total。后续 5 元组也可由前端 reducer
  // 实时从 task_status 聚合,本事件只承担初始化职责。
  | 'task_progress'
  // Wave 2 (2026-08-14): reviewer 复核结论事件,见 TaskReviewEvent。
  | 'task_review'
  // P1 todo 接线 (2026-08-21): agent 任务清单全量快照,与 llmStream.ts 双处一致。
  | 'todo_snapshot'
  // live-events P0 (2026-09-06): 子代理内部事件投影镜像(工具调用/结果/
  // 审批/提问/失败),见 SubagentLiveState。不进消息气泡,进任务板 live 态。
  | 'subagent_event'
  // live-events P1 (2026-09-06): run 级子代理审批模式切换回显(ask|auto)。
  | 'approval_mode'
  // S7 (2026-09-06): 工具落库产物后经活跃流推送的事件,载荷见 AgentEvent.artifact。
  | 'artifact_created'
  // R17-E: 记忆召回展示 —— L13 注入记忆上下文后推送本次命中条目,
  // 载荷见 AgentEvent.memories。
  | 'memory_used'
  // R38 (2026-09-18): 技能激活展示 —— A16 自动激活或显式 /skill 调用后
  // 推送本次激活的技能列表,载荷见 AgentEvent.skills。
  | 'skill_activated'
  // R38 (2026-09-18): 自动上下文压缩展示 —— M4 达到阈值触发压缩后推送
  // 压缩统计,载荷见 AgentEvent.compact。
  | 'compact_triggered'
  // TM2 (DSH 对标 R11): 上下文水位 —— producer 装配请求后推送确定性
  // 计量(总量/分项/预算/pressure 0-1),载荷见 AgentEvent.context_pressure。
  | 'context_pressure'
  // Task 10 (2026-09-17): 自动话题检测 — 切换 segment 时由 producer 推送。
  | 'topic_shifted'
  // r71: 附件检索注入溯源（引用块在气泡内可展开）,
  // 载荷见 AgentEvent.citations。
  | 'attachment_rag_used'
  // P0 (2026-11-04): 附件处理结果 —— 每个 attachment_media_id 注入/跳过的状态,
  // 前端据此在消息气泡上渲染 per-file 状态(已读取/已跳过/失败),载荷见 AgentEvent.attachments_status。
  | 'attachments_processed'
  // Round 3 (2026-09-19): 编排拆解前置进度（需求澄清/事实侦察）,
  // 载荷见 AgentEvent.preflight_phase。先于 task_plan 到达。
  | 'orch_preflight'
  // 2026-11-25: 统一规划进度事件（分类/澄清/侦察/拆解细粒度进度）,
  // 载荷见 AgentEvent.plan_progress；气泡内由 PlanningTimeline 渲染。
  | 'plan_progress'
  // right-panel R5 (2026-09-19): 写文件工具落盘后经活跃流推送的变更信号,
  // 前端据此防抖刷新右侧变更列表,载荷见 AgentEvent.change。
  | 'workspace_changed'
  // R81: 统一参考来源 —— 检索类工具命中（web/wiki/MCP）在 done 前
  // 一次性推送, 载荷见 AgentEvent.sources。
  | 'sources_used'
  // P2-4（2026-12-12）：答案级引用接地报告（DONE 前推送）。
  | 'citation_report'
  // 2026-10-28 (Plan Mode 增强): 计划模式收尾时的执行模式推荐 ——
  // 在 DONE 之前推送，载荷见 AgentEvent.execution_mode。
  | 'plan_execution_mode'
  // 2026-10-28 (Plan Mode 增强 Phase 2): 复杂任务深度调研结果 ——
  // scout_deep 完成后推送，载荷见 AgentEvent.research_report。
  | 'research_complete'
  // 2026-10-28 (Plan Mode 增强 Phase 3): 步骤确认卡点 ——
  // plan 执行到标记为 auto_confirm 的步骤时推送，载荷见 AgentEvent.step_confirm。
  // 前端弹出 StepConfirmDialog 等待用户操作（continue/skip/abort）。
  | 'awaiting_step_confirm'
  // 2026-11-07: 插话消费回执 —— run_loop 在迭代边界排空 steering 队列后推送,
  // 载荷见 AgentEvent.steer_info; 前端据此移除输入框上方的暂存 chip。
  | 'steer_consumed'
  // 编排可观测性 (2026-12): wave 推进事件 — 多波次编排时每波开始/完成时推送,
  // 载荷见 WaveProgressEvent。
  | 'wave_progress'
  // 编排闭环 M13 (2026-12-04): LLM 动态调整计划后的演进事件。
  | 'plan_updated';

/**
 * C5（2026-12-05）：计划级验证记录（reviewer 结论三态 + evidence）。
 * 由 plan_updated 事件的 verification 字段下发，RunSummaryPanel 渲染徽章。
 */
export interface PlanVerificationPayload {
  status: 'PASS' | 'PARTIAL' | 'FAIL';
  /** 验证结论原因（passed / assertions_failed / not_checked / no_assertions /
   *  P1-6 确定性门禁：tasks_failed / no_deliverables；旧记录缺省）。 */
  reason?: string;
  /** 2026-12-06：未通过的断言条数（高置信 NEGATIVE_EVIDENCE；不等于断言总数）。 */
  failed_count?: number;
  /** 2026-12-07：未检查断言条数（UNKNOWN_NOT_CHECKED；既非失败也非已验证）。 */
  not_checked_count?: number;
  verdict?: string;
  assertion_count?: number;
  evidence?: string[];
  at?: number;
  /** P1-6（2026-12-11）：确定性门禁来源标记（"deterministic"；reviewer 记录缺省）。 */
  gate?: string;
}

/**
 * P2-4（2026-12-12）：答案级引用接地报告。
 *
 * 后端 DONE 时对终稿做确定性核对：答案里的 URL 引用是否来自本轮检索
 * 来源（grounded_citations.verify_answer_citations），随 citation_report
 * 流事件下发并落终稿 assistant 行 client_meta（刷新后回读）。
 */
export interface CitationReportPayload {
  /** 含已登记 URL 或 [unverified] 的实质句占比（0-1）。 */
  coverage: number;
  sentences: number;
  covered: number;
  /** 本轮检索来源（web）数。 */
  registered_count: number;
  /** 答案里引用的已登记来源数（去重）。 */
  cited_count: number;
  /** 未在本轮检索来源中的 URL（可能虚构，或来自用户输入/上下文）。 */
  unknown_citations: string[];
  /** 标了 [unverified] 的句子数。 */
  unverified_count: number;
  /** 单句引用超过 3 个来源的句子数。 */
  over_cited: number;
  warnings: string[];
  /** 报告生成时间（Unix 毫秒）。 */
  at: number;
}

/**
 * TM2 (DSH 对标 R11): 上下文水位计量快照 —— 随 `state: 'context_pressure'`
 * 流事件下发（backend/chat/token_meter.py ContextPressure.to_dict()）。
 */
export interface ContextPressurePayload {
  total_tokens: number;
  budget_tokens: number;
  /** 0-1，已封顶；≥0.8 红 / ≥0.6 琥珀 */
  pressure: number;
  by_role: Record<string, number>;
  estimator: string;
}

/**
 * 工具审批请求 — M1 工具安全加固。
 *
 * 由后端 ApprovalGate 生成，随 `state: 'permission_request'` 流事件下发
 * （backend/services/permission_gate.py ApprovalRequest.to_dict()）。
 * 形态与 `GET /api/v1/permissions/pending` 返回的数组元素一致。
 */
export interface PermissionRequest {
  /** 审批请求唯一 ID（UUID），应答时作为路径参数回传 */
  request_id: string;
  /** 触发审批的工具名（如 terminal / file_write） */
  tool_name: string;
  /** 脱敏后的参数摘要（JSON 字符串） */
  args_summary: string;
  /** 风险分级（backend BashRisk / 工具能力推导） */
  risk: 'safe' | 'suspicious' | 'destructive';
  /** 给用户看的审批原因说明 */
  message: string;
  /** 创建时间戳（epoch 秒，浮点） */
  created_at: number;
  /** 2026-12-06: 触发审批的工具调用 id（后端新增；旧后端缺省）。 */
  tool_call_id?: string;
  /**
   * live-events P1 (2026-09-06): 请求来自编排子代理时携带的任务上下文
   * （后端 SubagentEventSink 注入）。主 agent 审批请求无此字段。
   */
  subagent?: {
    run_id: string;
    task_id: string;
    agent_id: string;
    goal: string;
  };
  /** U15: 写类工具的将写入内容 unified diff（无法生成时缺省，回退 args_summary） */
  diff_preview?: string;
  /**
   * Phase 3.3 (2026-09-17): 工具参数中提取的目标路径（绝对路径），
   * 用于前端"项目级允许"按钮 —— 用户可一键将该路径加入 allowed_paths。
   * 无路径参数时缺省。
   */
  target_path?: string;
  /**
   * R95: 后端从 PluginToolBridge 已发布记录注入的权威插件名。
   * 只有携带此字段的插件工具审批才提供“整个插件”记住范围；
   * 前端不按工具名字符串自行猜测插件名。
   */
  plugin_name?: string;
  /** 2026-12-18：自动收口时间戳（epoch 秒，= created_at + 超时秒数；旧后端缺省）。 */
  expires_at?: number;
}

/** 问题选项 — QuestionDialog 渲染为可选卡片 */
export interface QuestionOption {
  /** 选项文本（回传给 agent 的值） */
  label: string;
  /** 选项的补充说明（可选） */
  description?: string | null;
}

/**
 * 用户提问请求 — M2 part B: AskUserQuestion。
 *
 * 由后端 UserQuestionGate 生成，随 `state: 'ask_user_question'` 流事件下发
 * （backend/services/question_gate.py QuestionRequest.to_dict()）。
 * 形态与 `GET /api/v1/questions/pending` 返回的数组元素一致。
 */
export interface UserQuestion {
  /** 提问请求唯一 ID（UUID），应答时作为路径参数回传 */
  request_id: string;
  /** 展示给用户的完整问题文本 */
  question: string;
  /** 可选短标签（UI chip，如"输出格式"） */
  header?: string | null;
  /** 2-4 个选项 */
  options: QuestionOption[];
  /** 是否允许多选 */
  multi_select: boolean;
  /** 创建时间戳（epoch 秒，浮点） */
  created_at: number;
  /** P2-X：定时提问（true 时到期 agent 先继续；仍可迟到补答） */
  timed?: boolean;
  /** P2-X：定时等待秒数（timed 模式） */
  timeout_secs?: number;
  /** P2-X：到期时间戳（epoch 秒，浮点，供前端倒计时） */
  expires_at?: number;
  /** P2-X：迟到回答窗口截止时间戳（epoch 秒，流结束后对话框保留到此为止） */
  late_expires_at?: number;
  /** 2026-12-26：子代理提问来源（subagent_events._on_question 附加；主 agent 提问无此字段） */
  subagent?: {
    run_id?: string;
    task_id?: string;
    agent_id?: string;
    goal?: string;
  };
  /** 2026-12-26：批量澄清进度（plan_preflight）：0-based 下标 / 总题数 */
  batch_index?: number;
  batch_total?: number;
}

/** 流式聊天工具调用 (对应 OpenAI 工具调用格式) */
export interface AgentToolCall {
  id: string;
  type: 'function';
  function: {
    name: string;
    /** 字符串化的JSON 参数 */
    arguments: string;
  };
}

/** 流式聊天工具结果 */
export interface AgentToolResult {
  tool_call_id: string;
  role: 'tool';
  content: string;
  /** 2026-12-06: 后端工具失败信号（事件 wire 新字段，旧数据缺省）。 */
  is_error?: boolean;
}

// ─── Multi-Agent Orchestration 窄类型事件 (2026-08-11) ─────────────────
// 与 llmStream.ts 双处一致 —— useChat taskBoard 状态机的数据类型。
export interface TaskPlanItem {
  task_id: string;
  agent_id: string;
  goal: string;
  // P1-6 (2026-08-14): 依赖透传 —— 后端 task_plan 事件带 depends_on。
  depends_on?: string[];
  parent_task_id?: string | null;
  depth?: number;
  // 2026-10-28 (Plan Mode 增强 Phase 3): 自动确认标记。
  // confirm_marker 规则引擎扫描 goal 后写入；true 表示执行前弹 StepConfirmDialog。
  auto_confirm?: boolean;
  // M3.3: Planner 对单任务 LLM 迭代轮次的预估（1-15，可缺省）。
  estimated_iterations?: number | null;
  // M3.3: 复杂度档位（low | medium | high，可缺省）。
  complexity?: 'low' | 'medium' | 'high' | null;
  // P1-5（2026-12-11）：可选写范围（仓库相对路径/目录前缀，告警用）。
  writes?: string[];
  // P1-5：同波并行任务的写范围重叠对端 task_id（后端注解，仅告警）。
  write_overlap_with?: string[];
  // P2（2026-12-18）：验收标准（模板/LLM 结构化字段，可缺省）。
  acceptance?: string;
}

export interface TaskPlanEvent {
  state: 'task_plan';
  run_id: string;
  plan: TaskPlanItem[];
  // 编排计划卡片 UX (2026-10-26): 规划思路（为什么这样拆解）—— 后端
  // task_plan 事件透传 Planner.reasoning，前端 PlanCard 折叠展示，
  // 让用户看到 LLM 的决策过程而不是只有干巴巴的任务清单。
  reasoning?: string;
}

// 2026-10-28 (Plan Mode 增强 Phase 3): skipped —— 用户在步骤确认对话框
// 选择"跳过此步"，dispatcher 不派发该步直接进入下一任务。
export type TaskStatusValue =
  | 'queued'
  | 'running'
  | 'paused'
  | 'done'
  | 'failed'
  | 'cancelled'
  | 'skipped';

export interface TaskStatusEvent {
  state: 'task_status';
  run_id: string;
  task_id: string;
  status: TaskStatusValue;
  agent_id: string;
  goal: string;
  error: string | null;
  output_preview: string | null;
  // P0-7 (2026-08-20): 重试次数 —— 后端 _emit_task_status 一直携带,此前前端未声明被静默丢弃。
  retry_count?: number;
  // RD13+ (round15): 重派来源任务 ID —— conductor 用 retry_of 重派时携带,
  // 任务树据此渲染"重派"徽章（可追溯哪些任务是重做的）。普通任务无此键。
  retry_of?: string;
  // BU9 (round20) + BU13 (round24): 终态任务附带的本任务 token 消耗 ——
  // round24 起语义收敛为 per-task 归因（usage_events.task_id 过滤），
  // 且预算关闭也携带；queued/running 不带。任务树渲染消耗可见性。
  used_tokens?: number;
  // M4.3b (2026-11-23): 终态任务已定价金额（USD 估算）—— usage_events
  // 中该 task 的已知定价行合计；全未知定价不带键（未知 ≠ 免费）。
  used_cost_usd?: number;
  // BU13 (round24): 终态任务执行时长（毫秒）—— started_at→finished_at；
  // 二者齐备才携带。任务树行内渲染耗时徽章。
  duration_ms?: number;
  // BU15 (round29): 【UI 注入，后端不发】running 状态被前端 ingestion
  // 观察到的本地时间戳（Date.now()），任务树行内实时计时用；终态后消失。
  runningSince?: number;
  // live-events P0 (2026-09-06): 派发本批次的 conductor 工具调用 ID —— 聊天流内
  // 把子代理实时步骤关联到 "Delegate <goal>" 卡片的关联键。
  parent_tool_call_id?: string | null;
  // 任务层级（spec 2026-09-19）：后端 _emit_task_status 固定携带，
  // 前端据此渲染任务树缩进/折叠。旧事件缺省 → 根节点、深度 0。
  parent_task_id?: string | null;
  depth?: number;
  // RP1 (round34, 2026-09-19): 被 LLM 动态调整过计划的任务 —— conductor 在 run
  // 中改过目标 / 新增 / 取消该任务时携带，任务树渲染"已调整"徽章（可追溯哪些
  // 任务偏离了初始计划）。普通任务无此键。
  adjusted?: boolean;
  // 编排闭环 M14 (2026-12-04): 失败分类与恢复动作（与 llmStream.ts 同步）。
  failure_class?: string;
  recovery_actions?: { action: string; label: string }[];
  // P1-3（2026-12-10）：等待原因枚举（approval/questionnaire/plan_confirm/
  // dependency/owner_stop/verification/infra/unknown）。
  wait_reason?: string;
  // P1-2 (2026-12-09): 恢复方案（场景/步骤/尝试状态/升级策略）。
  retriable?: boolean;
  escalation?: 'human' | 'abort' | 'continue';
  recovery_plan?: {
    scenario: string;
    steps: { action: string; label: string }[];
    auto_attempts_allowed: number | null;
    attempt_count: number;
    max_attempts: number | null;
    state: 'not_attempted' | 'attempted' | 'exhausted';
    escalation: 'human' | 'abort' | 'continue';
  };
}

// 编排可观测性 (2026-12): wave 推进事件 — 多波次编排时,每波开始/完成各推送一次。
// 前端据此渲染 wave 进度条（当前波 / 总波数）及波次内的任务归属。
export interface WaveProgressEvent {
  state: 'wave_progress';
  wave_phase: 'started' | 'completed';
  wave_index: number;
  total_waves: number;
  task_ids: string[];
}

// ─── live-events P0 (2026-09-06): 子代理实时执行镜像 ───────────────────

/** 子代理单条执行事件的阶段（后端 subagent_events.PHASE_* 镜像） */
export type SubagentEventPhase =
  | 'tool_call'
  | 'tool_result'
  | 'approval_requested'
  | 'approval_resolved'
  | 'question'
  | 'failed'
  | 'budget_extended';

/** 后端 ``subagent_event`` 镜像事件（与 useChat 宽松 AgentEvent 同步收敛） */
export interface SubagentLiveEvent {
  state: 'subagent_event';
  run_id: string;
  task_id: string;
  agent_id: string;
  goal: string;
  parent_tool_call_id?: string | null;
  phase: SubagentEventPhase;
  iteration?: number;
  /** 任务树行内实时步骤文案（后端预拼装,截断防刷屏） */
  live_step?: string;
  tool_name?: string | null;
  args_summary?: string | null;
  preview?: string | null;
  is_error?: boolean;
  approved?: boolean;
  /** M4.1: 工具调用关联键（tool_call ↔ tool_result 匹配，兼容旧后端缺省）。 */
  tool_call_id?: string | null;
  /** M4.1: tool_result 阶段的工具执行耗时（毫秒）。 */
  duration_ms?: number;
  ts?: number;
}

/** 单个子任务的实时执行态（任务板 ``live[task_id]``,环形缓冲最近 20 条） */
export interface SubagentLiveState {
  /** 行内实时步骤文案(最新一条,如 "🔧 read_file src/x.py") */
  liveStep: string | null;
  /** 等待审批时的工具名(ApprovalDialog 之外,任务行上的 ⏳ 徽章) */
  waitingApproval: string | null;
  /** 最近事件环形缓冲(尾新头旧,后端预算封顶 + 前端 20 条封顶) */
  events: SubagentLiveEvent[];
}

/** 进度可视化 P0-2 (2026-08-12): 整盘概览事件。
 *
 * 后端在 `task_plan` 之后立即推送一次 (total=N, done=0, running=0,
 * queued=N, failed=0),后续也可在 task_status 状态切换时同步更新。
 * 字段是 5 元组,前端 taskBoard.progress 字段与之一一对应。
 */
export interface TaskProgressEvent {
  state: 'task_progress';
  run_id: string;
  total: number;
  done: number;
  running: number;
  queued: number;
  failed: number;
  cancelled: number;
  // Phase 3 (2026-10-28): 步骤确认跳过数；旧后端不携带时为 undefined。
  skipped?: number;
}

/** Wave 2 (2026-08-14): reviewer 复核结论事件（spec §5.2）。
 *
 * 后端 ``_run_review`` 产出 verdict 后推送到 NDJSON 流,前端据此展示
 * "复核通过 / 存在疑问"等结论。字段与 backend ``_emit_task_review`` 一致。
 */
export type ReviewVerdict = 'pass' | 'fail';

export interface TaskReviewEvent {
  state: 'task_review';
  run_id: string;
  task_id: string;
  reviewer_id: string;
  verdict: ReviewVerdict;
  assertion_count: number;
  summary: string;
}

/** P1 todo 接线: agent 自维护清单的全量快照事件,与 llmStream.ts 双处一致。 */
export type TodoStatus = 'pending' | 'in_progress' | 'completed';

export interface TodoItem {
  content: string;
  status: TodoStatus;
  activeForm?: string;
  /** P2（2026-12-18）：依赖的其它待办项 content 列表（可选；未完成即阻塞）。 */
  depends_on?: string[];
}

export interface TodoSnapshotEvent {
  state: 'todo_snapshot';
  session_id: string;
  todos: TodoItem[];
}

/** 第二轮 C1: 终稿生成统计（毫秒 / tokens；拿不到的项省略） */
export interface GenerationStats {
  input_tokens?: number;
  output_tokens?: number;
  first_token_ms?: number;
  latency_ms?: number;
}

/** 2026-10-13: LLM 重试事件载荷（随 state='retry' 推送） */
export interface RetryInfo {
  attempt: number;
  max_attempts: number;
  error_type: string;
  error_message: string;
  delay: number;
  /** 2026-11-02: 重试总时长预算（秒）；0/缺省 = 不限 */
  budget_total_s?: number;
  /** 2026-11-02: 本次等待结束后剩余的预算秒数（后端可省略） */
  budget_remaining_s?: number;
  /**
   * 2026-11-03: 重试阶段 —— backoff = 退避等待中（等 delay 秒后重试）；
   * in_flight = 重试请求已发出、在途等待上游响应。缺省按 backoff 处理。
   */
  phase?: 'backoff' | 'in_flight';
  /** 2026-11-03: 本次重试链路已累计耗时（秒，含在途请求与退避） */
  elapsed_s?: number;
  /** 2026-11-03: 本次尝试的请求超时上限（秒）—— in_flight 阶段用于提示还剩多久判超时 */
  attempt_timeout_s?: number;
  /** 2026-11-03: 事件来源（如 compaction = 会话压缩触发的后台调用） */
  source?: string;
  /**
   * 2026-11-26: failover = 端点自动切换提示（无倒计时/尝试次数语义）。
   * 缺省按普通 retry 处理。
   */
  kind?: 'retry' | 'failover';
  from_endpoint?: string | null;
  to_endpoint?: string | null;
  from_endpoint_name?: string | null;
  to_endpoint_name?: string | null;
  hop_index?: number;
  total_hops?: number;
}

// ==================== 统一规划进度事件 (2026-11-25) ====================

/** 规划流水线阶段（后端 plan_progress 事件的 stage）。 */
export type PlanProgressStage =
  | 'mode_classify'
  | 'complexity_classify'
  | 'clarify'
  | 'scout'
  | 'scout_deep'
  | 'decompose';

/** 单阶段状态（后端 plan_progress 事件的 status）。 */
export type PlanProgressStatus = 'started' | 'progress' | 'done' | 'skipped' | 'failed';

/** 进度条目类别（后端 plan_progress 事件的 kind）。 */
export type PlanProgressKind =
  | 'message'
  | 'thinking'
  | 'tool_call'
  | 'tool_result'
  | 'reasoning'
  | 'heartbeat'
  | 'skip_reason'
  | 'error';

/** 统一规划进度条目（state === 'plan_progress' 时的载荷）。 */
export interface PlanProgressItem {
  stage: PlanProgressStage;
  status: PlanProgressStatus;
  kind: PlanProgressKind;
  text: string;
  detail?: Record<string, unknown>;
  elapsed_ms?: number;
}

/** 流式聊天事件 (NDJSON 协议的一行) */
export interface AgentEvent {
  state: AgentState;
  iteration: number;
  /** 2026-09 step-by-step: 当前事件所属 step 序号（与 iteration 对齐; STEP_DONE 时明确设置）。 */
  step_index?: number;
  content?: string;
  reasoning?: string; // LLM 思考/推理过程内容
  tool_call?: AgentToolCall;
  tool_result?: AgentToolResult;
  /** producer 失败信封: LLMError.to_dict() 为 dict; 旧路径/限额拦截为 str */
  error?: string | { type?: string; message?: string; status_code?: number };
  /** client_message_id 协议: DONE 附带 assistant 消息的服务端 id, 供前端替换占位 id */
  message_id?: string;
  /** 首轮对话标记: 标题将在后台生成, 前端稍后补刷侧栏 (2026-09) */
  title_pending?: boolean;
  /** 第二轮 B2: DONE 携带的 LLM 终止原因（length = 触达输出上限被截断） */
  finish_reason?: string;
  /** 第二轮 C1: DONE 携带的终稿生成统计（tokens / 首字延迟 / 总耗时） */
  generation_stats?: GenerationStats;
  /** 阶段 4: 当前执行 agent 的 ID (供前端显示"当前处理 agent") */
  agent_id?: string;
  /** M1: state === 'permission_request' 时携带的审批请求详情 */
  permission_request?: PermissionRequest;
  /** M2 part B: state === 'ask_user_question' 时携带的提问详情 */
  user_question?: UserQuestion;
  /** 2026-10-13: state === 'retry' 时携带的重试详情 */
  retry_info?: RetryInfo;
  /** 会话元数据更新事件 (非 agent 事件, 由 producer 在流末尾推送) */
  type?: string;
  subtype?: string;
  title?: string;
  // Round 3 (2026-09-19): state === 'orch_preflight' 时的阶段载荷。
  preflight_phase?:
    | 'clarify'
    | 'scout'
    | 'complexity_classify'
    | 'execution_mode_classify'
    | 'scout_deep';
  /** 2026-11-25: 统一规划进度事件（state === 'plan_progress'）。 */
  plan_progress?: PlanProgressItem;
  // 2026-10-28: Plan Mode 增强 — 复杂度分类结果。
  complexity?: 'simple' | 'medium' | 'complex';
  // 2026-10-28: Plan Mode 增强 — 执行模式分类结果。
  execution_mode?: 'single' | 'multi' | 'ask_user';
  execution_mode_confidence?: number;
  /** 2026-10-28: Plan Mode 增强 — 分类器判断依据（ask_user 时展示给用户） */
  execution_mode_reasoning?: string;
  // 2026-10-28: Plan Mode 增强 Phase 2 — 复杂任务深度调研结果。
  // state === 'research_complete' 时携带的调研报告。
  research_report?: import('./planModeTypes').ResearchReport;
  // 2026-10-28: Plan Mode 增强 Phase 3 — 步骤确认卡点。
  // state === 'awaiting_step_confirm' 时携带的步骤信息。
  step_confirm?: import('./planModeTypes').StepConfirmInfo;
  // 2026-10-31: 动态迭代预算检查点载荷。
  // state === 'iteration_checkpoint' 时携带已延长的预算与审计信号。
  budget_info?: {
    level?: string;
    previous_budget?: number;
    next_budget?: number;
    extensions?: number;
    stuck_score?: number;
    progress_signals?: number;
    reasons?: string[];
  };
  // 2026-11-07: state === 'steer_consumed' 时携带被消费的插话 id 列表。
  // 前端据此移除暂存区 chip 并按 id 落聊天区（与撤回竞态的去重依据）。
  steer_info?: { ids: string[] };
  // 2026-12-15 (P2-O): state === 'tool_call_delta' 时携带工具参数增量
  // （{index, id, name, arguments_delta}，ACTING 之前实时下发）。
  tool_call_delta?: {
    index: number;
    id?: string;
    name?: string;
    arguments_delta?: string;
  };
  // 编排可观测性 (2026-12): state === 'wave_progress' 时的 wave 载荷。
  // 前端据此渲染多波次编排进度（当前波 / 总波数 / 波内任务）。
  wave_phase?: 'started' | 'completed';
  wave_index?: number;
  total_waves?: number;
  task_ids?: string[];
  // Multi-Agent Orchestration (2026-08-11): 宽松字段（与 llmStream.ts AgentEvent 同步）
  run_id?: string;
  plan?: TaskPlanItem[];
  // 编排闭环 M13 (2026-12-04): 计划演进事件载荷（与 llmStream.ts 同步）。
  revision?: number;
  plan_change?: {
    action: 'add' | 'update' | 'cancel' | 'failure' | 'verify' | 'write_overlap';
    // P1-5（2026-12-11）：write_overlap 事件不带单一 task_id（全计划级）。
    task_id?: string;
    goal?: string;
    agent_id?: string;
    updated_fields?: string[];
    depends_on?: string[];
    parent_task_id?: string | null;
    reason?: string;
    error?: string;
    /** P1-5：写范围重叠事件载荷 `task_id -> 对端 task_id[]`。 */
    overlaps?: Record<string, string[]>;
  };
  /** C5（2026-12-05）：计划级验证记录（PASS/PARTIAL/FAIL + evidence）。 */
  verification?: PlanVerificationPayload;
  task_id?: string;
  status?: TaskStatusValue;
  goal?: string;
  output_preview?: string | null;
  retry_count?: number;
  // 进度可视化 P0-2 (2026-08-12): 5 元组快照字段,与 TaskProgressEvent 对齐。
  total?: number;
  done?: number;
  running?: number;
  queued?: number;
  failed?: number;
  cancelled?: number;
  // Wave 2 (2026-08-14): task_review 事件 4 可选字段（仅 state='task_review' 时携带）。
  reviewer_id?: string;
  verdict?: ReviewVerdict;
  assertion_count?: number;
  summary?: string;
  // P1 todo 接线: todo_snapshot 全量快照字段,与 llmStream.ts 双处一致。
  todos?: TodoItem[];
  session_id?: string;
  // P0 (2026-11-04): attachments_processed 事件关联的 user 消息 id（u-<cmid>）。
  user_message_id?: string | null;
  // Task 10 (2026-09-17): topic_shifted 事件载荷 — 自动切换 segment 时推送。
  segment_id?: number;
  reason?: string;
  // live-events P0 (2026-09-06): subagent_event 镜像字段(收敛类型见
  // SubagentLiveEvent,这里保持宽松 AgentEvent 可直接 cast)。
  // 2026-11-25: 同一字段也承载 orch_preflight 事件的真实阶段名（后端用 phase
  // 而非 preflight_phase，读取时优先 preflight_phase），故扩为并集。
  phase?:
    | SubagentEventPhase
    | 'clarify'
    | 'scout'
    | 'complexity_classify'
    | 'execution_mode_classify'
    | 'scout_deep';
  live_step?: string;
  tool_name?: string | null;
  args_summary?: string | null;
  preview?: string | null;
  is_error?: boolean;
  approved?: boolean;
  // M4.1: 工具关联键与耗时（与 SubagentLiveEvent 同步）。
  tool_call_id?: string | null;
  duration_ms?: number;
  parent_tool_call_id?: string | null;
  ts?: number;
  // live-events P1: approval_mode 切换回显字段。
  mode?: 'ask' | 'auto';
  // S7 (2026-09-06): artifact_created 事件载荷（工具线程落库后经活跃流推送）。
  artifact?: {
    id: string;
    path: string;
    name: string;
    kind: string;
    size: number;
    created_at: number;
  };
  // R17-E: memory_used 事件载荷（L13 记忆注入命中条目,气泡内可展开）。
  memories?: { id: string; memory_type: string; preview: string }[];
  // R38: skill_activated 事件载荷（A16 自动激活或显式 /skill 调用的技能列表）。
  skills?: { name: string; triggers_matched: string[] }[];
  // R38: compact_triggered 事件载荷（M4 自动压缩统计）。
  compact?: { before: number; after: number; removed: number };
  // TM2 (DSH 对标 R11): context_pressure 事件载荷（确定性上下文计量）。
  context_pressure?: ContextPressurePayload;
  // r71: attachment_rag_used 事件载荷（超长文档检索注入溯源）。
  citations?: {
    media_id: string;
    mode: string;
    chunks?: { index: number; score: number }[];
    filename?: string;
  }[];
  // P0 (2026-11-04): attachments_processed 事件载荷 —— 每附件处理状态,
  // 前端据此在用户消息气泡上渲染 per-file 状态。
  attachments_status?: {
    media_id: string;
    filename: string;
    mime_type: string;
    status: 'ok' | 'skipped' | 'error';
    reason?: string;
    mode?: string;
    chars?: number;
    /** 2026-11-15: PDF 页数（按注入文本页标记计数） */
    pages?: number;
    /** 2026-11-15: PDF 已抽取并落盘的插图数量 */
    figures?: number;
  }[];
  // right-panel R5 (2026-09-19): workspace_changed 事件载荷（写文件工具
  // 落盘后经活跃流推送；path 为工具视角路径，刷新语义以 git status 为准）。
  change?: { path: string; kind?: string };
  // R81: sources_used 事件载荷（检索类工具命中，done 前一次性推送）。
  sources?: MessageSource[];
  // P2-4（2026-12-12）：citation_report 事件载荷（引用接地报告，DONE 前推送）。
  citation_report?: CitationReportPayload;
}

// ==================== 错误类型定义 ====================

export interface ApiError {
  error: string;
  message: string;
  details?: Record<string, unknown>;
  llmError?: LLMErrorResponse;
}

// ==================== Chat 配置 ====================

export interface ChatConfig {
  apiKey?: string;
  apiUrl?: string;
  model?: string;
  /**
   * Task 5: 请求方指定的端点 id —— 优先于持久化设置，用于上下文窗口解析与
   * 用量/端点归因（尤其会话级模型覆盖）。Electron relay 转成 endpoint_id。
   */
  endpointId?: string;
  /**
   * Task 7 (2026-10-28) 智能路由：调用方声明的任务类型，仅在 routing.mode=auto
   * 时由 useChat 写入；后端 ChatRequest.task_type 消费。未设置 = 后端按 "chat"。
   */
  taskType?: string;
  /** 前端推断的模型能力(chat / vision / embedding 等),供后端决策图片处理路径 */
  capabilities?: string[];
  maxContext?: number;
  /** Task 5 (2026-09-15): auto-context resolution flag.
   * true = backend resolves effective window from catalog; false = use maxContext as fixed cap.
   */
  autoContext?: boolean;
  temperature?: number;
  // 推理参数（PR-7a 透传到后端 → LLMConfig → 请求体）
  // - provider: 前端在 settings 选的真实 provider,后端用它路由
  //   (openai / claude / gemini / deepseek / ollama / custom)
  // - reasoningEffort: OpenAI o1/o3/5 + DeepSeek OpenAI 兼容代理
  // - thinkingBudget: Gemini 2.5 OpenAI 兼容模式
  provider?: string;
  reasoningEffort?: 'low' | 'medium' | 'high';
  thinkingBudget?: number;
  /** Multi-Agent Orchestration: auto | force_multi | force_single | template:<id>（缺省 auto） */
  orchestrationMode?: string;
  // Wave 3 (2026-08-14): resume 恢复流 —— plan_override 逐字恢复（跳过 LLM 拆解）。
  planOverride?: TaskPlanItem[];
  runId?: string;
  // PM1 (round8): 单 agent 计划模式 —— 本次 run 只读 + 计划产出指令，
  // 完成后前端出批准条（与 orchestrationMode 互斥，后端强制 single）。
  planMode?: boolean;
  // 对标 S2 (2026-09-13): 临时聊天 —— 本轮不注入记忆也不做记忆提取。
  memoryDisabled?: boolean;
  /**
   * Task 5 (2026-09-17): 上下文重置标记 —— true 时后端在本轮消息前插入
   * topic_separator 并清空 LLM 历史窗口，实现"新话题"显式分界。
   */
  contextReset?: boolean;
  /** 第二轮 C2: 原位重新生成 —— 锚点 user 消息 id（后端不再落 user 消息） */
  regenerateOf?: string;
  /**
   * 2026-10-26: 前端流式 watchdog 静默超时（毫秒）。连续 N 毫秒无任何事件到达
   * 则视为流已死并中断。默认 180_000。useChat 从用户设置 llmTotalTimeoutS
   * （秒）读取后传入，保证与后端动态超时对齐，避免后端还在重试前端已放弃。
   */
  watchdogSilenceMs?: number;
}

export function auditChatAndEventTypesGovernance(
  state: {
    taskStatus?: TaskStatusValue | string;
    todoStatus?: TodoStatus | string;
  } = {},
): {
  module: 'src/shared/api/types/chatAndEventTypes.ts';
  phase: 'P146';
  taskStatus: TaskStatusValue;
  todoStatus: TodoStatus;
  healthy: boolean;
} {
  const taskStatus: TaskStatusValue =
    state.taskStatus === 'queued' ||
    state.taskStatus === 'running' ||
    state.taskStatus === 'failed' ||
    state.taskStatus === 'cancelled'
      ? state.taskStatus
      : 'done';
  const todoStatus: TodoStatus =
    state.todoStatus === 'pending' || state.todoStatus === 'in_progress'
      ? state.todoStatus
      : 'completed';
  return {
    module: 'src/shared/api/types/chatAndEventTypes.ts',
    phase: 'P146',
    taskStatus,
    todoStatus,
    healthy: taskStatus !== 'failed',
  };
}
