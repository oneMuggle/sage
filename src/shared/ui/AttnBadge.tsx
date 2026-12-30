import clsx from 'clsx';

import { fillTemplate } from '../lib/fillTemplate';
import { useOptionalT } from '../lib/i18n';

export interface AttnBadgeProps {
  /** 待处理数量;<= 0 或非有限数时不渲染 */
  count: number;
  /** tooltip / 无障碍标签覆盖;默认由 i18n 生成（`{count} 项待处理`） */
  title?: string;
  className?: string;
}

/** 超过此数量折叠显示为 "99+" */
export const ATTN_BADGE_MAX_DISPLAY = 99;

export function AttnBadge({ count, title, className }: AttnBadgeProps) {
  const t = useOptionalT();

  if (!Number.isFinite(count) || count <= 0) {
    return null;
  }
  const resolvedTitle = title ?? fillTemplate(t('attn.pending_count'), { count: String(count) });
  const capped = count > ATTN_BADGE_MAX_DISPLAY;
  return (
    <span
      role="status"
      aria-label={resolvedTitle}
      title={resolvedTitle}
      className={clsx(
        'inline-flex items-center justify-center min-w-[16px] h-4 px-1 rounded-full',
        'bg-accent text-text-inverse text-ui-xs font-semibold leading-none flex-shrink-0',
        className,
      )}
    >
      {capped ? `${ATTN_BADGE_MAX_DISPLAY}+` : count}
    </span>
  );
}
