/**
 * PRISMA 系统综述筛选面板：确定性去重 + 纳入/排除 + 流程计数（可人工覆盖）。
 *
 * 挂在 RunsPanel 的选中 run 区域；数据来自 literatureApi.getPrisma（无报告 → null）/
 * prismaScreen / prismaDecide。
 */

import { useCallback, useEffect, useRef, useState } from 'react';

import {
  literatureApi,
  type PrismaCriteria,
  type PrismaItem,
  type PrismaReport,
} from '../../../../shared/api/literatureApi';

const DECISION_LABELS: Record<string, string> = {
  include: '纳入',
  exclude: '排除',
  duplicate: '重复',
};

const DECISION_CLASS: Record<string, string> = {
  include: 'text-success',
  exclude: 'text-error',
  duplicate: 'text-text-muted',
};

function splitKeywords(raw: string): string[] {
  return raw
    .split(/[,\n，、]/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function parseYear(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const value = Number.parseInt(trimmed, 10);
  return Number.isNaN(value) ? null : value;
}

interface PrismaPanelProps {
  workspacePath: string;
  runId: string;
}

export function PrismaPanel({ workspacePath, runId }: PrismaPanelProps) {
  const [report, setReport] = useState<PrismaReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [includeText, setIncludeText] = useState('');
  const [excludeText, setExcludeText] = useState('');
  const [minYear, setMinYear] = useState('');
  const [maxYear, setMaxYear] = useState('');
  const requestIdRef = useRef(0);

  const load = useCallback(async () => {
    const requestId = ++requestIdRef.current;
    setLoading(true);
    setError(null);
    try {
      const next = await literatureApi.getPrisma(workspacePath, runId);
      if (requestId !== requestIdRef.current) return;
      setReport(next);
      if (next) {
        setIncludeText(next.criteria.include_keywords.join(', '));
        setExcludeText(next.criteria.exclude_keywords.join(', '));
        setMinYear(next.criteria.min_year != null ? String(next.criteria.min_year) : '');
        setMaxYear(next.criteria.max_year != null ? String(next.criteria.max_year) : '');
      }
    } catch (err) {
      if (requestId !== requestIdRef.current) return;
      setError(err instanceof Error ? err.message : 'PRISMA 报告加载失败');
    } finally {
      if (requestId === requestIdRef.current) setLoading(false);
    }
  }, [workspacePath, runId]);

  useEffect(() => {
    setReport(null);
    setBusy(false);
    setIncludeText('');
    setExcludeText('');
    setMinYear('');
    setMaxYear('');
    void load();
  }, [load]);

  const handleScreen = async () => {
    if (busy) return;
    const requestId = ++requestIdRef.current;
    setLoading(false);
    setBusy(true);
    setError(null);
    try {
      const criteria: Partial<PrismaCriteria> = {
        include_keywords: splitKeywords(includeText),
        exclude_keywords: splitKeywords(excludeText),
      };
      const min = parseYear(minYear);
      const max = parseYear(maxYear);
      if (min !== null) criteria.min_year = min;
      if (max !== null) criteria.max_year = max;
      const next = await literatureApi.prismaScreen(
        workspacePath,
        runId,
        criteria,
        report?.overrides ?? [],
      );
      if (requestId !== requestIdRef.current) return;
      setReport(next);
    } catch (err) {
      if (requestId !== requestIdRef.current) return;
      setError(err instanceof Error ? err.message : 'PRISMA 筛查失败');
    } finally {
      if (requestId === requestIdRef.current) setBusy(false);
    }
  };

  const handleOverride = async (item: PrismaItem) => {
    if (busy) return;
    const requestId = ++requestIdRef.current;
    setLoading(false);
    setBusy(true);
    setError(null);
    try {
      const decision = item.decision === 'include' ? 'exclude' : 'include';
      const next = await literatureApi.prismaDecide(workspacePath, runId, [
        { paper_key: item.paper_key, decision, reason: '人工覆盖' },
      ]);
      if (requestId !== requestIdRef.current) return;
      setReport(next);
    } catch (err) {
      if (requestId !== requestIdRef.current) return;
      setError(err instanceof Error ? err.message : '人工决策失败');
    } finally {
      if (requestId === requestIdRef.current) setBusy(false);
    }
  };

  return (
    <div className="rounded border border-border bg-surface p-3 text-xs">
      <div className="mb-2 flex items-center gap-2">
        <span className="text-sm font-medium text-text">PRISMA 系统综述筛选</span>
        <span className="text-text-muted">确定性去重 + 纳入/排除 + 流程计数（可人工覆盖）</span>
      </div>
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <input
          aria-label="纳入关键词"
          className="w-40 rounded border border-border bg-bg px-2 py-1 text-xs text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary"
          placeholder="纳入关键词（逗号分隔）"
          value={includeText}
          onChange={(e) => setIncludeText(e.target.value)}
          disabled={busy}
        />
        <input
          aria-label="排除关键词"
          className="w-40 rounded border border-border bg-bg px-2 py-1 text-xs text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary"
          placeholder="排除关键词（逗号分隔）"
          value={excludeText}
          onChange={(e) => setExcludeText(e.target.value)}
          disabled={busy}
        />
        <input
          aria-label="起始年份"
          className="w-20 rounded border border-border bg-bg px-2 py-1 text-xs text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary"
          placeholder="起始年"
          value={minYear}
          onChange={(e) => setMinYear(e.target.value)}
          disabled={busy}
        />
        <input
          aria-label="截止年份"
          className="w-20 rounded border border-border bg-bg px-2 py-1 text-xs text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary"
          placeholder="截止年"
          value={maxYear}
          onChange={(e) => setMaxYear(e.target.value)}
          disabled={busy}
        />
        <button
          className="rounded bg-primary px-2 py-1 text-xs text-white disabled:opacity-50"
          onClick={() => void handleScreen()}
          disabled={busy || loading}
        >
          {busy ? '筛选中...' : '运行筛选'}
        </button>
      </div>
      {error && (
        <p className="mb-2 rounded border border-error/30 bg-error/5 p-2 text-error">{error}</p>
      )}
      {report ? (
        <>
          <p className="mb-2 text-text-muted">
            识别 {report.flow.records_identified} · 去重 -{report.flow.duplicates_removed} · 筛查{' '}
            {report.flow.records_screened} · 排除 -{report.flow.records_excluded} · 纳入{' '}
            <span className="font-medium text-text">{report.flow.studies_included}</span>
          </p>
          {Object.keys(report.flow.exclusion_reasons).length > 0 && (
            <p className="mb-2 text-text-muted">
              排除原因：
              {Object.entries(report.flow.exclusion_reasons)
                .map(([reason, count]) => `${reason} ×${count}`)
                .join('；')}
            </p>
          )}
          <ul className="max-h-72 space-y-1 overflow-y-auto">
            {report.items.map((item) => (
              <li key={item.paper_key} className="rounded border border-border bg-bg p-2">
                <div className="flex items-center gap-2">
                  <span
                    className={`shrink-0 rounded bg-bg-hover px-1.5 py-0.5 ${
                      DECISION_CLASS[item.decision] ?? 'text-text-muted'
                    }`}
                  >
                    {DECISION_LABELS[item.decision] ?? item.decision}
                  </span>
                  <span className="min-w-0 flex-1 truncate text-text" title={item.title}>
                    {item.title}
                  </span>
                  {item.year ? <span className="shrink-0 text-text-muted">{item.year}</span> : null}
                  {item.decision !== 'duplicate' ? (
                    <button
                      className="shrink-0 rounded border border-border px-2 py-0.5 text-text-muted hover:bg-bg-hover disabled:opacity-50"
                      onClick={() => void handleOverride(item)}
                      disabled={busy}
                    >
                      {item.decision === 'include' ? '排除' : '纳入'}
                    </button>
                  ) : null}
                </div>
                <p className="mt-1 text-text-muted">
                  {item.reason}
                  {item.duplicate_of ? `（重复于 ${item.duplicate_of}）` : ''}
                </p>
              </li>
            ))}
          </ul>
        </>
      ) : !loading && !error ? (
        <p className="text-text-muted">
          尚未运行 PRISMA 筛查。填写纳入/排除条件后点击「运行筛选」。
        </p>
      ) : null}
    </div>
  );
}
