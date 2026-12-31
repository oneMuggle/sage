import clsx from 'clsx';

import { useOptionalT } from '../../lib/i18n';

export interface ErrorStateProps {
  title?: string;
  message: string;
  onRetry?: () => void;
  retryLabel?: string;
  className?: string;
}

export function ErrorState({ title, message, onRetry, retryLabel, className }: ErrorStateProps) {
  const t = useOptionalT();

  return (
    <div
      role="alert"
      aria-live="assertive"
      className={clsx(
        'flex flex-col items-center gap-3 p-6 rounded-lg border',
        'bg-error/5 border-error/30 text-text',
        className,
      )}
    >
      <div className="text-2xl" aria-hidden>
        ⚠️
      </div>
      <h2 className="text-lg font-semibold">{title ?? t('common.error_title')}</h2>
      <p className="text-sm text-center max-w-md">{message}</p>
      {onRetry && (
        <button
          type="button"
          onClick={onRetry}
          className="mt-2 px-4 py-2 rounded-md bg-error text-text-inverse hover:bg-error/90 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-error"
        >
          {retryLabel ?? t('common.retry')}
        </button>
      )}
    </div>
  );
}
