/**
 * 工具证据预览（2026-12-06，工具卡展示重构 M1）。
 *
 * 渲染 `buildToolEvidence` 产出的预览行：按行着色（stderr/add/remove），
 * 省略行数提示、结构化截断提示，以及「查看完整结果」切换（保留与旧
 * `ToolCallResult` 一致的全文访问能力）。
 */
import { useMemo, useState } from 'react';

import type { ToolCall } from '../../../shared/lib/store';

import { buildToolEvidence, type ToolEvidenceLineKind } from './evidence';
import type { ToolStatus } from './toolStatus';

const LINE_CLASS: Record<ToolEvidenceLineKind, string> = {
  stdout: 'text-text-secondary',
  stderr: 'text-error',
  content: 'text-text-secondary',
  add: 'text-success',
  remove: 'text-error',
  plain: 'text-text-secondary',
};

interface ToolEvidencePreviewProps {
  tc: ToolCall;
  status: ToolStatus;
}

export function ToolEvidencePreview({ tc, status }: ToolEvidencePreviewProps) {
  const [expanded, setExpanded] = useState(false);
  const evidence = useMemo(() => buildToolEvidence(tc, status), [tc, status]);
  const rawResult = useMemo(
    () =>
      typeof tc.result === 'string'
        ? tc.result
        : tc.result !== undefined && tc.result !== null
          ? JSON.stringify(tc.result, null, 2)
          : '',
    [tc.result],
  );
  // 无预览行但存在原始内容时同样允许展开（如 read_file 的结构化错误无 content）。
  const canExpand =
    rawResult !== '' &&
    (evidence.truncated || evidence.omittedLines > 0 || evidence.lines.length === 0);
  const showLines = evidence.lines.length > 0;

  if (!showLines && !canExpand && !evidence.truncated) return null;

  return (
    <div className="text-ui-2xs" data-testid="tool-evidence" data-family={evidence.family}>
      <div className="flex flex-wrap items-center gap-2 text-text-muted">
        {!expanded && evidence.omittedLines > 0 && (
          <span data-testid="tool-evidence-omitted">… 省略 {evidence.omittedLines} 行</span>
        )}
        {!expanded && evidence.truncated && (
          <span data-testid="tool-evidence-truncated">内容已截断，完整结果保留在会话记录中</span>
        )}
        {canExpand && (
          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            className="ml-auto text-primary hover:underline shrink-0"
            data-testid="tool-evidence-toggle"
            aria-expanded={expanded}
          >
            {expanded ? '收起' : `查看完整结果 (${rawResult.length} 字符)`}
          </button>
        )}
      </div>
      {showLines && !expanded && (
        <pre
          className="mt-1 rounded bg-bg px-2 py-1 font-mono text-ui-2xs overflow-x-auto whitespace-pre-wrap max-h-48 overflow-y-auto"
          data-testid="tool-evidence-lines"
        >
          {evidence.lines.map((line, index) => (
            <div key={`${line.kind}-${index}`} className={LINE_CLASS[line.kind]}>
              {line.text}
            </div>
          ))}
        </pre>
      )}
      {expanded && rawResult !== '' && (
        <pre
          className="mt-1 rounded bg-bg px-2 py-1 font-mono text-ui-2xs text-text-secondary overflow-x-auto whitespace-pre-wrap break-all max-h-80 overflow-y-auto"
          data-testid="tool-evidence-full"
        >
          {rawResult}
        </pre>
      )}
    </div>
  );
}
