import clsx from 'clsx';
import type { ReactNode } from 'react';

/**
 * EmptyState 统一空态占位（2026-12-31，UI 去杂乱 P1 批次 B）。
 *
 * 替代散落的「暂无…」占位文本 div；compact 为侧栏/浮层里的紧凑档。
 */

export interface EmptyStateProps {
  title: string;
  description?: string;
  /** 可选前置图标（如 lucide 图标元素） */
  icon?: ReactNode;
  /** 可选动作区（按钮/链接） */
  action?: ReactNode;
  /** 紧凑档：用于侧栏、弹层等小空间 */
  compact?: boolean;
  className?: string;
}

export function EmptyState({
  title,
  description,
  icon,
  action,
  compact = false,
  className,
}: EmptyStateProps) {
  return (
    <div
      className={clsx(
        'flex flex-col items-center justify-center gap-1 text-center text-text-muted',
        compact ? 'px-3 py-4 text-xs' : 'px-6 py-8 text-sm',
        className,
      )}
    >
      {icon}
      <p className="font-medium text-text-secondary">{title}</p>
      {description && <p>{description}</p>}
      {action && <div className="mt-2">{action}</div>}
    </div>
  );
}
