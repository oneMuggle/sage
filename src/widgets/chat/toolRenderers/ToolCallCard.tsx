/**
 * Tool call card wrapper — ZCode-inspired status-aware tool call visualization.
 *
 * Provides a consistent card shell: status icon + collapsible header + body area.
 * Individual tool renderers fill the body via `children`.
 */

import { Ban, ChevronDown, ChevronRight, Loader2, XCircle, CheckCircle2 } from 'lucide-react';

import { useI18n } from '../../../shared/lib/i18n';
import type { ToolCall } from '../../../shared/lib/store';
import { parseToolCallEnvelope, toolErrorLabelKey } from '../../../shared/lib/toolCallEnvelope';

import { errorSummary, useToolStatus, type ToolStatus } from './toolStatus';
import { useToolDisclosure } from './useToolDisclosure';
import { getToolVariantConfig } from './variants';

// 2026-12-06：状态模型迁到 toolStatus.ts（结构化失败判定 + 等待审批匹配）；
// 保持既有导出面不破坏调用方。
// eslint-disable-next-line react-refresh/only-export-components
export { inferToolStatus } from './toolStatus';
export type { ToolStatus } from './toolStatus';

/** 格式化耗时毫秒为人类可读字符串：< 1s 返回 null（不显示） */
export function formatDuration(ms: number): string | null {
  if (ms < 1000) return null;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)}s`;
  const min = Math.floor(ms / 60_000);
  const sec = Math.round((ms % 60_000) / 1000);
  return `${min}m ${sec}s`;
}

/** 根据耗时返回颜色 class：> 120s 红，> 30s 黄，否则灰 */
function durationColor(ms: number): string {
  if (ms >= 120_000) return 'text-error';
  if (ms >= 30_000) return 'text-warning';
  return 'text-text-muted';
}

const STATUS_ICON: Record<ToolStatus, typeof Loader2> = {
  running: Loader2,
  waiting: Loader2,
  success: CheckCircle2,
  error: XCircle,
  aborted: Ban,
};

const STATUS_COLOR: Record<ToolStatus, string> = {
  running: 'text-info',
  waiting: 'text-warning',
  success: 'text-success',
  error: 'text-error',
  aborted: 'text-text-muted',
};

const STATUS_LABEL: Record<ToolStatus, string> = {
  running: '运行中',
  waiting: '等待审批',
  success: '完成',
  error: '失败',
  aborted: '已中止',
};

interface ToolCallCardProps {
  tc: ToolCall;
  /** 工具名称，用于获取变体样式 */
  toolName?: string;
  /** 标题区域（左侧，在状态图标右侧） */
  title: React.ReactNode;
  /** 可选摘要（右侧，折叠时可见） */
  summary?: React.ReactNode;
  /** 卡片主体内容 */
  children: React.ReactNode;
  /** 是否默认折叠（工具结果很长时有用） */
  defaultCollapsed?: boolean;
}

export function ToolCallCard({
  tc,
  toolName,
  title,
  summary,
  children,
  defaultCollapsed = false,
}: ToolCallCardProps) {
  const { t } = useI18n();
  const status = useToolStatus(tc);
  // 2026-12-19（P1-1）：结构化展示信封 + 类型化错误（code → i18n 标签 / retryable）。
  const envelope = parseToolCallEnvelope(tc);
  const typedError = envelope.error;
  const displaySummary = envelope.display?.summary ?? null;
  const isBlocked = Boolean(tc.metadata?.blockReason);
  // 2026-12-18（P1-2）：折叠状态由状态机接管 —— running/waiting/error 自动展开、
  // running|waiting→success 自动收起、用户 choice 按 callId 记忆、大 body 延迟挂载。
  const { open, toggle, bodyMounted, bodyDeferredPending } = useToolDisclosure(tc, {
    status,
    defaultCollapsed,
  });
  const collapsed = !open;
  const StatusIcon = STATUS_ICON[status];
  const statusColor = STATUS_COLOR[status];
  const failureSummary = collapsed ? errorSummary(tc) : null;

  // 获取工具变体配置
  const variantConfig = toolName ? getToolVariantConfig(toolName) : null;
  const VariantIcon = variantConfig?.icon;
  const variantColor = variantConfig?.color ?? '';
  const variantBg = variantConfig?.bgColor ?? '';
  const variantBorder = variantConfig?.borderColor ?? '';

  // 生成自动变体摘要
  const variantSummary =
    !summary && toolName && variantConfig ? variantConfig.summarize(tc.args ?? {}) : undefined;

  const durationLabel = tc.durationMs != null ? formatDuration(tc.durationMs) : null;

  return (
    <div
      className={`rounded border bg-bg-subtle text-ui-sm overflow-hidden ${variantBorder || 'border-border'}`}
      data-testid="tool-call-card"
    >
      {/* Header — 可点击折叠；用 div[role=button] 以允许标题内含独立按钮
          （文件工具卡的文件名需单独点击打开预览，嵌套 <button> 是非法 DOM） */}
      <div
        role="button"
        tabIndex={0}
        onClick={toggle}
        onKeyDown={(event) => {
          if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault();
            toggle();
          }
        }}
        className={`w-full flex items-center gap-1.5 px-2 py-1.5 text-left hover:bg-bg-hover transition-colors cursor-pointer ${variantBg}`}
        aria-expanded={!collapsed}
      >
        {collapsed ? (
          <ChevronRight className="w-3 h-3 text-text-muted shrink-0" />
        ) : (
          <ChevronDown className="w-3 h-3 text-text-muted shrink-0" />
        )}
        {/* 状态图标（waiting = 挂起审批，仍在等待，用 spinner + 警示色） */}
        <StatusIcon
          data-testid="tool-call-status"
          data-status={status}
          aria-label={STATUS_LABEL[status]}
          className={`w-3.5 h-3.5 shrink-0 ${statusColor} ${
            status === 'running' || status === 'waiting' ? 'animate-spin' : ''
          }`}
        />
        {/* 变体图标（如果存在） */}
        {VariantIcon && status !== 'running' && (
          <VariantIcon className={`w-3.5 h-3.5 shrink-0 ${variantColor}`} />
        )}
        <span className="flex-1 min-w-0">{title}</span>
        {(summary || variantSummary) && (
          <span className="text-text-muted shrink-0">{summary ?? variantSummary}</span>
        )}
        {durationLabel && tc.durationMs != null && (
          <span className={`shrink-0 text-ui-2xs tabular-nums ${durationColor(tc.durationMs)}`}>
            {durationLabel}
          </span>
        )}
        {typedError && !isBlocked && (
          <span
            data-testid="tool-error-code"
            title={typedError.message}
            className="text-ui-2xs text-error shrink-0 rounded border border-error/40 px-1"
          >
            {t(toolErrorLabelKey(typedError.code))}
            {typedError.retryable ? ` · ${t('toolError.retryable')}` : ''}
          </span>
        )}
        {displaySummary && !isBlocked && (
          <span data-testid="tool-display-summary" className="text-ui-2xs text-text-muted shrink-0">
            {displaySummary}
          </span>
        )}
        {failureSummary && (
          <span
            className="shrink-0 text-ui-2xs text-error truncate max-w-[160px]"
            title={failureSummary}
            data-testid="tool-error-summary"
          >
            {failureSummary}
          </span>
        )}
      </div>

      {/* Body — 折叠时卸载；大 body 展开后延迟挂载（轻量占位） */}
      {bodyMounted ? (
        <div className="px-2 pb-1.5">{children}</div>
      ) : bodyDeferredPending ? (
        <div
          data-testid="tool-call-body-deferred"
          className="px-2 pb-1.5 text-ui-2xs text-text-muted"
        >
          …
        </div>
      ) : null}
    </div>
  );
}

export interface ToolCallCardAuditInput {
  toolName: string;
  callId: string;
  status: 'pending' | 'running' | 'completed' | 'failed';
  durationMs: number;
}

export interface ToolCallCardAuditReport {
  toolName: string;
  callId: string;
  status: 'pending' | 'running' | 'completed' | 'failed';
  durationMs: number;
  healthy: boolean;
  issueCodes: string[];
}

// eslint-disable-next-line react-refresh/only-export-components
export function evaluateToolCallCardAudit(input: ToolCallCardAuditInput): ToolCallCardAuditReport {
  const toolName = input.toolName.trim();
  const callId = input.callId.trim();
  const durationMs = Math.max(0, Math.trunc(input.durationMs));
  const issueCodes: string[] = [];

  if (!toolName) {
    issueCodes.push('missing_tool_name');
  }
  if (!callId) {
    issueCodes.push('missing_tool_call_id');
  }
  if (input.status === 'failed') {
    issueCodes.push('tool_call_failed');
  }

  return {
    toolName,
    callId,
    status: input.status,
    durationMs,
    healthy: issueCodes.length === 0,
    issueCodes,
  };
}

// eslint-disable-next-line react-refresh/only-export-components
export function exportToolCallCardAuditJson(input: ToolCallCardAuditInput): string {
  return JSON.stringify(evaluateToolCallCardAudit(input));
}
