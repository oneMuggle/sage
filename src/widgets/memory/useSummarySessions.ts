/**
 * 摘要视图的会话列表与自动加载（2026-12-10 P0）。
 *
 * 从 MemoryBrowser 抽出，保持组件文件 <800 行架构红线：
 * - 进入摘要视图时拉取有摘要的会话并自动选中第一个；
 * - 选中会话后自动加载该会话摘要。
 */
import { useEffect, useState } from 'react';

import { memoryApi } from '../../shared/api';
import type { RecentSummarySession } from '../../shared/api/memoryApi';

export function useSummarySessions(
  enabled: boolean,
  summarySessionId: string,
  setSummarySessionId: React.Dispatch<React.SetStateAction<string>>,
  loadSummaries: () => void,
): RecentSummarySession[] {
  const [summarySessions, setSummarySessions] = useState<RecentSummarySession[]>([]);

  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    memoryApi
      .getRecentSummarySessions(50)
      .then((res) => {
        if (cancelled) return;
        setSummarySessions(res.items);
        if (res.items.length > 0) {
          setSummarySessionId((prev) => prev || res.items[0].sessionId);
        }
      })
      .catch(() => {
        /* 选择器失败不阻断手输 session_id */
      });
    return () => {
      cancelled = true;
    };
  }, [enabled, setSummarySessionId]);

  useEffect(() => {
    if (!enabled || !summarySessionId) return;
    void loadSummaries();
  }, [enabled, summarySessionId, loadSummaries]);

  return summarySessions;
}
