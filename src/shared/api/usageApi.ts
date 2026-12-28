/**
 * Usage/cost API client (M6 生态扩展)。
 *
 * 后端: GET /api/v1/usage (backend/api/usage_routes.py), 内存态 tracker。
 * 字段保持后端 snake_case 线格式 (invoke 不做响应转换)。
 *
 * L8 PR-A (2026-09-09): 新增 cache_read_tokens / cache_creation_tokens
 * 拆分字段 + 派生 cache_hit_rate; sessionUsage 同样扩展。
 * L8 PR-B (2026-09-09): range 扩到 today|7d|30d|total; 新增 fetchUsageRequests。
 * L8 PR-C (2026-09-09): 新增 fetchUsageTrend 时序 + exportUsageCsv 导出。
 */
import { invoke } from './desktopInvoke';

export interface UsageBucket {
  requests: number;
  prompt_tokens: number;
  completion_tokens: number;
  /** L4: 历史合并字段 (read+creation 总和), 保留兼容 */
  cached_tokens: number;
  /** L8 PR-A: 从缓存读取的 token (成本极低) */
  cache_read_tokens: number;
  /** L8 PR-A: 创建缓存条目的 token (成本略高) */
  cache_creation_tokens: number;
  estimated_cost_usd: number | null;
  /** Task 5 (2026-09-15): 该桶中有已定价的请求数 (catalog 或 prefix pricing) */
  known_requests: number;
  /** Task 5 (2026-09-15): 该桶中成本未知的请求数 (无法估算) */
  unknown_requests: number;
}

export interface UsageModelBucket extends UsageBucket {
  model: string;
}

export interface UsageSummary {
  totals: UsageBucket;
  by_model: UsageModelBucket[];
  today: UsageBucket;
  /** L8 PR-A: cache_read / (prompt + cache_creation) 派生命中率 (0~1) */
  cache_hit_rate: number;
  /** L8 PR-A/PR-B: 当前面板时间范围 (today | 7d | 30d | total) */
  range: 'today' | '7d' | '30d' | 'total';
  /** Task 5 (2026-09-15): 该范围内已知成本的请求总数 */
  known_requests: number;
  /** Task 5 (2026-09-15): 该范围内未知成本的请求总数 */
  unknown_requests: number;
  /** Task 5 (2026-09-15): 同时存在已知与未知请求 → 前端可标"部分估算" */
  has_partial_estimates: boolean;
  /** Task 5 (2026-09-15): today 桶的已知成本请求数 (仅 range=today 有值) */
  known_requests_today: number;
  /** Task 5 (2026-09-15): today 桶的未知成本请求数 (仅 range=today 有值) */
  unknown_requests_today: number;
}

/** L8 PR-B (2026-09-09): 时间范围联合类型 */
export type UsageRange = 'today' | '7d' | '30d' | 'total';

export async function fetchUsageSummary(range?: UsageRange): Promise<UsageSummary> {
  return invoke<UsageSummary>('usage_summary', range ? { range } : undefined);
}

/** L8 PR-B (2026-09-09): 单次请求详情 (usage_events 行) */
export interface UsageRequestRow {
  id: string;
  session_id: string | null;
  model: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cached_tokens: number;
  cache_read_tokens: number;
  cache_creation_tokens: number;
  estimated_cost_usd: number | null;
  /** Task 5: true when estimated_cost_usd is known for this request */
  known_cost: boolean;
  /** Task 5: originating model catalog endpoint, if available */
  endpoint_id: string | null;
  /** Task 5: whether immutable catalog pricing was captured at request start */
  has_price_snapshot: boolean;
  created_at_ms: number;
  created_at_iso: string;
}

export interface UsageRequestsPage {
  items: UsageRequestRow[];
  total: number;
  limit: number;
  offset: number;
  error?: string;
}

export async function fetchUsageRequests(
  params: { limit?: number; offset?: number; sessionId?: string } = {},
): Promise<UsageRequestsPage> {
  return invoke<UsageRequestsPage>('usage_list_requests', params);
}

