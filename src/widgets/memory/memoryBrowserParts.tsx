/** MemoryBrowser 的纯展示小件（2026-12-10 抽出，保持组件 <800 行）。 */
import type { Memory } from '../../shared/api';

export function StatCard({
  value,
  label,
  variant = 'neutral',
}: {
  value: number;
  label: string;
  /** Task 4.4 起:error 变体用于低质量等告警类指标。 */
  variant?: 'neutral' | 'error';
}) {
  const bg = variant === 'error' ? 'bg-error/10 border-error/30' : 'bg-surface border-border';
  const fg = variant === 'error' ? 'text-error' : 'text-text';
  return (
    <div className={`flex-1 p-3.5 border border-border rounded-radius-sm ${bg}`}>
      <div className={`text-xl font-bold font-mono ${fg}`}>{value}</div>
      <div className="text-xs text-muted mt-1">{label}</div>
    </div>
  );
}

/** Task 4.3: 批量删除只支持 MemoryManager.delete_memory 有路由的三类。 */
export function resolveSelectableType(
  memory: Memory,
): 'episodic' | 'semantic' | 'working' | null {
  const t = memory.memory_type;
  if (t === 'episodic' || t === 'semantic' || t === 'working') return t;
  const s = memory.source ?? memory.layer;
  if (s === 'episodic' || s === 'semantic' || s === 'working') return s;
  return null;
}

export function truncate(s: string, max: number): string {
  if (s.length <= max) return s;
  return `${s.slice(0, max - 1)}…`;
}
