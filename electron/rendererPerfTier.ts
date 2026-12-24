// electron/rendererPerfTier.ts
/**
 * rendererPerfTier — 渲染性能档 argv 约定（2026-12-24，§248）。
 *
 * 主进程 GPU 决策为「软件渲染」（hardwareAcceleration=false：legacy Windows
 * 默认 / SAGE_DISABLE_GPU / 安全模式·compat L1+ / unclean 自动回落 / 设置页
 * 关闭）时，经 webPreferences.additionalArguments 向 renderer 注入
 * `--sage-perf-tier=software`（与 demoMode 的 `--sage-demo-mode=1` 同机制）。
 * preload 读 argv 暴露 window.electronAPI.perfTier；renderer 入口在首帧前设置
 * html[data-perf='software']，index.css 据此关闭 backdrop-filter、持续动画并
 * 启用消息项 content-visibility。
 *
 * 本模块不依赖 Electron，便于单测。
 */

export const PERF_TIER_SOFTWARE_ARG = '--sage-perf-tier=software';
export const DEMO_MODE_ARG = '--sage-demo-mode=1';

export type RendererPerfTier = 'software' | 'hardware';

/** 组合 additionalArguments（demoMode + 软件渲染档）；都为空返回 {}（不设该属性）。 */
export function buildRendererAdditionalArguments(
  demoMode: boolean,
  hardwareAcceleration: boolean,
): { additionalArguments?: string[] } {
  const args: string[] = [];
  if (demoMode) args.push(DEMO_MODE_ARG);
  if (!hardwareAcceleration) args.push(PERF_TIER_SOFTWARE_ARG);
  return args.length > 0 ? { additionalArguments: args } : {};
}

/** preload 端解析：argv 含 --sage-perf-tier=software → 'software'，否则 'hardware'。 */
export function parseRendererPerfTier(argv: readonly string[]): RendererPerfTier {
  return argv.includes(PERF_TIER_SOFTWARE_ARG) ? 'software' : 'hardware';
}
