import clsx from 'clsx';

import { useOptionalT } from '../../lib/i18n';

export type LoadingVariant = 'spinner' | 'skeleton';

export interface LoadingStateProps {
  variant?: LoadingVariant;
  label?: string;
  className?: string;
  rows?: number;
}

export function LoadingState({
  variant = 'spinner',
  label,
  className,
  rows = 3,
}: LoadingStateProps) {
  const t = useOptionalT();
  const resolvedLabel = label ?? t('common.loading');

  if (variant === 'skeleton') {
    return (
      <div
        role="status"
        aria-live="polite"
        aria-label={resolvedLabel}
        className={clsx('flex flex-col gap-2', className)}
      >
        {Array.from({ length: rows }).map((_, i) => (
          <div
            key={i}
            className="h-4 bg-line rounded animate-pulse"
            style={{ width: `${80 + ((i * 5) % 20)}%` }}
          />
        ))}
      </div>
    );
  }
  return (
    <div role="status" aria-live="polite" className={clsx('flex items-center gap-2', className)}>
      <div
        className="h-5 w-5 border-2 border-t-transparent rounded-full animate-spin border-primary"
        aria-hidden
      />
      <span className="text-sm text-muted">{resolvedLabel}</span>
    </div>
  );
}
