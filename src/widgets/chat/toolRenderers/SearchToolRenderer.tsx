/**
 * SearchToolRenderer — 专用 grep_search / glob_search / symbol_search 卡片（P2-P）。
 *
 * 显示: 检索模式/查询词 + 摘要（匹配数 / 文件数 / 符号数）。
 */

import { Search } from 'lucide-react';

import type { ToolCall } from '../../../shared/lib/store';

import { ToolCallCard } from './ToolCallCard';

function queryOf(tc: ToolCall): string {
  return String(tc.args.pattern ?? tc.args.query ?? '');
}

function countOf(rawResult: string): number | null {
  if (!rawResult) return null;
  try {
    const parsed = JSON.parse(rawResult) as Record<string, unknown>;
    if (!parsed || typeof parsed !== 'object') return null;
    for (const key of ['num_matches', 'num_files', 'total']) {
      const value = parsed[key];
      if (typeof value === 'number' && Number.isFinite(value) && value >= 0) {
        return value;
      }
    }
    if (Array.isArray(parsed.matches)) return parsed.matches.length;
    if (Array.isArray(parsed.files)) return parsed.files.length;
  } catch {
    return null;
  }
  return null;
}

export function SearchToolRenderer({ tc }: { tc: ToolCall }) {
  const query = queryOf(tc);
  const scopePath = String(tc.args.path ?? '');
  const count = countOf(typeof tc.result === 'string' ? tc.result : '');

  return (
    <ToolCallCard
      tc={tc}
      toolName={tc.name}
      title={
        <span className="flex items-center gap-1.5">
          <Search className="w-3.5 h-3.5 text-primary shrink-0" />
          <span className="font-medium">Search</span>
          <span className="text-text truncate max-w-[200px]" title={query}>
            {query}
          </span>
        </span>
      }
      summary={
        count !== null ? (
          <span className="text-ui-xs" data-testid="search-tool-badge">
            {count} matches
          </span>
        ) : undefined
      }
      defaultCollapsed
    >
      <div className="text-ui-2xs text-text-secondary py-0.5">
        <span className="text-text-muted">Pattern: </span>
        <span className="text-text">{query}</span>
      </div>
      {scopePath ? (
        <div className="font-mono text-ui-2xs text-text-secondary py-0.5">{scopePath}</div>
      ) : null}
    </ToolCallCard>
  );
}
