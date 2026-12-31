import { toast } from 'sonner';

/**
 * 统一通知封装（2026-12-31，UI 去杂乱 P1 批次 B）。
 *
 * 新通知一律走本模块，不再直接 `import { toast } from 'sonner'`
 * （存量迁移由 `src/__tests__/notifyGuard.guard.test.ts` 棘轮兜底）：
 * - 四档语义 tone：success / error / info / warning
 * - `dedupeKey` 映射 sonner 的 `id`：同键提示互相替换，避免重复堆叠
 * - `description` / `duration` 透传；未传的键不出现在 options 里
 * - `MAX_VISIBLE_TOASTS` 同屏可见上限（ToastProvider 与本模块共用单一来源）
 */

export type NotifyTone = 'success' | 'error' | 'info' | 'warning';

export interface NotifyOptions {
  /** 同键提示互相替换（sonner id 机制），避免同错重复堆叠 */
  dedupeKey?: string;
  description?: string;
  duration?: number;
}

/** 同屏最多可见 toast 数（ToastProvider 与 notify 共用单一来源） */
export const MAX_VISIBLE_TOASTS = 4;

export interface Notify {
  success(message: string, options?: NotifyOptions): string | number;
  error(message: string, options?: NotifyOptions): string | number;
  info(message: string, options?: NotifyOptions): string | number;
  warning(message: string, options?: NotifyOptions): string | number;
}

function emitNotify(
  tone: NotifyTone,
  message: string,
  options: NotifyOptions = {},
): string | number {
  const sonnerOptions: { id?: string; description?: string; duration?: number } = {};
  if (options.dedupeKey) sonnerOptions.id = options.dedupeKey;
  if (options.description !== undefined) sonnerOptions.description = options.description;
  if (options.duration !== undefined) sonnerOptions.duration = options.duration;
  return toast[tone](message, sonnerOptions);
}

export const notify: Notify = {
  success: (message, options) => emitNotify('success', message, options),
  error: (message, options) => emitNotify('error', message, options),
  info: (message, options) => emitNotify('info', message, options),
  warning: (message, options) => emitNotify('warning', message, options),
};