/** P0-B (2026-09-18): 单端点聚合行 (GET /api/v1/usage/by-endpoint) */
export interface UsageEndpointRow {
  endpoint_id: string | null;
  total_requests: number;
  total_tokens: number;
  today_requests: number;
  today_tokens: number;
  month_requests: number;
  month_tokens: number;
  /** 整月无已知成本时为 null (不折 0) */
  month_cost_usd: number | null;
}

export interface UsageByEndpoint {
  items: UsageEndpointRow[];
  day_start_utc: string;
  month_start_utc: string;
  error?: string;
}

export async function fetchUsageByEndpoint(): Promise<UsageByEndpoint> {
  return invoke<UsageByEndpoint>('usage_by_endpoint');
}

/** U14 (批次 C): 某会话的持久化用量聚合 (usage_events 表, 重启不丢) */
export interface SessionUsage {
  session_id: string;
  requests: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  estimated_cost_usd: number;
  /** L4: 累计缓存命中 token (历史字段, 兼容) */
  cached_tokens: number;
  /** L8 PR-A: 该会话累计 cache_read_tokens */
  cache_read_tokens: number;
  /** L8 PR-A: 该会话累计 cache_creation_tokens */
  cache_creation_tokens: number;
  /** L8 PR-A: 该会话命中率派生 (0~1) */
  cache_hit_rate: number;
  /** v34: 本会话全生命周期压缩遥测（content-free）；无事件时 total_events=0 */
  compaction_stats?: CompactionStats | null;
  /** P2: 最近两次主链路请求的 prompt cache 破坏归因（content-free） */
  cache_attribution?: CacheAttribution | null;
  /** P2-E: TTL 过期机会观测（cache warmer 决策输入，content-free） */
  cache_warm_observation?: CacheWarmObservation | null;
  /** P4-T2: 会话级缓存浪费账本（pi cache-stats 口径，content-free） */
  cache_waste?: CacheWaste | null;
  // U17 (round4): 最近一次请求的模型与 prompt 用量——ContextMeter 数据源。
  // 上一轮 prompt_tokens 即当前上下文占用的最佳代理;无记录时为 null。
  last_model: string | null;
  last_prompt_tokens: number | null;
  last_cached_tokens: number | null;
  last_at_ms: number | null;
  // Task 5: catalog-resolved effective context window for ContextMeter
  effective_context_window: number | null;
  /** 上下文分类明细 (backend/chat/context_breakdown.py): 最近一次请求的
   *  prompt 构成估算 + provider 实报校准;旧记录/未采集时为 null。 */
  last_context_breakdown?: ContextBreakdown | null;
  /** 2026-10-28: 性能统计 - 平均响应时间（毫秒） */
  avg_latency_ms: number | null;
  /** 2026-10-28: 性能统计 - P95响应时间（毫秒） */
  p95_latency_ms: number | null;
  /** 2026-10-28: 性能统计 - 最大响应时间（毫秒） */
  max_latency_ms: number | null;
  /** 2026-10-28: 性能统计 - 按模型分组的平均响应时间 */
  latency_by_model?: ModelLatencyStat[];
}

/** 2026-10-28: 按模型分组的响应时间统计 */
export interface ModelLatencyStat {
  model: string;
  avg_latency_ms: number;
  count: number;
}

/** 一次请求的上下文分类明细快照 */
export interface ContextBreakdown {
  /** 类别 → token 数 (calibrated=true 时各类之和恰等于 prompt_tokens) */
  categories: Record<string, number>;
  /** 校准前的本地估算总和 */
  estimated_total: number;
  /** provider 实报 prompt_tokens;未回报时 null */
  prompt_tokens: number | null;
  /** 是否已按实报值等比校准 */
  calibrated: boolean;
  /**
   * UX-IA Round 2：本轮注入上下文的来源明细（按 system 消息中的块标记切分，
   * 与 categories 同口径校准）。旧记录无此字段。
   */
  sources?: ContextSource[];
  /**
   * P4-T1（ZCode context-composition items 风格）：类别内条目明细——
   * 工具名/技能名 + 估算 token（按类别降序、最多 20 条；校准后等比缩放）。
   * 旧记录无此字段。
   */
  items?: Record<string, ContextBreakdownItem[]>;
}

