/**
 * BashToolRenderer — 专用 bash/terminal/run_shell 工具卡片。
 *
 * 显示: 命令（mono 代码块）+ 证据预览（按状态裁剪：运行中尾部 8 行、
 * 失败取 stderr 尾部 6 行、成功头 3 + 尾 3）+ exit 徽章（2026-12-06）。
 */

import { Terminal } from 'lucide-react';

import type { ToolCall } from '../../../shared/lib/store';

import { ToolCallCard } from './ToolCallCard';
import { ToolEvidencePreview } from './ToolEvidencePreview';
import { buildToolEvidence } from './evidence';
import { useToolStatus } from './toolStatus';

export function BashToolRenderer({ tc }: { tc: ToolCall }) {
  const status = useToolStatus(tc);
  const evidence = buildToolEvidence(tc, status);
  const command = String(tc.args.command ?? '');

  return (
    <ToolCallCard
      tc={tc}
      toolName={tc.name}
      title={
        <span className="flex items-center gap-1.5">
          <Terminal className="w-3.5 h-3.5 text-primary shrink-0" />
          <span className="font-medium">Run command</span>
        </span>
      }
      summary={
        command ? (
          <span className="flex items-center gap-1.5">
            <code className="text-ui-xs max-w-[120px] truncate">{command}</code>
            {evidence.badge && (
              <span className="text-ui-2xs tabular-nums" data-testid="bash-exit-badge">
                {evidence.badge}
              </span>
            )}
          </span>
        ) : undefined
      }
      defaultCollapsed={tc.result !== undefined}
    >
      {/* Command */}
      <div className="mt-1 rounded bg-bg px-2 py-1 font-mono text-ui-2xs text-text overflow-x-auto">
        <span className="text-success">$</span> {command}
      </div>

      {/* Output evidence（结构化 JSON 已解析；不再原样展示 JSON） */}
      <div className="mt-1">
        <ToolEvidencePreview tc={tc} status={status} />
      </div>
    </ToolCallCard>
  );
}

export interface BashToolRendererAuditInput {
  commandText: string;
  exitCode: number | null;
  outputLineCount: number;
  timedOut: boolean;
}

export interface BashToolRendererAuditReport {
  hasCommand: boolean;
  exitCode: number | null;
  outputLineCount: number;
  timedOut: boolean;
  healthy: boolean;
  issueCodes: string[];
}

// eslint-disable-next-line react-refresh/only-export-components
export function evaluateBashToolRendererAudit(
  input: BashToolRendererAuditInput,
): BashToolRendererAuditReport {
  const hasCommand = input.commandText.trim().length > 0;
  const outputLineCount = Math.max(0, Math.trunc(input.outputLineCount));
  const timedOut = Boolean(input.timedOut);
  const issueCodes: string[] = [];

  if (!hasCommand) {
    issueCodes.push('empty_bash_command');
  }
  if (timedOut) {
    issueCodes.push('bash_command_timed_out');
  }
  if (input.exitCode !== null && input.exitCode !== 0) {
    issueCodes.push('non_zero_bash_exit_code');
  }

  return {
    hasCommand,
    exitCode: input.exitCode,
    outputLineCount,
    timedOut,
    healthy: issueCodes.length === 0,
    issueCodes,
  };
}

// eslint-disable-next-line react-refresh/only-export-components
export function exportBashToolRendererAuditJson(input: BashToolRendererAuditInput): string {
  return JSON.stringify(evaluateBashToolRendererAudit(input));
}
