/** Settings version for future migration support */
export const SETTINGS_VERSION = '4.0.0';

/** localStorage key for settings persistence */
export const SETTINGS_STORAGE_KEY = 'sage-settings';

/** Model capability types */
export type ModelCapability = 'chat' | 'vision' | 'embedding' | 'tts' | 'asr' | 'image_gen';

/**
 * A model discovered from an endpoint's /v1/models.
 *
 * @deprecated 2027-01-28 前移除：读取方应改用 model-catalog（catalog-first；本字段仅作离线回退）。
 */
export interface DiscoveredModel {
  id: string;
  capabilities: ModelCapability[];
  endpointId: string;
}

/**
 * 端点协议 — Task 1 (2026-08-23): 用于区分 LM Studio / Ollama / OpenAI 兼容 / Anthropic / Gemini.
 *
 * - 'openai-compatible': 默认值, 适用于 OpenAI / LM Studio / 一切 ``/v1/*`` 接口.
 * - 'ollama': Ollama 原生 ``/api/chat`` 接口 (非 ``/v1/chat/completions``).
 * - 'anthropic': Anthropic Messages API 协议 (v1/chat/completions 的反义词).
 * - 'gemini': Google Gemini generateContent 接口.
 *
 * 后端 _migrate_default_protocol 对历史端点写入默认值 'openai-compatible',
 * 前端新建端点也强制写入, 防止空字符串落到 DB.
 */
export type EndpointProtocol = 'openai-compatible' | 'anthropic' | 'gemini' | 'ollama';

/**
 * 端点限额 (2026-09-18 端点限额用量优化 P0-B).
 * 0 / 缺省 = 不限额。仅用于用量面板的进度与预警展示, 不做请求侧熔断 (P1)。
 */
export interface EndpointQuota {
  /** 日 token 用量上限 (UTC 日) */
  dailyTokens?: number;
  /** 月费用预算 (USD, UTC 月) */
  monthlyBudgetUsd?: number;
}

/** Configuration for a single endpoint */
export interface EndpointConfig {
  id: string;
  name: string;
  baseUrl: string;
  apiKey: string;
  /**
   * 端点协议 (Task 1 2026-08-23): 'openai-compatible' (默认) | 'anthropic' | 'gemini' | 'ollama'.
   * 历史端点 (没有此字段) 经后端 ``_migrate_default_protocol`` fallback 到 'openai-compatible'.
   */
  protocol: EndpointProtocol;
  /**
   * 上游模型 ID — LM Studio 用户常填的 ``qwen2.5-7b-instruct`` / ``llama-3-8b-instruct`` 等.
   * 与 localModelPath 互斥但并存以支持 hybrid (Ollama 边远端边本地).
   */
  modelId: string;
  /**
   * 本地模型文件绝对路径 — Ollama 等本地推理后端用.
   * 与 modelId 互斥但并存以支持 hybrid; 留空表示走远端 modelId.
   */
  localModelPath: string;
  /** 端点限额 (选填; 后端 LEGAL_ENDPOINT_KEYS 已放行 quota 嵌套对象) */
  quota?: EndpointQuota;
  /**
   * 2026-11-26: 故障转移优先级（1 = 最高）。缺省 = 未排序（排在已排序端点之后）。
   * 后端 llm_factory 构链时按 priority 升序排列；设置页上下移按钮会重排为 1..N。
   */
  priority?: number;
  discoveredModels: DiscoveredModel[];
  lastDiscoveredAt: number | null;
  /**
   * 2026-11-03: 思考过程参数 —— per-endpoint 配置,透传到上游 LLM 请求体。
   * reasoningEffort 对应 OpenAI reasoning_effort ('low'|'medium'|'high');
   * thinkingBudget 对应 Anthropic thinking.budget_tokens / DeepSeek thinking_budget。
   * null = 不发送该参数(上游模型不进入思考模式)。
   */
  reasoningEffort: 'low' | 'medium' | 'high' | null;
  thinkingBudget: number | null;
  /**
   * 2026-08-26 (OWASP A02:2021): 后端 redact_secrets 在 GET 响应里把
   * apiKey 置为 "" 并打这个 flag. 客户端按 id 在 localStorage 中找回真实 key.
   * sanitizeForBackend 不在白名单里, 不会回写; 仅在 GET → loadSettings 路径消费.
   */
  hasApiKey?: boolean;
  /**
   * 2026-11-08: 内网救援工具写入时间戳 (毫秒 Unix epoch) —— 端点最后一次
   * 被 rescue CLI 修改 apiKey 的时间。用于 ``restoreRedactedApiKeys`` 与
   * localStorage 缓存比较，避免后端已更新的 key 被旧本地缓存覆盖
   * (plan §136 内网救援工具). 缺省 undefined = 未由救援工具修改过。
   */
  apiKeyUpdatedAt?: number;
}

