/**
 * `FactLedgerPanel` —— 事实账本侧面板（2026-12-04，M3）。
 *
 * 按 `status` 分组渲染（active / contested / superseded / retracted）；
 * `contested` 项以警告色高亮，`data-testid="fact-ledger-item-contested-${index}"`
 * 便于 E2E 断言；每项展示 `(subject, predicate) = value` + 来源 + 生效区间。
 *
 * 入口挂在 `FactReconBlock` 底部的"事实账本"按钮。Panel 以固定定位
 * overlay 形式浮在右侧，避免破坏聊天区布局流。
 */
import { AlertTriangle, Archive, CheckCircle2, Eye, Loader2, X } from 'lucide-react';
import { useEffect, useMemo, useState, type ComponentType } from 'react';

import { useFactLedgerStore } from '../../entities/orchestration/factLedgerStore';
import type { Fact, FactStatus } from '../../shared/api/factLedgerClient';

export interface FactLedgerPanelProps {
  scope?: string;
  onClose: () => void;
}

interface GroupedFacts {
  active: Fact[];
  contested: Fact[];
  superseded: Fact[];
  retracted: Fact[];
}

const FILTERS: ReadonlyArray<{ key: FactStatus | 'all'; label: string }> = [
  { key: 'all', label: '全部' },
  { key: 'active', label: '生效中' },
  { key: 'contested', label: '矛盾' },
  { key: 'superseded', label: '已取代' },
  { key: 'retracted', label: '已撤回' },
];

const STATUS_META: Record<
  FactStatus,
  { label: string; color: string; icon: ComponentType<{ className?: string }> }
> = {
  active: { label: '生效中', color: 'text-text-success', icon: CheckCircle2 },
  contested: { label: '矛盾', color: 'text-text-warning', icon: AlertTriangle },
  superseded: { label: '已取代', color: 'text-text-muted', icon: Archive },
  retracted: { label: '已撤回', color: 'text-text-muted', icon: Archive },
};

function groupByStatus(facts: readonly Fact[]): GroupedFacts {
  const groups: GroupedFacts = { active: [], contested: [], superseded: [], retracted: [] };
  for (const fact of facts) {
    const bucket = groups[fact.status as FactStatus];
    if (bucket) bucket.push(fact);
  }
  return groups;
}

function formatValidity(validFrom: number, validTo: number | null): string {
  if (!validFrom) {
    return validTo ? `失效 @ ${new Date(validTo).toLocaleString()}` : '';
  }
  const from = new Date(validFrom).toLocaleDateString();
  if (validTo) {
    const to = new Date(validTo).toLocaleDateString();
    return `${from} → ${to}`;
  }
  return `自 ${from}`;
}

function FactItem({ fact, index }: { fact: Fact; index: number }) {
  const meta = STATUS_META[fact.status as FactStatus];
  if (!meta) return null;
  const Icon = meta.icon;
  const isContested = fact.status === 'contested';
  const testId = isContested
    ? `fact-ledger-item-contested-${index}`
    : `fact-ledger-item-${fact.fact_id}`;

  return (
    <li
      data-testid={testId}
      data-fact-status={fact.status}
      className={`flex items-start gap-2 px-2 py-1.5 rounded-radius-sm ${
        isContested ? 'bg-bg-warning/40 border border-border-warning' : 'hover:bg-bg-hover'
      }`}
    >
      <Icon className={`w-3.5 h-3.5 shrink-0 mt-0.5 ${meta.color}`} aria-hidden="true" />
      <div className="min-w-0 flex-1">
        <div className="text-ui-sm text-text break-words">
          <span className="font-medium">{fact.subject}</span>
          <span className="text-text-muted"> · {fact.predicate} = </span>
          <span>{fact.value}</span>
        </div>
        <div className="mt-0.5 flex flex-wrap gap-x-3 gap-y-0.5 text-ui-2xs text-text-muted">
          {fact.source && <span>来源：{fact.source}</span>}
          <span>置信度 {fact.confidence.toFixed(2)}</span>
          {Boolean(fact.valid_from || fact.valid_to) && (
            <span>{formatValidity(fact.valid_from, fact.valid_to)}</span>
          )}
          {fact.superseded_by && <span>→ {fact.superseded_by}</span>}
        </div>
      </div>
    </li>
  );
}

