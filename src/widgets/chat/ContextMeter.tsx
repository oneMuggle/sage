// src/widgets/chat/ContextMeter.tsx
//
// U17 上下文用量指示 (对标增强第四轮批次 B) + 分类明细弹层:
// 当前会话的模型上下文窗口占用率。数据源: GET /api/v1/usage/session/{id} 的
// last_prompt_tokens(上一轮请求 prompt = 当前上下文占用的最佳代理) +
// last_context_breakdown(该次请求 prompt 的分类构成, 后端估算并按实报校准) +
// last_model(经 catalog/用户设置解析出有效窗口)。
//
// 2026-11-25 (composer 状态条下沉): 改为**受控**组件 —— 取数收敛到
// hooks/useSessionUsage.ts(单次请求 + 流末刷新); 本组件只负责渲染,
// 并按新位置调整弹层方向(placement)与水平对齐(align)。

import { useEffect, useRef, useState } from 'react';

import type {
  CacheAttribution,
  CacheWarmObservation,
  CacheWaste,
  CompactionStats,
  ContextBreakdown,
  ContextBreakdownItem,
  ContextSource,
  SessionUsage,
} from '../../shared/api/usageApi';
import { useOptionalI18n } from '../../shared/lib/i18n';
import { resolvedContextWindow } from '../../shared/lib/modelWindows';

function formatTokens(total: number): string {
  if (total >= 1_000_000) return `${(total / 1_000_000).toFixed(1)}M`;
  if (total >= 1_000) return `${(total / 1_000).toFixed(1)}k`;
  return String(total);
}

/** 占用率 → 颜色档位: <70% 常态, 70-90% 注意, ≥90% 临近压缩/截断 */
function toneClass(pct: number): { bar: string; text: string } {
  if (pct >= 0.9) return { bar: 'bg-error', text: 'text-error' };
  if (pct >= 0.7) return { bar: 'bg-warning', text: 'text-warning' };
  return { bar: 'bg-accent', text: 'text-text-secondary' };
}

/** 明细类别的展示顺序 / 中文名 / 配色 (与后端 CATEGORY_ORDER 对齐) */
const CATEGORY_META: { key: string; label: string; color: string }[] = [
  { key: 'tools', label: '工具定义', color: 'bg-orange-500' },
  { key: 'system', label: '系统提示词', color: 'bg-sky-500' },
  { key: 'skills', label: '技能清单', color: 'bg-teal-500' },
  { key: 'dynamic_context', label: '动态上下文 (环境/记忆/附件)', color: 'bg-indigo-500' },
  { key: 'current_input', label: '当前输入', color: 'bg-pink-500' },
  { key: 'history_tool', label: '历史 · 工具结果', color: 'bg-amber-500' },
  { key: 'history_assistant', label: '历史 · 助手消息', color: 'bg-emerald-500' },
  { key: 'history_user', label: '历史 · 用户消息', color: 'bg-violet-500' },
];

/**
 * P4-T1：类别行——有条目明细（tool 名 / 技能名 + 估算 token）时可点击展开
 * top 条目，用于定位占用最大的工具/技能；无条目时保持纯展示行。
 */
function CategoryRow({
  catKey,
  label,
  color,
  tokens,
  shownTotal,
  items,
}: {
  catKey: string;
  label: string;
  color: string;
  tokens: number;
  shownTotal: number;
  items?: ContextBreakdownItem[];
}) {
  const [open, setOpen] = useState(false);
  const hasItems = Boolean(items && items.length > 0);
  const rowClass =
    'flex w-full items-center justify-between gap-2 py-0.5 text-ui-2xs text-text-secondary';
  const body = (
    <>
      <span className="flex items-center gap-1.5">
        <span className={`h-2 w-2 rounded-full ${color}`} />
        {label}
        {hasItems ? <span className="text-text-muted">{open ? '▾' : '▸'}</span> : null}
      </span>
      <span className="tabular-nums">
        {formatTokens(tokens)} · {Math.round((tokens / Math.max(1, shownTotal)) * 100)}%
      </span>
    </>
  );
  if (!hasItems) {
    return <span className={rowClass}>{body}</span>;
  }
  return (
    <span className="block">
      <button
        type="button"
        className={`${rowClass} text-left hover:text-text`}
        aria-expanded={open}
        data-testid={`context-meter-category-toggle-${catKey}`}
        onClick={() => setOpen((v) => !v)}
      >
        {body}
      </button>
      {open ? (
        <span
          className="mt-0.5 block pl-4 text-ui-2xs text-text-muted"
          data-testid={`context-meter-category-items-${catKey}`}
        >
          {items!.map((item, index) => (
            <span
              key={`${item.name}-${index}`}
              className="flex items-center justify-between gap-2 py-0.5"
              data-testid={`context-meter-category-item-${catKey}`}
            >
              <span className="truncate font-mono" title={item.name}>
                {item.name}
              </span>
              <span className="shrink-0 tabular-nums">{formatTokens(item.tokens)}</span>
            </span>
          ))}
          <span className="block py-0.5">
            条目为本地估算（随分类校准系数等比缩放），用于定位占用最大的工具/技能。
          </span>
        </span>
      ) : null}
    </span>
  );
}