/** 类别内单条条目：只给名字和大小，不带正文 */
export interface ContextBreakdownItem {
  name: string;
  tokens: number;
}

export interface ContextSource {
  /** base_system | sage_md | project_overview | project_constraints | project_materials |
   *  skills | skill_notice | instructions_notice | skills_activated | memory | attachments | environment | other_dynamic */
  key: string;
  tokens: number;
  /** 该来源块出现的次数（base_system / other_dynamic 恒为 0） */
  count: number;
  /** 本轮因注入预算被截掉的 token（仅截断时出现；UX-IA R2-C） */
  trimmed?: number;
  /** 被预算整条排除的条数（目前只有项目资料会汇总；批次 C） */
  excluded?: number;
  /** 该来源是否在 payload 中携带可追溯的单条标识（批次 C） */
  identifiable?: boolean;
  /** 本轮实际注入的单条标识（资料 id / 技能名 / 附件 ref），上限 20 条 */
  items?: ContextSourceItem[];
  /** 超出上限未列出的条数 */
  omitted_items?: number;
}

/** 单条可追溯来源（批次 C）：只展示后端真实记录的标识，不提供跳转时不虚构 */
export interface ContextSourceItem {
  id: string;
  /** 展示用文案（可能含来源消息等附加信息） */
  label: string;
  /** 该条是否被单条预算截断 */
  truncated?: boolean;
}

/** v34: 压缩事件聚合统计（content-free，来自 compaction_events 表） */
export interface CompactionStats {
  /** 统计窗口天数；0 表示单会话全生命周期 */
  window_days: number;
  total_events: number;
  outcomes: Record<string, number>;
  kinds: Record<string, number>;
  triggers: Record<string, number>;
  /** committed / total（0~1） */
  success_rate: number;
  avg_tokens_before: number;
  avg_tokens_after: number;
  avg_tokens_saved: number;
  /** 平均节省占比（0~1） */
  avg_savings_ratio: number;
  avg_duration_ms: number;
  /** 失败异常类名 → 次数 */
  failure_classes: Record<string, number>;
}

/** P2: 最近两次主链路请求的 prompt cache 破坏归因（content-free） */
export interface CacheAttribution {
  kind: 'warm' | 'break' | 'small_prompt' | 'no_data' | 'unavailable' | 'route_changed';
  reason?: 'compaction' | 'ttl_expired' | 'history_rewrite' | 'prefix_drift' | 'unknown' | null;
  gap_seconds?: number;
  previous_cache_hit?: number;
  current_cache_hit?: number;
  /** P2-G：route_changed 时的前后路由（端点/模型切换即缓存域切换） */
  previous_model?: string | null;
  current_model?: string | null;
  previous_endpoint_id?: string | null;
  current_endpoint_id?: string | null;
}

/** P2-E: cache warmer 观测 —— TTL 过期导致的重编码机会（content-free） */
export interface CacheWarmObservation {
  ttl_seconds: number;
  near_expiry_margin_seconds: number;
  /** 最近观测窗口内的主链路请求数 */
  samples: number;
  /** 其中确证过缓存命中的请求数 */
  hit_evidence_samples: number;
  /** 上一请求命中、本轮因 TTL 过期未命中的次数 */
  ttl_expired_count: number;
  /** 其中间隔在近到期窗口内（一次 keep-alive 大概率可救）的次数 */
  near_expiry_count: number;
  /** 本可命中却被重编码的 token 合计 */
  missed_tokens: number;
  /** 近到期子集的 missed tokens */
  missed_tokens_near_expiry: number;
}