/** User's model selection — binds a model to its source endpoint */
export interface ModelSelection {
  endpointId: string | null;
  modelId: string | null;
}

/** User's model selections per type */
export interface ModelSelections {
  chatModel: ModelSelection;
  visionModel: ModelSelection;
  embeddingModel: ModelSelection;
  ttsModel: ModelSelection;
  asrModel: ModelSelection;
  imageGenModel: ModelSelection;
}

/** Wiki feature flags */
export interface WikiSettings {
  /** When true, project create/open shows a native folder picker "Browse" button. Set false to fall back to plain text input. */
  useFolderPicker: boolean;
}

// Wave 3 P2-9 (2026-08-14): 编排执行参数。RD16 (round26) 起前端键集与
// 后端 OrchSettings 完全对齐（scratchRoot 此前仅后端配置，现透出设置页）。
export interface OrchSettings {
  maxConcurrentSubagents: number; // 4
  // P2-R (2026-12-16): 单 run 子代理总数上限（0 = 不限）。
  maxTotalSubagentsPerRun: number; // 24
  maxAggregateChars: number; // 120 * 1024
  maxSubagentResultChars: number; // 50 * 1024
  maxRetries: number; // 2
  maxLaneIterations: number; // 8
  // 子代理（agent tool）单次委派的 ReAct 迭代预算。默认 6 与后端
  // ``OrchSettings.max_subagent_iterations`` 默认对齐；用户可在此调整。
  maxSubagentIterations: number; // 6
  worktreeIsolation: boolean; // false
  // RD16 (round26): scratch 根目录名（相对 data 目录），dispatcher 与
  // orchestration_router 的子任务 scratch 目录均落在其下。
  scratchRoot: string; // 'orch_scratch'
  // live-events P1 (2026-09-06): 新 run 子代理审批模式默认值。
  // "ask" = 风险工具逐次审批（子代理审批请求转发前端弹窗）;
  // "auto" = 非危险工具自动批准（破坏性/可疑命令/工作区越界仍转人工）。
  // 与后端 ``OrchSettings.subagent_approval_mode`` camelCase 对齐。
  subagentApprovalMode: 'ask' | 'auto';
  // BU4 (round11/14): run 级 token 预算（该 run 首次派发起，本 session 累计
  // total_tokens 上限）。0 = 关闭。超限后剩余任务收口、后续派发被拒。
  runTokenBudget: number; // 0
  // BU11 (round21): run 级墙钟上限（分钟）。0 = 关闭。与 token 预算互补——
  // 管住"每个任务都正常但整体跑飞"的失控形态。
  runWallClockLimitMinutes: number; // 0
  // O2 (round8): 单个子任务 wall-clock 超时（秒）。0 = 关闭。超时任务强制
  // 终止置 failed（error 前缀 task_timeout:），下游依赖级联收口。
  subagentTaskTimeoutS: number; // 900
  // RD14 (round22): retry_of 重派链上限——同一任务被连续重派超过 N 次后
  // 拒绝再次重派，防失败计划 rerun 无限循环。
  maxRetryOfChains: number; // 10
  // 单 run 工具调用总数守卫（串行路径 + 并行批次累计）。
  // 与后端 ``OrchSettings.max_tool_calls_per_run`` camelCase 对齐。
  // 默认 100；0 回落默认值（当前为 100，不视为"不限"）。
  maxToolCallsPerRun: number; // 100
  // Primary agent 迭代次数上限（2026-10-20 新增）。
  // 与后端 ``OrchSettings.max_iterations`` camelCase 对齐。
  // 默认 25；0 回落 profile 默认值。
  maxIterations: number; // 25
  // 2026-11-01: 动态迭代预算（与后端 OrchSettings camelCase 对齐）。
  // 关闭后回到固定 maxIterations 行为。
  dynamicBudgetEnabled: boolean; // true
  // 2026-11-04: 预算模式显式开关（auto | fixed），取代旧版
  // 「maxIterations == 25」哨兵。可选且刻意不进 DEFAULT_ORCH_SETTINGS：
  // 缺失表示升级前写入的老设置，由 dynamicBudgetEnabled 推导
  // （true → auto / false → fixed），后端 load_orch_settings 同款迁移。
  budgetMode?: 'auto' | 'fixed'; // 'auto'
  // 各档初始预算；到软预算后由进度审计决定自动延长或停止。
  budgetSimple: number; // 20
  budgetMedium: number; // 80
  budgetComplex: number; // 200
  budgetLong: number; // 400
  budgetHardCap: number; // 1000
  budgetMaxExtensions: number; // 3（0 = 不自动延长）
  // Round 1 (2026-09-19) 计划前置: multi 拆解前的澄清+侦察总开关（默认开）。
  // 与后端 OrchSettings.plan_preflight_enabled camelCase 对齐。
  planPreflightEnabled: boolean; // true
  // Round 1: 侦察先行单独开关（澄清不受它控制；总闸关闭时两者皆停）。
  planScoutEnabled: boolean; // true
  // M3.3: 允许 Planner 为复杂任务拆出子任务层级（parent_task_id）。
  allowDeepDecomposition: boolean; // false
  // 2026-10-27: 侦察子代理 ReAct 迭代预算（立即生效，透传 run_loop）。
  // 与后端 ``OrchSettings.max_scout_iterations`` camelCase 对齐；默认 4
  // 与 plan_preflight.SCOUT_MAX_ITERATIONS 一致。
  maxScoutIterations: number; // 4
  // 2026-10-27: Planner 迭代预算 —— 预配置。Planner 当前为单次拆解，
  // 阶段 2.1 接入 ReAct 工具循环后消费。与后端
  // ``OrchSettings.max_planner_iterations`` camelCase 对齐。
  maxPlannerIterations: number; // 8
  // 2026-10-28: ask_user_question 工具的可配置限制。
  // 连续未应答提问上限 —— 超过后 agent 停止提问直接推进任务。与后端
  // ``OrchSettings.max_consecutive_unanswered_questions`` camelCase 对齐。
  maxConsecutiveUnansweredQuestions: number; // 3
  // 每次提问的最小选项数。与后端
  // ``OrchSettings.min_options_per_question`` camelCase 对齐。
  minOptionsPerQuestion: number; // 2
  // 每次提问的最大选项数。必须 ≥ minOptionsPerQuestion。与后端
  // ``OrchSettings.max_options_per_question`` camelCase 对齐。
  maxOptionsPerQuestion: number; // 4
  // 系统提示中的澄清问题数引导（软限制）。与后端
  // ``OrchSettings.max_clarify_questions_in_prompt`` camelCase 对齐。
  maxClarifyQuestionsInPrompt: number; // 2
  // 计划前置澄清步骤每轮最多提问数。与后端
  // ``OrchSettings.max_clarify_questions_per_round`` camelCase 对齐。
  maxClarifyQuestionsPerRound: number; // 3
}

