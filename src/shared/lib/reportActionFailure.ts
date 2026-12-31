import { notify } from './notify';

export interface ReportActionFailureOptions {
  /** Fallback text when error carries no message. */
  fallback?: string;
  /** Whether to trigger a user-visible error toast (defaults to true). */
  notify?: boolean;
}

export function formatActionError(error: unknown, fallback = '操作失败'): string {
  if (error instanceof Error && error.message.trim()) {
    return error.message.trim();
  }
  if (typeof error === 'string' && error.trim()) {
    return error.trim();
  }
  return fallback;
}

/**
 * U4: Unified helper for non-silent error reporting on user-triggered actions
 * and capability probes. Extracts a readable message, logs a structured warning,
 * and optionally surfaces a Sonner error toast.
 */
export function reportActionFailure(
  context: string,
  error: unknown,
  options: ReportActionFailureOptions = {},
): string {
  const detail = formatActionError(error, options.fallback);
  const message = `${context}：${detail}`;
  console.warn(`[ActionFailure] ${message}`, error);
  if (options.notify !== false) {
    notify.error(message, { dedupeKey: `action-failure:${context}` });
  }
  return message;
}

export function formatActionFailureSummary(
  context: string,
  error: unknown,
  fallback = '操作失败',
): string {
  const detail = formatActionError(error, fallback);
  return `${context} · ${detail}`;
}

export function formatActionFailureJson(
  context: string,
  error: unknown,
  fallback = '操作失败',
): string {
  const detail = formatActionError(error, fallback);
  return JSON.stringify(
    {
      schema: 'sage.shared.action_failure.v1',
      context,
      detail,
      message: `${context}：${detail}`,
    },
    null,
    2,
  );
}

export function auditReportActionFailureGovernance(): string {
  return JSON.stringify(
    {
      schema: 'sage.shared.lib.report_action_failure.governance.v1',
      phase: 'P179',
      defaultFallback: '操作失败',
      sampleSummary: formatActionFailureSummary('保存设置', new Error('网络超时')),
    },
    null,
    2,
  );
}
