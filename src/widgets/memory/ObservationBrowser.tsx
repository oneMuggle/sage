// src/widgets/memory/ObservationBrowser.tsx
//
// 2026-12-21 观察层 UI（M3 observations）：综合观察 = 证据支撑的信念。
// - 列表：memoryApi.getObservations（proof_count 证据徽章 + stale「待整合」徽章）
// - 展开：memoryApi.getObservationDetail（证据来源记忆原文 + 演进史）
// 无观察时静默不渲染（记忆页不强加空卡片）；独立组件，不占用 MemoryBrowser 行数红线。

import { ChevronDown, ChevronRight, Layers } from 'lucide-react';
import { useCallback, useEffect, useState } from 'react';

import { memoryApi } from '../../shared/api';
import type {
  ObservationDetailResponse,
  ObservationRecord,
} from '../../shared/api/memoryApi';

export function ObservationBrowser() {
  const [items, setItems] = useState<ObservationRecord[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [details, setDetails] = useState<Record<string, ObservationDetailResponse>>({});
  const [detailLoadingId, setDetailLoadingId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await memoryApi.getObservations(1, 20);
      setItems(res.items);
      setTotal(res.total);
    } catch (err) {
      setError(err instanceof Error ? err.message : '加载观察失败');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const toggle = async (id: string) => {
    if (expandedId === id) {
      setExpandedId(null);
      return;
    }
    setExpandedId(id);
    if (details[id]) return;
    setDetailLoadingId(id);
    try {
      const detail = await memoryApi.getObservationDetail(id);
      setDetails((prev) => ({ ...prev, [id]: detail }));
    } catch {
      // 详情失败保留展开态（显示占位），不打断列表
    } finally {
      setDetailLoadingId((cur) => (cur === id ? null : cur));
    }
  };

  if (loading && items.length === 0) return null;
  if (items.length === 0 && !error) return null;

  return (
    <section
      className="mb-4 rounded-xl border border-border bg-surface p-4"
      data-testid="observation-browser"
    >
      <div className="mb-2 flex items-center gap-2">
        <Layers className="h-4 w-4 text-text-secondary" />
        <h3 className="text-sm font-medium text-text">综合观察</h3>
        <span className="text-xs text-text-secondary">
          （证据支撑的信念 · 共 {total} 条）
        </span>
      </div>
      {error && (
        <div className="text-xs text-error" data-testid="observation-error">
          {error}
        </div>
      )}
      <ul className="flex flex-col gap-2">
        {items.map((obs) => {
          const expanded = expandedId === obs.id;
          const detail = details[obs.id];
          return (
            <li
              key={obs.id}
              className="rounded-lg border border-border bg-bg px-3 py-2"
              data-testid={`observation-item-${obs.id}`}
            >
              <button
                type="button"
                onClick={() => void toggle(obs.id)}
                className="flex w-full items-start gap-2 text-left"
                aria-expanded={expanded}
                data-testid={`observation-toggle-${obs.id}`}
              >
                {expanded ? (
                  <ChevronDown className="mt-0.5 h-3.5 w-3.5 shrink-0 text-text-secondary" />
                ) : (
                  <ChevronRight className="mt-0.5 h-3.5 w-3.5 shrink-0 text-text-secondary" />
                )}
                <span className="flex-1 text-xs text-text">{obs.content}</span>
                <span
                  className="shrink-0 rounded bg-primary/10 px-1.5 py-0.5 text-[10px] text-primary"
                  data-testid={`observation-proof-${obs.id}`}
                >
                  证据×{obs.proofCount}
                </span>
                {obs.stale && (
                  <span
                    className="shrink-0 rounded bg-warning/15 px-1.5 py-0.5 text-[10px] text-warning"
                    data-testid={`observation-stale-${obs.id}`}
                  >
                    待整合
                  </span>
                )}
              </button>
              {expanded && (
                <div
                  className="mt-2 flex flex-col gap-2 pl-5"
                  data-testid={`observation-detail-${obs.id}`}
                >
                  {detailLoadingId === obs.id && !detail && (
                    <div className="text-[11px] text-text-secondary">加载证据…</div>
                  )}
                  {detail && (
                    <>
                      <div>
                        <div className="mb-1 text-[11px] font-medium text-text-secondary">
                          证据来源
                        </div>
                        <ul className="flex flex-col gap-1">
                          {detail.sources.map((src) => (
                            <li
                              key={src.id}
                              className="text-[11px] text-text-secondary"
                              data-testid={`observation-source-${src.id}`}
                            >
                              {src.missing
                                ? '（来源已删除）'
                                : `- ${(src.content ?? '').slice(0, 120)}`}
                            </li>
                          ))}
                        </ul>
                      </div>
                      {detail.history.length > 0 && (
                        <div>
                          <div className="mb-1 text-[11px] font-medium text-text-secondary">
                            演进史
                          </div>
                          <ul className="flex flex-col gap-1">
                            {detail.history.map((h, idx) => (
                              <li
                                // 历史快照按替换顺序倒序，内容可能重复 —— 用下标兜底 key
                                key={`${obs.id}-history-${idx}`}
                                className="text-[11px] text-text-secondary"
                                data-testid={`observation-history-${obs.id}-${idx}`}
                              >
                                {`- ${h.content.slice(0, 120)}`}
                              </li>
                            ))}
                          </ul>
                        </div>
                      )}
                    </>
                  )}
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
