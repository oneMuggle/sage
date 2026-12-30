/**
 * 上下文占用指标共享常量与格式化（P0-5）：
 * 阈值与 formatTokens 的单一来源，供 ContextMeter / SessionUsageBadge /
 * SessionModelPicker 共用，避免三处各自维护。
 */

/** 占用率 → 注意档位（≥70% 警告色） */
export const CONTEXT_WARN_RATIO = 0.7;

/** 占用率 → 错误档位（≥90% 临近压缩/截断） */
export const CONTEXT_ERROR_RATIO = 0.9;

export function formatTokens(total: number): string {
  if (total >= 1_000_000) return `${(total / 1_000_000).toFixed(1)}M`;
  if (total >= 1_000) return `${(total / 1_000).toFixed(1)}k`;
  return String(total);
}