/**
 * 智能模型路由模式 (Task 9, 2026-10-28).
 * - ``manual``: 用户手动选模型（现状行为，默认值）。
 * - ``auto``: 后端按 ``task_type`` 在同端点上挑模型；前端不写会话覆盖。
 */
export interface RoutingSettings {
  mode: 'auto' | 'manual';
}

/**
 * 端点故障转移配置 (2026-11-26)。
 * 默认关闭；开启后当前端点失败会自动切到下一个 priority 端点。
 * 与后端 LEGAL_FAILOVER_KEYS / endpoint_health.load_failover_config 对齐。
 */
export interface FailoverSettings {
  enabled: boolean;
  /** 失败端点后台探测间隔（毫秒），默认 5 分钟，最小 30000。 */
  probeIntervalMs: number;
  /** 失败端点冷却期（毫秒），默认 60 秒，最小 5000。 */
  cooldownMs: number;
  /** 连续失败判定 failed 的阈值，默认 2，范围 1–10。 */
  consecutiveFailThreshold: number;
}

export const DEFAULT_FAILOVER_SETTINGS: FailoverSettings = {
  enabled: false,
  probeIntervalMs: 300_000,
  cooldownMs: 60_000,
  consecutiveFailThreshold: 2,
};

/** All application settings */
export interface AppSettings {
  // General
  streaming: boolean;
  autoMemory: boolean;
  confirmDelete: boolean;

