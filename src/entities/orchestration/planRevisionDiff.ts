/**
 * 计划修订 diff —— 相邻两版计划快照的任务增/删/改（2026-12-06，M3）。
 *
 * 后端 `GET /runs/{run_id}/plan/revisions` 返回的 `plan` 可能是解析后的对象，
 * 也可能是原样 JSON 字符串（解析失败）。本模块只做纯计算，不触网络。
 */

export interface PlanTaskSnapshot {
  /** 任务键：优先 task_id，缺失时退化为 `@<index>`（旧手工计划可能无 id）。 */
  key: string;
  task_id?: string;
  goal?: string;
  agent_id?: string;
  depends_on: string[];
}

export interface PlanRevisionDiff {
  /** 任一侧不可解析（如后端原样返回字符串）时为 true，其余字段为空。 */
  unparseable: boolean;
  /** 新增任务的 key 列表。 */
  added: string[];
  /** 删除任务的 key 列表。 */
  removed: string[];
  /** 既有任务但 goal/agent_id/depends_on 发生变化的 key 列表。 */
  changed: string[];
}

const EMPTY_DIFF: PlanRevisionDiff = {
  unparseable: false,
  added: [],
  removed: [],
  changed: [],
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function normalizeDependsOn(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((v): v is string => typeof v === 'string').sort();
}

/**
 * 从 plan 快照提取任务列表。
 *
 * - `null`（无上一版）→ 空列表；
 * - 非对象/数组（原样字符串等）→ `null`（不可解析）；
 * - 对象无 `tasks` 数组 → 空列表。
 */
export function extractPlanTasks(plan: unknown): PlanTaskSnapshot[] | null {
  if (plan === null || plan === undefined) return [];
  if (!isRecord(plan)) return null;
  const tasks = plan.tasks;
  if (!Array.isArray(tasks)) return [];

  return tasks.map((task, index) => {
    if (!isRecord(task)) {
      return { key: `@${index}`, depends_on: [] };
    }
    const taskId = typeof task.task_id === 'string' ? task.task_id : undefined;
    return {
      key: taskId ?? `@${index}`,
      task_id: taskId,
      goal: typeof task.goal === 'string' ? task.goal : undefined,
      agent_id: typeof task.agent_id === 'string' ? task.agent_id : undefined,
      depends_on: normalizeDependsOn(task.depends_on),
    };
  });
}

function sameTask(prev: PlanTaskSnapshot, next: PlanTaskSnapshot): boolean {
  return (
    prev.goal === next.goal &&
    prev.agent_id === next.agent_id &&
    prev.depends_on.join(' ') === next.depends_on.join(' ')
  );
}

/** 计算相邻两版计划的差异；任一侧不可解析时返回 `unparseable=true`。 */
export function diffPlanRevisions(prevPlan: unknown, nextPlan: unknown): PlanRevisionDiff {
  const prevTasks = extractPlanTasks(prevPlan);
  const nextTasks = extractPlanTasks(nextPlan);
  if (prevTasks === null || nextTasks === null) {
    return { ...EMPTY_DIFF, unparseable: true };
  }

  const prevByKey = new Map(prevTasks.map((task) => [task.key, task]));
  const nextByKey = new Map(nextTasks.map((task) => [task.key, task]));

  const added: string[] = [];
  const removed: string[] = [];
  const changed: string[] = [];

  for (const [key, nextTask] of nextByKey) {
    const prevTask = prevByKey.get(key);
    if (!prevTask) {
      added.push(key);
    } else if (!sameTask(prevTask, nextTask)) {
      changed.push(key);
    }
  }
  for (const key of prevByKey.keys()) {
    if (!nextByKey.has(key)) removed.push(key);
  }

  return { unparseable: false, added, removed, changed };
}
