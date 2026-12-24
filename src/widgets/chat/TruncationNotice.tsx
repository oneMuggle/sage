// 对话阅读体验 B2（docs/mcp-chat-reading-nav-optimization.md §10.4）：回答因触达
// 输出上限被截断时的提示；是会话最后一条消息时附带「继续生成」。
// 2026-12-24: 首字后流中断（后端落库/前端本地标记 finish_reason="interrupted"）
// 复用同一提示条：展示「生成中断」文案 + 同一「继续生成」按钮。
import { AlertTriangle } from 'lucide-react';

import { useI18n } from '../../shared/lib/i18n';

/** OpenAI 风格为 length；个别兼容端点透传厂商原值 max_tokens */
const TRUNCATED_REASONS = new Set(['length', 'max_tokens']);
/** 首字后流中断（LLM 连接中断/超时等）——正文不完整但可续写 */
const INTERRUPTED_REASON = 'interrupted';

interface TruncationNoticeProps {
  finishReason?: string | null;
  /** 提供时显示「继续生成」按钮（仅会话最后一条消息） */
  onContinue?: () => void;
}

export function TruncationNotice({ finishReason, onContinue }: TruncationNoticeProps) {
  const { t } = useI18n();
  const isInterrupted = finishReason === INTERRUPTED_REASON;
  const isTruncated = !!finishReason && TRUNCATED_REASONS.has(finishReason);
  if (!isInterrupted && !isTruncated) return null;
  return (
    <div
      className="flex items-center gap-2 mt-1 text-ui-2xs text-warning"
      data-testid={isInterrupted ? 'message-interrupted' : 'message-truncated'}
    >
      <AlertTriangle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
      <span>{t(isInterrupted ? 'chat.interrupted_notice' : 'chat.truncated_notice')}</span>
      {onContinue && (
        <button
          type="button"
          onClick={onContinue}
          className="px-2 py-0.5 rounded border border-border text-text-secondary hover:bg-bg-hover"
          data-testid="continue-generating"
        >
          {t('chat.continue_generating')}
        </button>
      )}
    </div>
  );
}

export interface TruncationNoticeAuditInput {
  originalCharCount: number;
  displayedCharCount: number;
  canExpand: boolean;
}

export interface TruncationNoticeAuditReport {
  originalCharCount: number;
  displayedCharCount: number;
  omittedCharCount: number;
  canExpand: boolean;
  healthy: boolean;
  issueCodes: string[];
}

// eslint-disable-next-line react-refresh/only-export-components
export function evaluateTruncationNoticeAudit(
  input: TruncationNoticeAuditInput,
): TruncationNoticeAuditReport {
  const originalCharCount = Math.max(0, Math.trunc(input.originalCharCount));
  const displayedCharCount = Math.max(0, Math.trunc(input.displayedCharCount));
  const omittedCharCount = Math.max(0, originalCharCount - displayedCharCount);
  const issueCodes: string[] = [];

  if (displayedCharCount >= originalCharCount) {
    issueCodes.push('non_truncated_content_notice');
  }
  if (!input.canExpand && omittedCharCount > 0) {
    issueCodes.push('truncated_content_not_expandable');
  }

  return {
    originalCharCount,
    displayedCharCount,
    omittedCharCount,
    canExpand: Boolean(input.canExpand),
    healthy: issueCodes.length === 0,
    issueCodes,
  };
}

// eslint-disable-next-line react-refresh/only-export-components
export function exportTruncationNoticeAuditJson(input: TruncationNoticeAuditInput): string {
  return JSON.stringify(evaluateTruncationNoticeAudit(input));
}
