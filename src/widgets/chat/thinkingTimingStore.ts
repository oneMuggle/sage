/**
 * 思考耗时内存缓存：reasoning 内容哈希 → 最终耗时 ms。
 *
 * 流结束后消息 id 被服务端替换、Message 重挂载，组件局部计时会丢；
 * 以终态 reasoning 的 thinkingExpansionKey 为键缓存耗时即可在重挂载后恢复
 * （与 thinkingExpansionStore 同一套键）。页面刷新后无缓存 → 不显示耗时。
 */

const finalDurations = new Map<string, number>();

export function formatThinkingDurationMs(ms: number): string {
  if (!Number.isFinite(ms) || ms < 1000) return '';
  return `${Math.round(ms / 1000)}s`;
}

export function recordThinkingDuration(key: string, ms: number): void {
  if (!Number.isFinite(ms) || ms <= 0) return;
  finalDurations.set(key, ms);
}

export function getThinkingDuration(key: string): number | null {
  return finalDurations.get(key) ?? null;
}

export function clearThinkingDurations(): void {
  finalDurations.clear();
}