/** P4-T2: 会话级缓存浪费账本（backend/chat/cache_waste_ledger.py，content-free） */
export interface CacheWaste {
  /** 观测窗口内的主链路请求数 */
  samples: number;
  /** 计数在内的缓存 miss 次数（超过噪声地板 1024 tokens 的相邻对） */
  miss_count: number;
  /** 本应命中缓存却被按全价重新计费的 token 合计 */
  missed_tokens: number;
  /** 多花的美元估算（未知定价的模型不累加） */
  missed_cost_usd: number;
  /** 按原因分解：route_changed / ttl_expired / history_rewrite / unknown */
  by_reason: Record<string, CacheWasteReasonStat>;
  /** 最近 miss 明细（最多 10 条，时间升序） */
  misses: CacheWasteMissDetail[];
}

export interface CacheWasteReasonStat {
  count: number;
  missed_tokens: number;
}

export interface CacheWasteMissDetail {
  at_ms: number;
  missed_tokens: number;
  idle_seconds: number;
  reason: 'route_changed' | 'ttl_expired' | 'history_rewrite' | 'unknown';
  model_changed?: boolean;
  endpoint_changed?: boolean;
}

export async function fetchSessionUsage(sessionId: string): Promise<SessionUsage> {
  return invoke<SessionUsage>('usage_get_session', { sessionId });
}

/** L8 PR-C (2026-09-09): 趋势图时序点 (单桶聚合) */
export interface UsageTrendPoint {
  /** 桶起始本地 ISO8601 (带时区偏移), 形如 "2026-11-03T19:00:00+08:00" (hour)
   *  或 "2026-11-03T00:00:00+08:00" (day).
   *  时区跟随系统本地, 失败回退到 Asia/Shanghai (+08:00). */
  ts: string;
  requests: number;
  prompt_tokens: number;
  completion_tokens: number;
  cost_usd: number;
  cache_hit_rate: number;
  /** 2026-10-30: 总 token (后端 SUM(total_tokens); 旧数据/旧 mock 缺省时按输入+输出回退). */
  total_tokens?: number;
  /** 2026-10-30: 历史合并缓存字段 (read + creation). */
  cached_tokens?: number;
  /** 2026-10-30: 该时段从缓存读取的 token. */
  cache_read_tokens?: number;
  /** 2026-10-30: 该时段创建缓存条目的 token. */
  cache_creation_tokens?: number;
  /** 2026-10-30: 该时段已知定价请求数 (成本估算有效). */
  known_requests?: number;
  /** 2026-10-30: 该时段未知定价请求数 (tooltip 标记部分估算). */
  unknown_requests?: number;
}

export interface UsageTrend {
  range: UsageRange;
  /** today → hour; 7d/30d/total → day */
  bucket: 'hour' | 'day';
  series: UsageTrendPoint[];
  error?: string;
}

export async function fetchUsageTrend(
  params: { range?: UsageRange; sessionId?: string } = {},
): Promise<UsageTrend> {
  return invoke<UsageTrend>('usage_trend', params);
}

/** L8 PR-C (2026-09-09): 导出 CSV 字符串, 浏览器侧触发下载 */
export async function fetchUsageCsvExport(
  params: { range?: UsageRange; sessionId?: string } = {},
): Promise<string> {
  return invoke<string>('usage_export_csv', params);
}

export function auditUsageApiGovernance(
  state: {
    activeRange?: UsageRange | string;
    supportsCsvExport?: boolean;
  } = {},
): {
  module: 'src/shared/api/usageApi.ts';
  phase: 'P146';
  activeRange: UsageRange;
  supportsCsvExport: boolean;
  healthy: boolean;
} {
  const activeRange: UsageRange =
    state.activeRange === 'today' || state.activeRange === '30d' || state.activeRange === 'total'
      ? state.activeRange
      : '7d';
  const supportsCsvExport = state.supportsCsvExport !== false;
  return {
    module: 'src/shared/api/usageApi.ts',
    phase: 'P146',
    activeRange,
    supportsCsvExport,
    healthy: supportsCsvExport,
  };
}
