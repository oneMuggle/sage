// 纯展示小件模块：组件与筛选常量/纯函数故意同文件导出。
/* eslint-disable react-refresh/only-export-components */
/** MemoryBrowser 的纯展示小件（2026-12-10 抽出，保持组件 <800 行）。 */
import type { Memory } from '../../shared/api';

/**
 * P4: 低质量候选的分位预算 —— 只清理库内最差 10%（与绝对阈值取交集），
 * 让清理数量随库规模自适应，避免绝对阈值在库膨胀后标出大量中等记忆。
 */
export const QUALITY_CANDIDATE_BOTTOM_RATIO = 0.1;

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
export function resolveSelectableType(memory: Memory): 'episodic' | 'semantic' | 'working' | null {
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

// P2: 筛选轴类型与文案抽至此处，MemoryBrowser 保持 <800 行。
export type MemoryFilter =
  | 'all'
  | 'long_term'
  | 'episodic'
  | 'semantic'
  | 'working'
  | 'session_summary'
  | 'archived';
// P1 (spec §4.3 scope 轴): 作用域筛选为纯前端过滤。
export type ScopeFilter = 'all' | 'user' | 'project' | 'global';

export const FILTER_LABELS: Record<MemoryFilter, string> = {
  all: '全部',
  long_term: '长期记忆',
  episodic: '情景记忆',
  semantic: '语义记忆',
  working: '工作记忆',
  session_summary: '会话摘要',
  archived: '已归档',
};

export const SCOPE_FILTER_LABELS: Record<ScopeFilter, string> = {
  all: '全部作用域',
  user: '用户',
  project: '项目',
  global: '全局',
};