  // Endpoint & Model
  endpoints: EndpointConfig[];
  modelSelections: ModelSelections;
  maxContext: number;
  // Task 5 (2026-09-15): auto context window from catalog resolution.
  // false = use maxContext as manual fixed value; true = resolve from catalog.
  autoContext: boolean;
  // 2026-10-28: 单次回答最大生成 token 数（输出长度上限）。
  // 与后端 SettingsPayload.maxOutputTokens 对齐；优先级：
  // 智能体 profile.model_config.max_tokens > 本值 > 4096 默认。
  maxOutputTokens: number;
  temperature: number;

  // Task 1 (2026-08-23): IANA 时区 — 用户报告时区与本地不一致时排查用.
  // 默认 = 系统探测时区 (见 detectSystemTimezone), 后端 zoneinfo 校验,
  // 非法值 → 422.
  timezone: string;

  // 日志时区 (2026-09-17): 控制日志时间戳使用的时区.
  // 'UTC' = 使用 UTC 时间 (默认, 历史行为)
  // 'local' = 使用系统本地时区
  // IANA 时区字符串 = 使用指定时区 (如 'Asia/Shanghai')
  logTimezone: string;

  // Wiki
  wiki: WikiSettings;

  // Wave 3 P2-9
  orch: OrchSettings;

  // 2026-10-13: LLM 自动重试参数（与后端 SettingsPayload.llmRetry* 对齐）。
  // 2026-11-03: 默认值/取值域统一到后端 RETRY_DEFAULTS / RETRY_RANGES
  // （backend/core/retry_defaults.py）；maxAttempts 最小 1，0 不再合法。
  llmRetryMaxAttempts: number; // 5（含首次尝试）
  llmRetryBaseDelayS: number; // 2.0 (秒)
  llmRetryMaxDelayS: number; // 60.0 (秒)
  // 2026-10-30: 自动重试总时长预算（秒）。0 = 不限。
  // 从首次尝试起算，退避前累计耗时超过预算即停止（后端 resolve_retry_settings() 读取）。
  llmRetryTotalBudgetS: number; // 300
  // 2026-12-22: 额外可重试 HTTP 状态码（默认 [403]）。除内置可重试类型
  // （429/5xx/超时/网络）外，命中这些状态码的通用 UNKNOWN 错误也自动重试。
  llmRetryStatusCodes: number[]; // [403]

  // 2026-10-22: 整轮任务 wall-clock 上限（秒）。0 = 不限。
  // 与后端 SettingsPayload.llmTotalTimeoutS 对齐；后端函数式读取，改后立即生效。
  llmTotalTimeoutS: number; // 1800

  // 2026-10-28: LLM 代理上游超时（秒）。后端 llm_proxy_routes._proxy_timeout_seconds()
  // 函数式读取，改后下一次上游请求即生效。范围 5–1800，见 config_tool 校验。
  llmProxyTimeoutS: number; // 60

  // Task 9 (2026-10-28) 智能路由模式。缺省 = manual（保持现有行为不变）。
  routing: RoutingSettings;

  // 2026-11-26: 端点优先级故障转移配置（默认关闭）。
  failover: FailoverSettings;

  // 2026-10-27: 会话标题生成专用模型 id（顶层扁平键，与 chatModel 同风格）。
  // 留空表示回退到聊天模型；后端 title_model_factory.load_title_llm_config 读取。
  titleModelId: string;

  // 演示模式开关 (2026-08-27): 启用后 Electron main 进程跳过 Python 后端
  // spawn, 前端可走 /demo 路由录屏. 关闭时回到正常 LLM 调用路径.
  demoMode: boolean;

  // Internal
  version: string;
}

export const DEFAULT_ENDPOINT: EndpointConfig = {
  id: '',
  name: '',
  baseUrl: '',
  apiKey: '',
  // Task 1 (2026-08-23): 协议默认 'openai-compatible', 与后端 _migrate_default_protocol 对齐.
  protocol: 'openai-compatible',
  modelId: '',
  localModelPath: '',
  discoveredModels: [],
  lastDiscoveredAt: null,
  reasoningEffort: null,
  thinkingBudget: null,
};

