/**
 * FileWriteToolRenderer — 专用 write_file/edit_file 工具卡片。
 *
 * 显示: 文件路径（文件图标 + mono 路径）+ 操作类型。
 * 不显示 result（写文件操作的结果通常是简短的成功消息，不需要展开）。
 */

import { FileEdit, FilePlus } from 'lucide-react';

import { useRightPanelStore } from '../../../features/right-panel/rightPanelStore';
import type { ToolCall } from '../../../shared/lib/store';

import { ToolCallCard } from './ToolCallCard';
import { ToolEvidencePreview } from './ToolEvidencePreview';
import { buildToolEvidence } from './evidence';
import { useToolStatus } from './toolStatus';

const FILE_TOOLS = new Set(['write_file', 'edit_file']);

// eslint-disable-next-line react-refresh/only-export-components
export function isFileWriteTool(name: string): boolean {
  return FILE_TOOLS.has(name);
}

export function FileWriteToolRenderer({ tc }: { tc: ToolCall }) {
  const isEdit = tc.name === 'edit_file';
  const status = useToolStatus(tc);
  const evidence = buildToolEvidence(tc, status);
  const filePath = String(tc.args.file_path ?? tc.args.path ?? '');
  const fileName = filePath.split('/').pop() ?? filePath;
  const Icon = isEdit ? FileEdit : FilePlus;
  const verb = isEdit ? 'Edit' : tc.args.append ? 'Append to' : 'Write';

  return (
    <ToolCallCard
      tc={tc}
      toolName={tc.name}
      title={
        <span className="flex items-center gap-1.5">
          <Icon className="w-3.5 h-3.5 text-primary shrink-0" />
          <span className="font-medium">{verb}</span>
          {filePath ? (
            <button
              type="button"
              className="text-text truncate max-w-[200px] hover:text-primary hover:underline cursor-pointer"
              title={`${filePath}（点击预览）`}
              data-testid="file-write-path"
              onClick={(event) => {
                event.stopPropagation();
                useRightPanelStore.getState().openFilePreview(filePath);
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
        filePath ? (
          <span className="flex items-center gap-1.5">
            <span className="text-ui-xs max-w-[100px] truncate" title={filePath}>
              {filePath.length > 30 ? '…' + filePath.slice(-27) : filePath}
            </span>
            {evidence.badge && (
              <span className="text-ui-2xs tabular-nums" data-testid="file-write-badge">
                {evidence.badge}
              </span>
            )}
          </span>
        ) : undefined
      }
      defaultCollapsed
    >
      <div className="font-mono text-ui-2xs text-text-secondary py-0.5">{filePath}</div>
      {isEdit && <ToolEvidencePreview tc={tc} status={status} />}
    </ToolCallCard>
  );
}

export interface FileWriteToolRendererAuditInput {
  targetPath: string;
  bytesWritten: number;
  createdNewFile: boolean;
  succeeded: boolean;
}

export interface FileWriteToolRendererAuditReport {
  targetPath: string;
  bytesWritten: number;
  createdNewFile: boolean;
  succeeded: boolean;
  healthy: boolean;
  issueCodes: string[];
}

// eslint-disable-next-line react-refresh/only-export-components
export function evaluateFileWriteToolRendererAudit(
  input: FileWriteToolRendererAuditInput,
): FileWriteToolRendererAuditReport {
  const targetPath = input.targetPath.trim();
  const bytesWritten = Math.max(0, Math.trunc(input.bytesWritten));
  const succeeded = Boolean(input.succeeded);
  const issueCodes: string[] = [];

  if (!targetPath) {
    issueCodes.push('missing_file_write_target_path');
  }
  if (!succeeded) {
    issueCodes.push('file_write_operation_failed');
  }

  return {
    targetPath,
    bytesWritten,
    createdNewFile: Boolean(input.createdNewFile),
    succeeded,
    healthy: issueCodes.length === 0,
    issueCodes,
  };
}

// eslint-disable-next-line react-refresh/only-export-components
export function exportFileWriteToolRendererAuditJson(
  input: FileWriteToolRendererAuditInput,
): string {
  return JSON.stringify(evaluateFileWriteToolRendererAudit(input));
}