interface ContextMeterProps {
  /** 用量快照（由 useSessionUsage 提供）；null 表示尚无数据。 */
  usage: SessionUsage | null;
  /** 弹层展开方向：top = 位于锚点上方（输入框下方场景），bottom = 位于锚点下方。 */
  placement?: 'top' | 'bottom';
  /** 弹层水平对齐：left = 左边缘对齐，right = 右边缘对齐（默认，锚点在右缘时用它避免溢出视口）。 */
  align?: 'left' | 'right';
}

export function ContextMeter({ usage, placement = 'top', align = 'right' }: ContextMeterProps) {
  const popoverPos = placement === 'bottom' ? 'top-full mt-2' : 'bottom-full mb-2';
  const popoverAnchor = align === 'left' ? 'left-0' : 'right-0';
  const [open, setOpen] = useState(false);
  const panelRef = useRef<HTMLSpanElement | null>(null);
  // 可选 i18n：单测直接渲染（无 Provider）时回退中文文案。
  const i18n = useOptionalI18n();
  const contextLabel = i18n?.t('chat.status.context') ?? '上下文占用';

  // 弹层外点/Escape 关闭
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent): void => {
      if (panelRef.current && !panelRef.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  if (!usage || usage.last_prompt_tokens == null) return null;

  // 窗口解析: catalog 值优先; 后端已按用户 autoContext/maxContext 计算。
  const windowTokens = resolvedContextWindow(usage.effective_context_window);
  const used = usage.last_prompt_tokens;
  const pct = windowTokens > 0 ? Math.min(1, used / windowTokens) : 0;
  const { bar, text } = toneClass(pct);
  const cached = usage.last_cached_tokens ?? 0;
  const breakdown: ContextBreakdown | null = usage.last_context_breakdown ?? null;
  const categories = breakdown?.categories ?? {};
  const categoryTotal = Object.values(categories).reduce((a, b) => a + (b || 0), 0);
  const shownTotal = categoryTotal > 0 ? categoryTotal : used;
  const remaining = Math.max(0, windowTokens - used);

  const title = [
    `上下文约 ${formatTokens(used)} / ${formatTokens(windowTokens)} tokens (${Math.round(pct * 100)}%)`,
    usage.last_model ? `模型: ${usage.last_model}` : null,
    cached > 0 ? `其中缓存命中 ${formatTokens(cached)}` : null,
    '点击展开各部分占用明细',
  ]
    .filter(Boolean)
    .join('\n');

  return (
    <span className="relative shrink-0" ref={panelRef}>
      <button
        type="button"
        className="flex items-center gap-1.5 text-ui-2xs text-text-secondary hover:text-text"
        title={title}
        aria-expanded={open}
        data-testid="context-meter"
        onClick={() => setOpen((v) => !v)}
      >
        <span className="relative h-1.5 w-16 overflow-hidden rounded-full bg-bg-muted">
          <span
            className={`absolute inset-y-0 left-0 rounded-full ${bar}`}
            style={{ width: `${Math.max(2, Math.round(pct * 100))}%` }}
          />
        </span>
        <span className={pct >= 0.9 ? text : undefined}>{Math.round(pct * 100)}%</span>
      </button>

      {open && (
        <span
          className={`absolute ${popoverAnchor} z-50 ${popoverPos} block w-80 rounded-lg border border-border bg-surface-overlay p-3 text-left shadow-xl sage-backdrop-sm`}
          data-testid="context-meter-popover"
        >
          <span className="mb-2 flex items-center justify-between gap-1.5">
            <span className="text-xs font-medium text-text">
              {contextLabel} {formatTokens(used)} / {formatTokens(windowTokens)} tokens（
              {Math.round(pct * 100)}%）
              {usage.last_model ? ` · ${usage.last_model}` : ''}
            </span>
            <span className="flex items-center gap-1 shrink-0"></span>
          </span>

          {/* 堆叠条: 各类别按占窗口宽度分色块, 剩余为轨道底色 */}
          <span
            className="mb-2 flex h-2 w-full overflow-hidden rounded-full bg-bg-muted"
            data-testid="context-meter-stacked-bar"
          >
            {CATEGORY_META.map(({ key, color }) => {
              const tokens = categories[key] ?? 0;
              if (tokens <= 0 || windowTokens <= 0) return null;
              return (
                <span
                  key={key}
                  className={color}
                  style={{ width: `${(tokens / windowTokens) * 100}%` }}
                  title={`${key}: ${formatTokens(tokens)}`}
                />
              );
            })}
          </span>

          {categoryTotal > 0 ? (
            <span className="block">
              {CATEGORY_META.map(({ key, label, color }) => {
                const tokens = categories[key] ?? 0;
                if (tokens <= 0) return null;
                return (
                  <CategoryRow
                    key={key}
                    catKey={key}
                    label={label}
                    color={color}
                    tokens={tokens}
                    shownTotal={shownTotal}
                    items={breakdown?.items?.[key]}
                  />
                );
              })}
              {remaining > 0 && (
                <span className="flex items-center justify-between gap-2 py-0.5 text-ui-2xs text-text-muted">
                  <span className="flex items-center gap-1.5">
                    <span className="h-2 w-2 rounded-full bg-bg-muted ring-1 ring-border" />
                    剩余空间
                  </span>
                  <span className="tabular-nums">
                    {formatTokens(remaining)} ·{' '}
                    {Math.round((remaining / Math.max(1, windowTokens)) * 100)}%
                  </span>
                </span>
              )}
              <span className="mt-1.5 block border-t border-border pt-1.5 text-ui-2xs text-text-muted">
                {breakdown?.calibrated
                  ? '按上一轮请求 provider 实报 prompt 等比校准的分类估算'
                  : '本地估算口径（未获 provider 实报校准），仅示意占比'}
                {cached > 0 ? ` · 缓存命中 ${formatTokens(cached)}` : ''}
              </span>
            </span>
          ) : (
            <span className="block text-ui-2xs text-text-muted">
              暂无分类明细（该请求记录早于明细分桶上线，或明细采集失败）。
            </span>
          )}
          <CompactionStatsBlock
            stats={usage.compaction_stats ?? null}
            attribution={usage.cache_attribution ?? null}
            warmObservation={usage.cache_warm_observation ?? null}
            cacheWaste={usage.cache_waste ?? null}
          />
          <ContextSourceList sources={breakdown?.sources} />
        </span>
      )}
    </span>
  );
}

/** UX-IA Round 2：本轮注入上下文来源（对标 Claude 的 context 可视化）。 */
const SOURCE_LABELS: Record<string, string> = {
  base_system: '基础系统提示词',
  sage_md: '项目指令 (SAGE.md)',
  project_overview: '项目概览',
  project_constraints: '项目约束',
  project_materials: '项目资料',
  skills: '技能清单',
  skill_notice: '技能可用性公告',
  instructions_notice: '项目指令更新',
  skills_activated: '自动激活的技能',
  memory: '记忆召回',
  attachments: '附件 / 引用文档',
  environment: '环境信息',
  other_dynamic: '其他动态上下文',
};

/**
 * 批次 C · 单来源明细：已注入（items）/ 已截断（trimmed）/ 被排除（excluded）/
 * 未核验（统一声明）。没有单条标识的来源明确说明不可逐条追溯，不虚构跳转。
 */
function ContextSourceRow({ source }: { source: ContextSource }) {
  const [open, setOpen] = useState(false);
  const label = SOURCE_LABELS[source.key] ?? source.key;
  const items = source.items ?? [];
  return (
    <span className="block" data-testid={`context-source-${source.key}`}>
      <button
        type="button"
        aria-expanded={open}
        data-testid={`context-meter-source-toggle-${source.key}`}
        className="flex w-full items-center justify-between gap-2 py-0.5 text-left text-ui-2xs text-text-secondary hover:text-text"
        onClick={() => setOpen((v) => !v)}
      >
        <span className="flex min-w-0 items-center gap-1.5">
          <span className="text-text-muted">{open ? '▾' : '▸'}</span>
          <span className="truncate">{label}</span>
          {source.excluded ? (
            <span
              className="shrink-0 rounded bg-warning/15 px-1 text-ui-2xs text-warning"
              data-testid={`context-source-excluded-${source.key}`}
              title="整条未进入本轮注入（超出该来源预算）"
            >
              排除 {source.excluded} 条
            </span>
          ) : null}
          {source.trimmed ? (
            <span
              className="shrink-0 rounded bg-warning/15 px-1 text-ui-2xs text-warning"
              data-testid={`context-source-trimmed-${source.key}`}
              title="因注入预算被截断的部分（保留了开头）"
            >
              已截断 {formatTokens(source.trimmed)}
            </span>
          ) : null}
        </span>
        <span className="shrink-0 tabular-nums">{formatTokens(source.tokens)}</span>
      </button>

      {open ? (
        <span
          className="mt-0.5 block pl-4 text-ui-2xs text-text-muted"
          data-testid={`context-meter-source-detail-${source.key}`}
        >
          {source.identifiable && items.length > 0 ? (
            <span className="block">
              {items.map((item) => (
                <span
                  key={item.id}
                  className="flex items-center justify-between gap-2 py-0.5"
                  data-testid={`context-meter-source-item-${source.key}`}
                >
                  <span className="truncate font-mono" title={item.label}>
                    {item.label}
                  </span>
                  {item.truncated ? (
                    <span className="shrink-0 rounded bg-warning/15 px-1 text-warning">已截断</span>
                  ) : null}
                </span>
              ))}
              {source.omitted_items ? (
                <span className="block py-0.5">
                  另有 {source.omitted_items} 条未列出（超过展示上限）
                </span>
              ) : null}
              <span className="block py-0.5">
                以上为注入内容中真实记录的标识；没有可用跳转入口时不提供跳转。
              </span>
            </span>
          ) : (
            <span className="block py-0.5">
              该来源未在注入内容中携带单条标识，无法逐条追溯（不虚构来源）。
            </span>
          )}
        </span>
      ) : null}
    </span>
  );
}

export function ContextSourceList({ sources }: { sources?: ContextSource[] | null }) {
  if (!sources || sources.length === 0) return null;
  const trimmedTotal = sources.reduce((a, s) => a + (s.trimmed ?? 0), 0);
  return (
    <span className="mt-2 block border-t border-border pt-2" data-testid="context-meter-sources">
      <span className="mb-1 flex items-center justify-between gap-1.5">
        <span className="text-ui-2xs font-medium text-text">
          上一轮请求的来源分类（非内容验真）
        </span>
        <span className="flex items-center gap-1 shrink-0"></span>
      </span>
      {trimmedTotal > 0 && (
        <span
          className="mb-1 block text-ui-2xs text-warning"
          data-testid="context-meter-trimmed-notice"
        >
          注入内容超出预算（窗口的 35%），已截掉约 {formatTokens(trimmedTotal)} tokens 低优先级内容
        </span>
      )}
      <span className="block text-ui-sm text-text-secondary mb-2">
        此清单是已记录的来源类别与预算统计，不是发送前预览，也不证明每条事实或引用已核验。单条文件/记忆标识未采集时不虚构跳转。
      </span>
      {sources.map((s) => (
        <ContextSourceRow key={s.key} source={s} />
      ))}
    </span>
  );
}
/** P0：压缩历史与缓存破坏归因（content-free，有数据才显示）。 */
const CACHE_BREAK_REASON_LABELS: Record<string, string> = {
  compaction: '压缩后重写前缀',
  ttl_expired: '缓存过期',
  history_rewrite: '历史被改写',
  prefix_drift: '前缀变化',
  unknown: '原因未知',
};

/** P4-T2：缓存浪费原因标签（与后端 cache_waste_ledger.REASON_KEYS 对齐） */
const CACHE_WASTE_REASON_LABELS: Record<string, string> = {
  route_changed: '路由切换',
  ttl_expired: '缓存过期',
  history_rewrite: '历史改写',
  unknown: '其他',
};

function CompactionStatsBlock({
  stats,
  attribution,
  warmObservation,
  cacheWaste,
}: {
  stats?: CompactionStats | null;
  attribution?: CacheAttribution | null;
  warmObservation?: CacheWarmObservation | null;
  cacheWaste?: CacheWaste | null;
}) {
  const hasStats = Boolean(stats && stats.total_events > 0);
  const breakReason = attribution?.kind === 'break' ? (attribution.reason ?? 'unknown') : null;
  const routeChanged = attribution?.kind === 'route_changed';
  const hasWarm = Boolean(warmObservation) && (warmObservation?.ttl_expired_count ?? 0) > 0;
  const hasWaste = Boolean(cacheWaste && cacheWaste.miss_count > 0);
  if (!hasStats && !breakReason && !hasWarm && !routeChanged && !hasWaste) return null;
  const wasteReasonText = hasWaste
    ? Object.entries(cacheWaste?.by_reason ?? {})
        .filter(([, stat]) => (stat?.count ?? 0) > 0)
        .map(([reason, stat]) => `${CACHE_WASTE_REASON_LABELS[reason] ?? reason} ×${stat.count}`)
        .join('、')
    : '';
  const failureEntries = stats
    ? Object.entries(stats.failure_classes ?? {}).filter(([, count]) => count > 0)
    : [];
  return (
    <span
      className="mt-2 block border-t border-border pt-2"
      data-testid="context-meter-compaction-stats"
    >
      {hasStats && stats ? (
        <>
          <span className="mb-1 block text-ui-2xs font-medium text-text">压缩历史（本会话）</span>
          <span
            className="block text-ui-2xs text-text-secondary"
            data-testid="context-meter-compaction-summary"
          >
            {stats.total_events} 次 · 成功率 {Math.round((stats.success_rate ?? 0) * 100)}%
            {stats.avg_duration_ms > 0 ? ` · 平均耗时 ${stats.avg_duration_ms} ms` : ''}
            {stats.avg_tokens_saved > 0
              ? ` · 平均节省 ${formatTokens(stats.avg_tokens_saved)} tokens`
              : ''}
          </span>
          {failureEntries.length > 0 ? (
            <span className="mt-0.5 block text-ui-2xs text-warning">
              失败分类：
              {failureEntries.map(([name, count]) => `${name} ×${count}`).join('、')}
            </span>
          ) : null}
        </>
      ) : null}
      {breakReason ? (
        <span
          className="mt-1 block text-ui-2xs text-warning"
          data-testid="context-meter-cache-break"
        >
          最近一次缓存未命中：{CACHE_BREAK_REASON_LABELS[breakReason] ?? breakReason}
        </span>
      ) : null}
      {routeChanged ? (
        <span
          className="mt-1 block text-ui-2xs text-text-secondary"
          data-testid="context-meter-route-changed"
        >
          缓存上下文已重置：端点或模型切换
        </span>
      ) : null}
      {hasWarm && warmObservation ? (
        <span
          className="mt-1 block text-ui-2xs text-text-secondary"
          data-testid="context-meter-warm-observation"
        >
          缓存过期机会 {warmObservation.ttl_expired_count} 次
          {warmObservation.near_expiry_count > 0
            ? `（近到期 ${warmObservation.near_expiry_count} 次）`
            : ''}
          ，约 {formatTokens(warmObservation.missed_tokens)} tokens 可省
        </span>
      ) : null}
      {hasWaste && cacheWaste ? (
        <span
          className="mt-1 block text-ui-2xs text-warning"
          data-testid="context-meter-cache-waste"
        >
          缓存浪费（本会话）{cacheWaste.miss_count} 次 · {formatTokens(cacheWaste.missed_tokens)}{' '}
          tokens
          {cacheWaste.missed_cost_usd > 0 ? ` · 约 $${cacheWaste.missed_cost_usd.toFixed(4)}` : ''}
          {wasteReasonText ? `（${wasteReasonText}）` : ''}
        </span>
      ) : null}
    </span>
  );
}

// eslint-disable-next-line react-refresh/only-export-components
export function auditContextMeterGovernance(): string {
  return JSON.stringify({
    module: 'context-meter',
    phase: 'P186',
    audited: true,
  });
}
