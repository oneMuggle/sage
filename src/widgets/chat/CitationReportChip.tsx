// src/widgets/chat/CitationReportChip.tsx
/**
 * 答案级引用接地徽章（P2-4，2026-12-12）。
 *
 * 终稿下方的确定性核对结果：coverage = 标注了来源 URL 或 [unverified]
 * 的实质句占比；unknown_citations = 引用了本轮未检索到的 URL（可能虚构，
 * 或来自用户输入/上下文）。仅展示，不参与 LLM 上下文。
 *
 * 数据来自 citation_report 流事件（并入 message.client_meta，刷新后回读）。
 */
import { ChevronDown } from 'lucide-react';
import { useState } from 'react';

import type { CitationReportPayload } from '../../shared/api/types';

interface CitationReportChipProps {
  report?: CitationReportPayload | null;
}

export function CitationReportChip({ report }: CitationReportChipProps) {
  const [expanded, setExpanded] = useState(false);
  if (!report || report.registered_count <= 0) return null;
  const rawCoverage = Number.isFinite(report.coverage) ? report.coverage : 0;
  const percent = Math.round(Math.max(0, Math.min(1, rawCoverage)) * 100);
  // 重载路径（DB 回读）未经 runtime 校验 —— 数组字段兜底，避免畸形值抛错。
  const unknownCitations = Array.isArray(report.unknown_citations) ? report.unknown_citations : [];
  const reportWarnings = Array.isArray(report.warnings) ? report.warnings : [];
  const warn = unknownCitations.length > 0 || report.over_cited > 0;

  return (
    <span className="inline-flex flex-col" data-testid="citation-report-chip">
      <button
        type="button"
        data-testid="citation-report-toggle"
        aria-expanded={expanded}
        onClick={() => setExpanded((value) => !value)}
        title="引用接地：标注来源或 [unverified] 的句子占比；未知引用表示本轮未检索到的 URL"
        className={`inline-flex items-center gap-0.5 hover:underline ${
          warn ? 'text-warning' : 'text-success'
        }`}
      >
        <span aria-hidden="true">{warn ? '⚠' : '✓'}</span>
        引用接地 {percent}%
        <ChevronDown className={`w-3 h-3 transition-transform ${expanded ? 'rotate-180' : ''}`} />
      </button>
      {expanded && (
        <div
          data-testid="citation-report-details"
          className="mt-1 p-2 rounded-radius-sm bg-bg-subtle border border-border text-ui-2xs space-y-1"
        >
          <div className="text-text-muted">
            {report.covered}/{report.sentences} 句标注了来源或 [unverified]；引用本轮来源{' '}
            {report.cited_count}/{report.registered_count} 个
            {report.unverified_count > 0 ? `；${report.unverified_count} 处 [unverified]` : ''}
          </div>
          {unknownCitations.map((url) => (
            <div key={url} data-testid="citation-report-unknown" className="text-warning break-all">
              未在本轮检索来源中：{url}
            </div>
          ))}
          {reportWarnings.map((warning) => (
            <div key={warning} data-testid="citation-report-warning" className="text-warning">
              {warning}
            </div>
          ))}
          {unknownCitations.length === 0 && reportWarnings.length === 0 && (
            <div className="text-success">引用均来自本轮检索来源。</div>
          )}
        </div>
      )}
    </span>
  );
}
