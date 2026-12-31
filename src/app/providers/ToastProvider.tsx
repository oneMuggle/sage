import { Toaster as SonnerToaster } from 'sonner';

import { MAX_VISIBLE_TOASTS } from '../../shared/lib/notify';

import { useTheme } from './useTheme';

/**
 * 顶层 Toast 容器。订阅当前主题，让 toast 颜色随 light/dark 切换。
 *
 * 业务侧调用：import { notify } from 'shared/lib/notify'; notify.success('保存成功')
 * （不要再直接 import 'sonner' —— 见 notifyGuard.guard.test.ts）
 */
export function ToastProvider() {
  const { resolved } = useTheme();
  return (
    <SonnerToaster
      theme={resolved}
      position="top-right"
      richColors
      closeButton
      duration={4000}
      visibleToasts={MAX_VISIBLE_TOASTS}
    />
  );
}
// eslint-disable-next-line react-refresh/only-export-components
export function formatToastProviderSummary(
  theme: 'light' | 'dark' = 'light',
  durationMs = 4000,
): string {
  const safeDuration = Math.max(0, Math.trunc(durationMs));
  return `theme=${theme} · position=top-right · durationMs=${safeDuration}`;
}

// eslint-disable-next-line react-refresh/only-export-components
export function formatToastProviderJson(
  theme: 'light' | 'dark' = 'light',
  durationMs = 4000,
): string {
  return JSON.stringify({
    theme,
    position: 'top-right',
    richColors: true,
    closeButton: true,
    durationMs: Math.max(0, Math.trunc(durationMs)),
  });
}

// eslint-disable-next-line react-refresh/only-export-components
export function auditToastProviderGovernance(
  state: {
    maxToasts?: number;
    durationMs?: number;
  } = {},
): {
  module: 'src/app/providers/ToastProvider.tsx';
  phase: 'P151';
  maxToasts: number;
  durationMs: number;
  healthy: boolean;
} {
  const maxToasts =
    typeof state.maxToasts === 'number' && Number.isFinite(state.maxToasts)
      ? Math.max(1, Math.min(20, Math.trunc(state.maxToasts)))
      : MAX_VISIBLE_TOASTS;
  const durationMs =
    typeof state.durationMs === 'number' && Number.isFinite(state.durationMs)
      ? Math.max(1000, Math.min(30000, Math.round(state.durationMs)))
      : 4000;
  return {
    module: 'src/app/providers/ToastProvider.tsx',
    phase: 'P151',
    maxToasts,
    durationMs,
    healthy: maxToasts >= 1 && durationMs >= 1000 && durationMs <= 30000,
  };
}
