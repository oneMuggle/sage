import clsx from 'clsx';
import type { HTMLAttributes } from 'react';

/**
 * Badge 组件 (2026-09-25)
 *
 * 简单的标签组件，用于显示状态、分类等信息。
 * 2026-12-31 UI 去杂乱 P1 批次 B：变体类名从引用不存在的 token
 * （primary-foreground / destructive 等）改为 tailwind.config.js 合法语义 token，
 * 并补齐 success / warning / info 语义词表。
 */

type BadgeVariant =
  | 'default'
  | 'secondary'
  | 'outline'
  | 'destructive' // 兼容旧名（语义 = error）
  | 'success'
  | 'warning'
  | 'info';

export interface BadgeProps extends HTMLAttributes<HTMLSpanElement> {
  /** 变体样式 */
  variant?: BadgeVariant;
}

const VARIANT_CLASSES: Record<BadgeVariant, string> = {
  default: 'bg-primary/10 text-primary',
  secondary: 'bg-bg-muted text-text-secondary',
  outline: 'border border-border text-text',
  destructive: 'bg-error/10 text-error',
  success: 'bg-success/10 text-success',
  warning: 'bg-warning/10 text-warning',
  info: 'bg-info/10 text-info',
};

export function Badge({ className, variant = 'default', ...props }: BadgeProps) {
  return (
    <span
      className={clsx(
        'inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium transition-colors',
        VARIANT_CLASSES[variant],
        className,
      )}
      {...props}
    />
  );
}

// eslint-disable-next-line react-refresh/only-export-components
export function formatBadgeVariantSummary(
  variant: BadgeProps['variant'] = 'default',
): string {
  const resolved = variant ?? 'default';
  return `variant=${resolved} · pill=true`;
}

// eslint-disable-next-line react-refresh/only-export-components
export function formatBadgeVariantJson(
  variant: BadgeProps['variant'] = 'default',
): string {
  const resolved = variant ?? 'default';
  return JSON.stringify({
    variant: resolved,
    pill: true,
  });
}
// eslint-disable-next-line react-refresh/only-export-components
export function auditBadgeGovernance(): string {
  return JSON.stringify({
    module: 'ui-badge',
    phase: 'P184',
    audited: true,
  });
}
