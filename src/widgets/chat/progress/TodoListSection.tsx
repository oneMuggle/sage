// src/widgets/chat/progress/TodoListSection.tsx
// P1 todo 接线 (2026-08-21): agent 自维护任务清单卡片。
// 数据源 = todo_snapshot SSE 全量快照（store.todos）。
// 2026-11-02 进度面板优化: 移除编排计划镜像（`taskBoard.plan`）——
// 编排计划此前与 TaskTreeSection 同源同数据，在同一视图里重复渲染两遍；
// 现由「任务」子视图的 TaskTreeSection 统一承载。
import type { TodoItem } from '../../../shared/api';

const GLYPH: Record<TodoItem['status'], string> = {
  pending: '○',
  in_progress: '◐',
  completed: '☑',
};

interface TodoListSectionProps {
  todos: TodoItem[];
}

/** P2（2026-12-18）：未完成条目尚未满足的 depends_on 依赖（按 content 匹配）。 */
function unmetDependencies(item: TodoItem, todos: TodoItem[]): string[] {
  const deps = item.depends_on;
  if (!deps || deps.length === 0 || item.status === 'completed') return [];
  // 与后端 unmet_dependencies 同口径：content 先 trim，重复 content 取首次出现。
  const statusByContent = new Map<string, string>();
  for (const t of todos) {
    const content = (t.content ?? '').trim();
    if (content && !statusByContent.has(content)) statusByContent.set(content, t.status);
  }
  const own = (item.content ?? '').trim();
  const unmet: string[] = [];
  for (const dep of deps) {
    const ref = typeof dep === 'string' ? dep.trim() : '';
    if (!ref || ref === own || statusByContent.get(ref) === 'completed') continue;
    if (unmet.includes(ref)) continue;
    unmet.push(ref);
  }
  return unmet;
}

export function TodoListSection({ todos }: TodoListSectionProps) {
  if (todos.length === 0) return null;
  const done = todos.filter((t) => t.status === 'completed').length;

  return (
    <div className="space-y-1" data-testid="todo-list">
      <div className="flex items-center justify-between">
        <span className="text-xs font-medium text-text-secondary">任务清单</span>
        <div className="flex items-center gap-1.5">
          <span className="text-xs text-text-secondary" data-testid="todo-progress">
            {done}/{todos.length}
          </span>
        </div>
      </div>
      {todos.map((item, i) => (
        <div
          key={`${i}-${item.content}`}
          data-testid={`todo-item-${i}`}
          className="flex items-center gap-2 px-2 py-1 rounded text-xs bg-bg-hover"
        >
          <span className="w-4 text-center">{GLYPH[item.status]}</span>
          <span
            className={
              item.status === 'completed'
                ? 'text-text-muted line-through flex-1'
                : 'text-text-secondary flex-1'
            }
          >
            {item.content}
          </span>
          {item.status === 'in_progress' && item.activeForm && (
            <span className="text-primary shrink-0">{item.activeForm}</span>
          )}
          {(() => {
            const unmet = unmetDependencies(item, todos);
            if (unmet.length === 0) return null;
            const shown = unmet.slice(0, 3).join('、');
            return (
              <span
                data-testid={`todo-blocked-${i}`}
                className="text-warning text-ui-2xs shrink-0"
                title={`被阻塞：等待「${unmet.join('、')}」完成`}
              >
                阻塞：等待 {shown}
                {unmet.length > 3 ? '…' : ''}
              </span>
            );
          })()}
        </div>
      ))}
    </div>
  );
}