const DEFAULT_MODEL_SELECTION: ModelSelection = {
  endpointId: null,
  modelId: null,
};

const DEFAULT_MODEL_SELECTIONS: ModelSelections = {
  chatModel: { ...DEFAULT_MODEL_SELECTION },
  visionModel: { ...DEFAULT_MODEL_SELECTION },
  embeddingModel: { ...DEFAULT_MODEL_SELECTION },
  ttsModel: { ...DEFAULT_MODEL_SELECTION },
  asrModel: { ...DEFAULT_MODEL_SELECTION },
  imageGenModel: { ...DEFAULT_MODEL_SELECTION },
};

/** Sensible defaults for all settings */
export const DEFAULT_ORCH_SETTINGS: OrchSettings = {
  maxConcurrentSubagents: 4,
  maxTotalSubagentsPerRun: 24,
  maxAggregateChars: 120 * 1024,
  maxSubagentResultChars: 50 * 1024,
  maxRetries: 2,
  maxLaneIterations: 8,
  maxSubagentIterations: 6,
  worktreeIsolation: false,
  scratchRoot: 'orch_scratch',
  subagentApprovalMode: 'ask',
  runTokenBudget: 0,
  runWallClockLimitMinutes: 0,
  subagentTaskTimeoutS: 900,
  maxRetryOfChains: 10,
  maxToolCallsPerRun: 100,
  maxIterations: 25, // 2026-10-20: primary agent 迭代次数上限
  dynamicBudgetEnabled: true,
  budgetSimple: 20,
  budgetMedium: 80,
  budgetComplex: 200,
  budgetLong: 400,
  budgetHardCap: 1000,
  budgetMaxExtensions: 3,
  planPreflightEnabled: true,
  planScoutEnabled: true,
  allowDeepDecomposition: false,
  maxScoutIterations: 4, // 2026-10-27: 侦察 ReAct 预算（立即生效）
  maxPlannerIterations: 8, // 2026-10-27: Planner ReAct 预算（预配置）
  // 2026-10-28: ask_user_question 工具的可配置限制
  maxConsecutiveUnansweredQuestions: 3,
  minOptionsPerQuestion: 2,
  maxOptionsPerQuestion: 4,
  maxClarifyQuestionsInPrompt: 2,
  maxClarifyQuestionsPerRound: 3,
};

/** 系统 IANA 时区探测；不可用 / 返回空时回退 'Asia/Shanghai'（历史默认）。 */
export function detectSystemTimezone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'Asia/Shanghai';
  } catch {
    return 'Asia/Shanghai';
  }
}

/** Sensible defaults for all settings */
export const DEFAULT_SETTINGS: AppSettings = {
  // General
  streaming: true,
  autoMemory: true,
  confirmDelete: true,

  // Endpoint & Model
  endpoints: [],
  modelSelections: DEFAULT_MODEL_SELECTIONS,
  maxContext: 4096,
  // 默认走 catalog 自动解析上下文窗口（后端 modelWindows 默认口径一致）;
  // 只有 autoContext=false 时 maxContext 才作为固定上限生效。
  autoContext: true,
  // 2026-10-28: 默认 4096，与后端 LLMConfig.max_tokens 默认值一致；
  // 用户可在 设置 → 模型 调大（512–32768）。
  maxOutputTokens: 4096,
  temperature: 0.7,

  // Task 1 (2026-08-23): 时区默认 = 系统 IANA 时区（浏览器探测）, 探测失败
  // 回退 'Asia/Shanghai' — 后端 canonicalizer 的 DEFAULT_TIMEZONE 仅作后端
  // 侧兜底, 前端优先给真实本地值。后端 zoneinfo 校验; 非法值 → 422.
  timezone: detectSystemTimezone(),

  // 日志时区默认 'UTC' — 保持历史行为. 用户可在设置页切换为 'local' 或 IANA 时区.
  logTimezone: 'UTC',

  // Wiki
  wiki: {
    useFolderPicker: true,
  },

  // Wave 3 P2-9
  orch: DEFAULT_ORCH_SETTINGS,

  // 2026-10-13: LLM 自动重试默认值（2026-11-03 与后端 RETRY_DEFAULTS 对齐）。
  llmRetryMaxAttempts: 5,
  llmRetryBaseDelayS: 2.0,
  llmRetryMaxDelayS: 60.0,
  // 2026-10-30: 自动重试总时长预算默认 300s（与后端 RETRY_DEFAULTS 对齐）。
  llmRetryTotalBudgetS: 300,
  // 2026-12-22: 额外可重试状态码默认 [403]（与后端 DEFAULT_RETRY_STATUS_CODES 对齐）。
  llmRetryStatusCodes: [403],

  // 2026-10-22: 整轮任务 wall-clock 默认上限（秒）= 2 × subagentTaskTimeoutS 默认 900s。
  llmTotalTimeoutS: 1800,

  // 2026-10-28: LLM 代理上游超时默认 60s（保持历史行为，与后端
  // PROXY_TIMEOUT_SECONDS 一致）。
  llmProxyTimeoutS: 60,

  // Task 9 (2026-10-28) 智能路由模式。默认 manual（保持与引入前行为一致）。
  routing: { mode: 'manual' },

  // 2026-11-26: 端点故障转移默认关闭（单端点用户行为完全不变）。
  failover: DEFAULT_FAILOVER_SETTINGS,

  // 2026-10-27: 会话标题专用模型默认留空 —— 回退到聊天模型。
  titleModelId: '',

  // 演示模式: 默认关闭. 开启后 main 进程跳过 Python 后端启动.
  demoMode: false,

  // Internal
  version: SETTINGS_VERSION,
};

