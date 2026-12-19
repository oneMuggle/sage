/**
 * GenericToolCard — 通用工具卡（2026-12-06，工具卡展示重构 M2）。
 *
 * 从 `Message.tsx` 抽取的兜底工具卡：状态图标（含「等待审批」）、
 * humanized 标题、耗时、插件归属、blocked 卡片、证据预览与附加内容。
 * 抽取目的：Message.tsx 架构棘轮只剩 1 行余量，新逻辑必须落在独立文件。
 */
import { Ban, CheckCircle2, Loader2, Wrench, XCircle } from 'lucide-react';
import type { ComponentType, ReactNode } from 'react';

import { useI18n } from '../../shared/lib/i18n';
import type { BlockedAction, ToolCall } from '../../shared/lib/store';
import { parseToolCallEnvelope, toolErrorLabelKey } from '../../shared/lib/toolCallEnvelope';

import { BlockedCard } from './BlockedCard';
import { ToolCallTitle } from './MessageMarkdownParts';
import { FileChangeCards } from './changes/FileChangeCard';
import { formatDuration } from './toolRenderers/ToolCallCard';
import { ToolEvidencePreview } from './toolRenderers/ToolEvidencePreview';
import { errorSummary, useToolStatus, type ToolStatus } from './toolRenderers/toolStatus';

const STATUS_META: Record<
  ToolStatus,
  { Icon: ComponentType<{ className?: string; 'aria-label'?: string }>; label: string; cls: string }
> = {
  running: { Icon: Loader2, label: '运行中', cls: 'text-info animate-spin' },
  waiting: { Icon: Loader2, label: '等待审批', cls: 'text-warning animate-spin' },
  success: { Icon: CheckCircle2, label: '完成', cls: 'text-success' },
  error: { Icon: XCircle, label: '失败', cls: 'text-error' },
  aborted: { Icon: Ban, label: '已中止', cls: 'text-muted' },
};

/** P2-O: 草稿参数预览保留的尾部字符数（store 侧 tail 上限 2000）。 */
const STREAMING_ARGS_PREVIEW_CHARS = 240;

interface GenericToolCardProps {
  tc: ToolCall;
  /** 工具在消息内的序号（插件归属 testid 兼容既有命名）。 */
  index: number;
  sessionId?: string;
  /** 会改工作区文件的工具 → 内联 diff 卡片。 */
  changePaths?: string[];
  pluginOwner?: string | null;
  /** 附加内容（产物 chips / 富媒体等，由 Message 构造）。 */
  extras?: ReactNode;
  onBlockedAction?: (action: BlockedAction) => void;
}

export function GenericToolCard({
  tc,
  index,
  sessionId,
  changePaths = [],
  pluginOwner,
  extras,
  onBlockedAction,
}: GenericToolCardProps) {
  const { t } = useI18n();
  const status = useToolStatus(tc);
  const meta = STATUS_META[status];
  const StatusIcon = meta.Icon;
  // P1-1：结构化展示信封 + 类型化错误（code → i18n 标签 / retryable）。
  const envelope = parseToolCallEnvelope(tc);
  const typedError = envelope.error;
  const displaySummary = envelope.display?.summary ?? null;
  const isBlocked = Boolean(tc.metadata?.blockReason);
  const hasImage = Boolean(tc.metadata?.imageData);
  const durationLabel = tc.durationMs != null ? formatDuration(tc.durationMs) : null;
  // 被拦截的工具由 BlockedCard 承载可读原因，头部不再重复错误摘要。
  const failure = isBlocked ? null : errorSummary(tc);
  // P2-O (2026-12-15): 流式参数草稿预览（tool_call_delta 驱动的 ACTING 前中间态）
  const isDraft = tc.streamingArgs !== undefined;
  const streamingArgsText = tc.streamingArgs ?? '';
  const draftPreview = streamingArgsText.slice(-STREAMING_ARGS_PREVIEW_CHARS);
  const draftTruncated = streamingArgsText.length > STREAMING_ARGS_PREVIEW_CHARS;

  return (
    <div className="flex flex-col gap-1.5 rounded border border-border bg-bg-subtle text-ui-sm">
      <div className="flex flex-wrap items-center gap-1.5 px-2 py-1.5">
        <StatusIcon
          data-testid="tool-status"
          aria-label={meta.label}
          className={`w-3 h-3 shrink-0 ${meta.cls}`}
        />
        <Wrench className="w-3 h-3 text-primary shrink-0" />
        <ToolCallTitle name={tc.name} args={tc.args} />
        <span className="font-mono text-ui-xs text-muted">{tc.name}</span>
        {isDraft && (tc.streamingArgsLength ?? 0) > 0 && (
          <span
            className="text-ui-2xs tabular-nums text-muted shrink-0"
            data-testid="tool-streaming-args-length"
          >
            已生成 {tc.streamingArgsLength} 字符
          </span>
        )}
        {durationLabel && (
          <span
            data-testid="tool-duration"
            className="text-ui-2xs tabular-nums text-muted shrink-0"
          >
            {durationLabel}
          </span>
        )}
        {failure && (
          <span
            className="text-ui-2xs text-error truncate max-w-[160px] shrink-0"
            title={failure}
            data-testid="tool-error-summary"
          >
            {failure}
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
        {displaySummary && (
          <span data-testid="tool-display-summary" className="text-ui-2xs text-text-muted shrink-0">
            {displaySummary}
          </span>
        )}
        {pluginOwner ? (
          <span
            className="text-ui-xs text-muted shrink-0"
            data-testid={`tool-call-plugin-owner-${index}`}
          >
            {t('permission.from_plugin')}: {pluginOwner}
          </span>
        ) : null}
      </div>
      {changePaths.length > 0 && sessionId ? (
        <FileChangeCards sessionId={sessionId} paths={changePaths} />
      ) : null}
      {isBlocked && (
        <BlockedCard
          blockReason={tc.metadata!.blockReason!}
          blockedUrl={tc.metadata?.blockedUrl}
          suggestedActions={tc.metadata?.suggestedActions}
          errorMessage={typeof tc.result === 'string' ? tc.result : undefined}
          onAction={onBlockedAction}
        />
      )}
      {!isBlocked && tc.result !== undefined && tc.result !== '' && !hasImage && (
        <div className="px-2 pb-1.5">
          <ToolEvidencePreview tc={tc} status={status} />
        </div>
      )}
      {/* P2-O: 参数生成中的草稿预览 —— 尾部 N 字符、等宽、限高 */}
      {isDraft && draftPreview.length > 0 && (
        <div className="px-2 pb-1.5" data-testid="tool-streaming-args">
          <pre className="m-0 max-h-24 overflow-hidden whitespace-pre-wrap break-all rounded bg-surface px-1.5 py-1 font-mono text-ui-2xs text-muted">
            {draftTruncated ? '…' : ''}
            {draftPreview}
          </pre>
        </div>
      )}
      {extras}
    </div>
  );
}