function FactGroup({ title, facts }: { title: string; facts: Fact[] }) {
  if (facts.length === 0) return null;
  return (
    <div className="space-y-1">
      <div className="px-2 text-ui-2xs font-medium text-text-muted uppercase tracking-wide">
        {title}（{facts.length}）
      </div>
      <ul className="space-y-1">
        {facts.map((fact, index) => (
          <FactItem key={fact.fact_id} fact={fact} index={index} />
        ))}
      </ul>
    </div>
  );
}

export function FactLedgerPanel({ scope, onClose }: FactLedgerPanelProps) {
  const facts = useFactLedgerStore((s) => s.facts);
  const loading = useFactLedgerStore((s) => s.loading);
  const error = useFactLedgerStore((s) => s.error);
  const stats = useFactLedgerStore((s) => s.stats);
  const load = useFactLedgerStore((s) => s.load);
  const loadStats = useFactLedgerStore((s) => s.loadStats);

  const [filter, setFilter] = useState<FactStatus | 'all'>('all');

  useEffect(() => {
    void load(scope ? { scope, limit: 200 } : { limit: 200 });
    void loadStats(scope);
  }, [scope, load, loadStats]);

  const filtered = useMemo(() => {
    if (filter === 'all') return facts;
    return facts.filter((f) => f.status === filter);
  }, [facts, filter]);

  const grouped = useMemo(() => groupByStatus(filtered), [filtered]);

  return (
    <div
      data-testid="fact-ledger-panel"
      className="fixed inset-y-0 right-0 w-96 max-w-full flex flex-col bg-bg-subtle border-l border-border shadow-lg z-40"
      role="dialog"
      aria-label="事实账本"
    >
      <div className="flex items-center justify-between px-3 py-2 border-b border-border">
        <div className="flex items-center gap-2 min-w-0">
          <Eye className="w-4 h-4 text-text-muted shrink-0" aria-hidden="true" />
          <h3 className="text-ui-sm font-medium">事实账本</h3>
          {scope && <span className="text-ui-2xs text-text-muted truncate">· {scope}</span>}
        </div>
        <button
          type="button"
          data-testid="fact-ledger-close"
          aria-label="关闭账本"
          onClick={onClose}
          className="p-1 rounded hover:bg-bg-hover text-text-muted hover:text-text"
        >
          <X className="w-4 h-4" />
        </button>
      </div>

      {stats && (
        <div
          data-testid="fact-ledger-stats"
          className="flex items-center gap-3 px-3 py-1.5 text-ui-2xs text-text-muted border-b border-border"
        >
          <span>共 {stats.total}</span>
          <span>生效 {stats.active}</span>
          {stats.contested > 0 && <span className="text-text-warning">矛盾 {stats.contested}</span>}
          <span>取代 {stats.superseded}</span>
          <span>撤回 {stats.retracted}</span>
        </div>
      )}

      <div className="flex items-center gap-1 px-3 py-1.5 border-b border-border">
        {FILTERS.map(({ key, label }) => (
          <button
            key={key}
            type="button"
            data-testid={`fact-ledger-filter-${key}`}
            data-active={filter === key}
            onClick={() => setFilter(key)}
            className={`px-2 py-0.5 rounded text-ui-2xs ${
              filter === key ? 'bg-bg-hover text-text' : 'text-text-muted hover:bg-bg-hover'
            }`}
          >
            {label}
          </button>
        ))}
      </div>

      <div className="flex-1 overflow-y-auto px-2 py-2">
        {loading && (
          <div
            data-testid="fact-ledger-loading"
            className="flex items-center gap-2 p-4 text-text-muted"
          >
            <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
            <span className="text-ui-xs">加载事实…</span>
          </div>
        )}

        {!loading && error && (
          <div data-testid="fact-ledger-error" className="p-3 text-ui-xs text-text-error">
            加载失败：{error}
          </div>
        )}

        {!loading && !error && filtered.length === 0 && (
          <div
            data-testid="fact-ledger-empty"
            className="p-4 text-ui-xs text-text-muted text-center"
          >
            该 scope 下暂无事实记录。
          </div>
        )}

        {!loading && !error && filtered.length > 0 && (
          <div className="space-y-3">
            <FactGroup title="生效中" facts={grouped.active} />
            <FactGroup title="矛盾" facts={grouped.contested} />
            <FactGroup title="已取代" facts={grouped.superseded} />
            <FactGroup title="已撤回" facts={grouped.retracted} />
          </div>
        )}
      </div>
    </div>
  );
}
