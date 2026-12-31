import clsx from 'clsx';
import { AlertCircle, AlertTriangle, CheckCircle2, Info } from 'lucide-react';
import type { ReactNode } from 'react';

/**
 * Notice 统一提示横幅（2026-12-31，UI 去杂乱 P1 批次 B）。
 *
 * 四档语义 tone：info / warning / error / success，全部使用语义 token
 * （border-<tone>/40 + bg-<tone>/5），替代散落的原生调色板 alert div。
 * error 档 role="alert"，其余 role="status"。
 */

export type NoticeTone = 'info' | 'warning' | 'error' | 'success';

export interface NoticeProps {
  /** 语义档位，默认 'info' */
  tone?: NoticeTone;
  children: ReactNode;
  /** 自定义图标；false 隐藏默认图标 */
  icon?: ReactNode | false;
  /** 右侧动作区（如重试按钮） */
  actions?: ReactNode;
  className?: string;
}

const TONE_CONTAINER: Record<NoticeTone, string> = {
  info: 'border-info/40 bg-info/5',
  warning: 'border-warning/40 bg-warning/5',
  error: 'border-error/40 bg-error/5',
  success: 'border-success/40 bg-success/5',
};

const TONE_ICON: Record<NoticeTone, ReactNode> = {
  info: <Info aria-hidden className="mt-0.5 h-4 w-4 shrink-0 text-info" />,
  warning: <AlertTriangle aria-hidden className="mt-0.5 h-4 w-4 shrink-0 text-warning" />,
  error: <AlertCircle aria-hidden className="mt-0.5 h-4 w-4 shrink-0 text-error" />,
  success: <CheckCircle2 aria-hidden className="mt-0.5 h-4 w-4 shrink-0 text-success" />,
};

export function Notice({
  tone = 'info',
  children,
  icon,
  actions,
  className,
}: NoticeProps) {
  return (
    <div
      role={tone === 'error' ? 'alert' : 'status'}
      data-tone={tone}
      className={clsx(
        'flex items-start gap-2 rounded-md border px-3 py-2 text-sm text-text',
        TONE_CONTAINER[tone],
        className,
      )}
    >
      {icon !== false && (icon ?? TONE_ICON[tone])}
      <div className="min-w-0 flex-1">{children}</div>
      {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
    </div>
  );
}
