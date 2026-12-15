/**
 * FileReadToolRenderer — 专用 read_file / list_dir 工具卡片（P2-P）。
 *
 * 显示: 文件/目录名（read_file 点击在右侧面板预览）+ 摘要（总行数 / 条目数）。
 */

import { FileText, FolderOpen } from 'lucide-react';

import { useRightPanelStore } from '../../../features/right-panel/rightPanelStore';
import type { ToolCall } from '../../../shared/lib/store';

import { ToolCallCard } from './ToolCallCard';
import { ToolEvidencePreview } from './ToolEvidencePreview';
import { useToolStatus } from './toolStatus';

interface ReadSummary {
  lines?: number;
  items?: number;
}

function summarizeResult(toolName: string, rawResult: string): ReadSummary {
  if (!rawResult) return {};
  try {
    const parsed = JSON.parse(rawResult) as Record<string, unknown>;
    if (!parsed || typeof parsed !== 'object') return {};
    if (toolName === 'list_dir') {
      const items = Array.isArray(parsed.items)
        ? parsed.items.length
        : Array.isArray(parsed.entries)
          ? parsed.entries.length
          : typeof parsed.count === 'number'
            ? parsed.count
            : undefined;
      return items !== undefined ? { items } : {};
    }
    if (typeof parsed.total_lines === 'number' && parsed.total_lines >= 0) {
      return { lines: parsed.total_lines };
    }
    if (typeof parsed.content === 'string' && parsed.content) {
      return { lines: parsed.content.split('\n').length };
    }
  } catch {
    return {};
  }
  return {};
}

export function FileReadToolRenderer({ tc }: { tc: ToolCall }) {
  const status = useToolStatus(tc);
  const isList = tc.name === 'list_dir';
  const targetPath = String(tc.args.path ?? tc.args.file_path ?? tc.args.directory ?? '');
  const fileName = targetPath.split('/').pop() || targetPath;
  const Icon = isList ? FolderOpen : FileText;
  const verb = isList ? 'List' : 'Read';
  const summary = summarizeResult(tc.name, typeof tc.result === 'string' ? tc.result : '');
  const badge =
    summary.items !== undefined
      ? `${summary.items} items`
      : summary.lines !== undefined
        ? `${summary.lines} lines`
        : undefined;

  return (
    <ToolCallCard
      tc={tc}
      toolName={tc.name}
      title={
        <span className="flex items-center gap-1.5">
          <Icon className="w-3.5 h-3.5 text-primary shrink-0" />
          <span className="font-medium">{verb}</span>
          {targetPath && !isList ? (
            <button
              type="button"
              className="text-text truncate max-w-[200px] hover:text-primary hover:underline cursor-pointer"
              title={`${targetPath}（点击预览）`}
              data-testid="file-read-path"
              onClick={(event) => {
                event.stopPropagation();
                useRightPanelStore.getState().openFilePreview(targetPath);
              }}
              onKeyDown={(event) => {
                // 键盘激活不应触发外层 Header 的折叠（Enter/Space 冒泡）
                event.stopPropagation();
              }}
            >
              {fileName}
            </button>
          ) : (
            <code className="text-text truncate max-w-[200px]">{fileName}</code>
          )}
        </span>
      }
      summary={
        <span className="text-ui-xs" data-testid="file-read-badge">
          {badge ?? ''}
        </span>
      }
      defaultCollapsed
    >
      {targetPath !== fileName ? (
        <div className="font-mono text-ui-2xs text-text-secondary py-0.5">{targetPath}</div>
      ) : null}
      {!isList && <ToolEvidencePreview tc={tc} status={status} />}
    </ToolCallCard>
  );
}
