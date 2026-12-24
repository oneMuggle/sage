// src/shared/lib/perfTier.ts
/**
 * 渲染性能档（2026-12-24，§248）。
 *
 * 主进程 GPU 决策为软件渲染（hardwareAcceleration=false）时经
 * webPreferences.additionalArguments 注入 `--sage-perf-tier=software`，
 * preload 读 argv 暴露 `window.electronAPI.perfTier`。本模块在首帧前把
 * software 档写入 `html[data-perf='software']`，index.css 据此关闭
 * backdrop-filter、持续动画/过渡，并给消息项启用 content-visibility。
 * 硬件档 / web 端不设属性（无副作用）。
 */
export type RendererPerfTier = 'software' | 'hardware';

export interface PerfTierApiLike {
  perfTier?: string;
}

export function resolveRendererPerfTier(api?: PerfTierApiLike | null): RendererPerfTier {
  return api?.perfTier === 'software' ? 'software' : 'hardware';
}

export function applyRendererPerfTier(
  root: HTMLElement | null | undefined,
  tier: RendererPerfTier,
): void {
  if (!root) return;
  if (tier === 'software') root.dataset.perf = 'software';
  else delete root.dataset.perf;
}

/**
 * 入口调用：解析 electronAPI.perfTier 并写入 html[data-perf]。
 * web 端（无 electronAPI）→ 'hardware'（不设属性）。
 */
export function initRendererPerfTier(
  doc: Pick<Document, 'documentElement'> | undefined = typeof document !== 'undefined'
    ? document
    : undefined,
  api: PerfTierApiLike | null | undefined = typeof window !== 'undefined'
    ? (window as unknown as { electronAPI?: PerfTierApiLike }).electronAPI
    : undefined,
): RendererPerfTier {
  const tier = resolveRendererPerfTier(api);
  applyRendererPerfTier(doc?.documentElement ?? null, tier);
  return tier;
}