// 2026-11-03: LLM 重试参数取值域（与后端 RETRY_RANGES 对齐）。
// 单一真相源: BasicTab NumberInput 的 min/max 与后端写入侧校验都从此处派生,
// 合同测试 ``test_retry_defaults_contract.py`` 强制前端此常量与后端同步。
export const RETRY_LIMITS: {
  readonly [K in
    | 'llmRetryMaxAttempts'
    | 'llmRetryBaseDelayS'
    | 'llmRetryMaxDelayS'
    | 'llmRetryTotalBudgetS']: {
    readonly min: number;
    readonly max: number;
  };
} = {
  llmRetryMaxAttempts: { min: 1, max: 100 },
  llmRetryBaseDelayS: { min: 0, max: 600 },
  llmRetryMaxDelayS: { min: 1, max: 3600 },
  llmRetryTotalBudgetS: { min: 0, max: 86400 },
} as const;

// 2026-12-22: 「额外重试状态码」多选候选（与后端 RETRY_STATUS_CODES_RANGE 400–599 对齐；
// 401 认证失败不提供选项且后端永不重试）。
export const LLM_RETRY_STATUS_CODE_OPTIONS = [400, 403, 408, 409, 422] as const;

/**
 * Resolve the endpoint that backs a given model selection.
 * Returns undefined when the selection is empty or the endpoint was deleted.
 */
export function resolveEndpoint(
  selection: ModelSelection,
  endpoints: EndpointConfig[],
): EndpointConfig | undefined {
  if (!selection.endpointId) return undefined;
  return endpoints.find((ep) => ep.id === selection.endpointId);
}

/**
 * 演示模式 (2026-08-27): 演示用端点 + 模型选择注入.
 *
 * settingsStore.loadSettings 在演示标志激活 (window.electronAPI.demoMode,
 * main 进程经 argv 注入) 时调用本函数. 演示模式下 Python 后端不启动,
 * 也没有真实 LLM 端点, 但聊天页发送前置校验要求
 * ``resolveEndpoint(chatModel).baseUrl`` 与 ``chatModel.modelId`` 非空,
 * 否则录屏时对话流发不出去. 这里往内存 settings 注入一份仿真本地端点
 * (仅 settingsStore set, 不回写 localStorage), 关闭演示模式即恢复真实配置.
 *
 * 规则:
 * - 用户已配置端点 → 不覆盖
 * - 对应模型选择已有 modelId → 不覆盖
 * - 强制 demoMode: true (设置页开关显示与运行态一致)
 */
export const DEMO_ENDPOINT_ID = 'ep-demo-lmstudio';

export const DEMO_ENDPOINT_MODELS: DiscoveredModel[] = [
  {
    id: 'qwen2.5-14b-instruct',
    capabilities: ['chat', 'vision'],
    endpointId: DEMO_ENDPOINT_ID,
  },
  { id: 'bge-m3', capabilities: ['embedding'], endpointId: DEMO_ENDPOINT_ID },
];

function createDemoEndpoint(): EndpointConfig {
  return {
    id: DEMO_ENDPOINT_ID,
    name: 'LM Studio (本地)',
    baseUrl: 'http://127.0.0.1:1234/v1',
    apiKey: '',
    protocol: 'openai-compatible',
    modelId: 'qwen2.5-14b-instruct',
    localModelPath: '',
    discoveredModels: [...DEMO_ENDPOINT_MODELS],
    lastDiscoveredAt: Date.now() - 2 * 60 * 60 * 1000,
    reasoningEffort: null,
    thinkingBudget: null,
  };
}

function hasUsableEndpoint(endpoint: EndpointConfig | undefined): endpoint is EndpointConfig {
  return Boolean(endpoint?.id && endpoint.baseUrl);
}

function fillSelection(
  sel: ModelSelection,
  endpoints: EndpointConfig[],
  fallbackModelId: string,
): { selection: ModelSelection; endpoints: EndpointConfig[] } {
  const selectedEndpoint = endpoints.find((endpoint) => endpoint.id === sel.endpointId);
  if (sel.modelId && hasUsableEndpoint(selectedEndpoint)) {
    return { selection: sel, endpoints };
  }

  const matchingEndpoint = endpoints.find(
    (endpoint) =>
      hasUsableEndpoint(endpoint) &&
      (endpoint.discoveredModels ?? []).some((model) => model.id === fallbackModelId),
  );
  if (matchingEndpoint) {
    return {
      selection: { endpointId: matchingEndpoint.id, modelId: fallbackModelId },
      endpoints,
    };
  }

  const demoEndpoint =
    endpoints.find((endpoint) => endpoint.id === DEMO_ENDPOINT_ID) ?? createDemoEndpoint();
  return {
    selection: { endpointId: demoEndpoint.id, modelId: fallbackModelId },
    endpoints: endpoints.some((endpoint) => endpoint.id === DEMO_ENDPOINT_ID)
      ? endpoints
      : [...endpoints, demoEndpoint],
  };
}

export function withDemoSettingsDefaults(s: AppSettings): AppSettings {
  const chat = fillSelection(s.modelSelections.chatModel, s.endpoints, 'qwen2.5-14b-instruct');
  const vision = fillSelection(
    s.modelSelections.visionModel,
    chat.endpoints,
    'qwen2.5-14b-instruct',
  );
  const embedding = fillSelection(s.modelSelections.embeddingModel, vision.endpoints, 'bge-m3');
  return {
    ...s,
    demoMode: true,
    endpoints: embedding.endpoints,
    modelSelections: {
      chatModel: chat.selection,
      visionModel: vision.selection,
      embeddingModel: embedding.selection,
      ttsModel: s.modelSelections.ttsModel,
      asrModel: s.modelSelections.asrModel,
      imageGenModel: s.modelSelections.imageGenModel,
    },
  };
}

/* v8 ignore start */
export function formatSettingsAuditSummary(settings?: Partial<AppSettings>): string {
  const endpoints = settings?.endpoints?.length ?? 0;
  const demo = Boolean(settings?.demoMode);
  const version = settings?.version ?? SETTINGS_VERSION;
  return `v${version} · endpoints=${endpoints} · demo=${demo}`;
}

export function formatSettingsAuditJson(settings?: Partial<AppSettings>): string {
  return JSON.stringify({
    version: settings?.version ?? SETTINGS_VERSION,
    endpointCount: settings?.endpoints?.length ?? 0,
    demoMode: Boolean(settings?.demoMode),
    timezone: settings?.timezone ?? 'UTC',
  });
}
/* v8 ignore stop */

export function auditSettingTypesGovernance(
  state: {
    version?: string;
    storageKey?: string;
  } = {},
): {
  module: 'src/entities/setting/types.ts';
  phase: 'P155';
  version: string;
  storageKey: string;
  healthy: boolean;
} {
  const version =
    typeof state.version === 'string' && state.version.trim().length > 0
      ? state.version.trim()
      : SETTINGS_VERSION;
  const storageKey =
    typeof state.storageKey === 'string' && state.storageKey.trim().length > 0
      ? state.storageKey.trim()
      : SETTINGS_STORAGE_KEY;
  return {
    module: 'src/entities/setting/types.ts',
    phase: 'P155',
    version,
    storageKey,
    healthy: version === SETTINGS_VERSION && storageKey === SETTINGS_STORAGE_KEY,
  };
}
