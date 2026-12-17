// src/widgets/chat/progress/swimlaneModel.ts
/**
 * swimlaneModel — 纯投影：canonical RunEvent 流 + 任务板快照 → agent×时间泳道模型。
 *
 * 数据源只读：不 fetch、不订阅、不改 store；组件层负责取数与渲染。
 * 容错原则：任何事件/快照字段缺失都降级（跳过该字段或该行），绝不抛异常。
 *
 * 行 = 一个子代理任务（task_id）；区间：
 *   - 任务区间：首个 task.started（或首个 task.step.started / hint.runningSince）→
 *     终态事件（task.succeeded/completed/failed/cancelled/skipped）或未闭合延伸到 now
 *   - 步骤区间：task.step.started → task.step.completed/failed（按 step_id 配对）
 *   - 等待区间：task.waiting_approval/waiting_input → task.started(resume) /
 *     task.approval_resolved / 终态 / 任务 end 收口
 */
import type { RunEvent } from '../../../shared/api/orchEvents';

import { formatElapsed } from './progressFormat';

export type SwimlaneRowStatus =
  | 'queued'
  | 'running'
  | 'waiting'
  | 'paused'
  | 'retrying'
  | 'blocked'
  | 'done'
  | 'failed'
  | 'cancelled'
  | 'skipped';

export type SwimlaneStepStatus = 'running' | 'done' | 'failed';

export interface SwimlaneStepSpan {
  stepId: string;
  name: string;
  start: number;
  end: number | null;
  status: SwimlaneStepStatus;
  preview?: string;
}

export interface SwimlaneWaitSpan {
  /** 'approval' | 'input'（来自 waiting_approval / waiting_input 事件类型）。 */
  kind: string;
  start: number;
  end: number | null;
}

export interface SwimlaneRow {
  taskId: string;
  agentId: string | null;
  /** 任务目标（可能为空串，组件回退显示 taskId）。 */
  label: string;
  status: SwimlaneRowStatus;
  start: number | null;
  end: number | null;
  steps: SwimlaneStepSpan[];
  waits: SwimlaneWaitSpan[];
}

export interface SwimlaneModel {
  rows: SwimlaneRow[];
  domainStart: number;
  domainEnd: number;
  /** 存在未闭合（start 有值、end 为 null）的行 → 组件启动 now ticker。 */
  hasRunning: boolean;
}

export interface SwimlaneTaskHint {
  task_id: string;
  agent_id?: string;
  goal?: string;
  status?: string;
  runningSince?: number;
  duration_ms?: number;
}

export interface SwimlanePct {
  left: number;
  width: number;
}

export interface SwimlaneTick {
  ts: number;
  pct: number;
  label: string;
}

export const MIN_SWIMLANE_DOMAIN_MS = 1000;

export const SWIMLANE_STATUS_LABEL: Record<SwimlaneRowStatus, string> = {
  queued: '排队中',
  running: '运行中',
  waiting: '等待中',
  paused: '已暂停',
  retrying: '重试中',
  blocked: '阻塞',
  done: '完成',
  failed: '失败',
  cancelled: '已取消',
  skipped: '已跳过',
};

const TERMINAL_EVENT_STATUS: Record<string, SwimlaneRowStatus> = {
  'task.succeeded': 'done',
  'task.completed': 'done',
  'task.failed': 'failed',
  'task.cancelled': 'cancelled',
  'task.skipped': 'skipped',
};

const LIFECYCLE_EVENT_STATUS: Record<string, SwimlaneRowStatus> = {
  'task.queued': 'queued',
  'task.started': 'running',
  'task.resumed': 'running',
  'task.retrying': 'retrying',
  'task.paused': 'paused',
  'task.blocked': 'blocked',
};

const HINT_STATUS: Record<string, SwimlaneRowStatus> = {
  queued: 'queued',
  running: 'running',
  paused: 'paused',
  done: 'done',
  failed: 'failed',
  cancelled: 'cancelled',
  skipped: 'skipped',
};

function isTerminalStatus(status: SwimlaneRowStatus): boolean {
  return status === 'done' || status === 'failed' || status === 'cancelled' || status === 'skipped';
}

function asString(value: unknown): string | undefined {
  return typeof value === 'string' && value.length > 0 ? value : undefined;
}

interface TaskDraft {
  taskId: string;
  agentId: string | null;
  label: string;
  /** 事件流给出的状态；null = 尚未见到状态型生命周期事件。 */
  eventStatus: SwimlaneRowStatus | null;
  /** 任务板快照状态（仅在事件流缺失或未见终态事件时参与仲裁）。 */
  hintStatus: SwimlaneRowStatus | null;
  start: number | null;
  end: number | null;
  steps: SwimlaneStepSpan[];
  waits: SwimlaneWaitSpan[];
}

function closeOpenWait(draft: TaskDraft, at: number): void {
  for (const wait of draft.waits) {
    if (wait.end === null) wait.end = at;
  }
}

function findOpenStep(draft: TaskDraft, stepId: string | undefined): SwimlaneStepSpan | undefined {
  for (let i = draft.steps.length - 1; i >= 0; i -= 1) {
    const step = draft.steps[i];
    if (step.end !== null) continue;
    if (stepId === undefined || step.stepId === stepId) return step;
  }
  return undefined;
}

export function buildSwimlaneModel(
  events: readonly RunEvent[],
  hints: readonly SwimlaneTaskHint[],
  now: number,
): SwimlaneModel {
  const drafts = new Map<string, TaskDraft>();
  const getDraft = (taskId: string): TaskDraft => {
    let draft = drafts.get(taskId);
    if (!draft) {
      draft = {
        taskId,
        agentId: null,
        label: '',
        eventStatus: null,
        hintStatus: null,
        start: null,
        end: null,
        steps: [],
        waits: [],
      };
      drafts.set(taskId, draft);
    }
    return draft;
  };

  // seq 升序处理（到达顺序通常已升序，这里显式排序防乱序输入）。
  const ordered = [...events].sort((a, b) => a.seq - b.seq);
  for (const event of ordered) {
    const taskId = event.entity?.task_id;
    if (!taskId) continue;
    const eventType = event.event_type;
    const payload = (event.payload ?? {}) as Record<string, unknown>;

    const isStepEvent =
      eventType === 'task.step.started' ||
      eventType === 'task.step.completed' ||
      eventType === 'task.step.failed';
    const isLifecycleEvent =
      isStepEvent ||
      TERMINAL_EVENT_STATUS[eventType] !== undefined ||
      LIFECYCLE_EVENT_STATUS[eventType] !== undefined ||
      eventType === 'task.waiting_approval' ||
      eventType === 'task.waiting_input' ||
      eventType === 'task.approval_resolved';
    if (!isLifecycleEvent) continue;

    const draft = getDraft(taskId);
    if (event.entity.agent_id) draft.agentId = event.entity.agent_id;
    const goal = asString(payload.goal);
    if (goal && !draft.label) draft.label = goal;

    if (eventType === 'task.step.started') {
      const stepId =
        event.entity.step_id ?? asString(payload.step_id) ?? `step-${String(event.seq)}`;
      const name = event.entity.step_name ?? asString(payload.step_name) ?? stepId;
      if (draft.start === null) draft.start = event.occurred_at;
      draft.steps.push({
        stepId,
        name,
        start: event.occurred_at,
        end: null,
        status: 'running',
      });
      continue;
    }
    if (eventType === 'task.step.completed' || eventType === 'task.step.failed') {
      const stepId = event.entity.step_id ?? asString(payload.step_id);
      const step = findOpenStep(draft, stepId);
      if (step) {
        step.end = event.occurred_at;
        step.status = eventType === 'task.step.failed' ? 'failed' : 'done';
        const preview = asString(payload.preview);
        if (preview) step.preview = preview;
      }
      continue;
    }

    // 任务生命周期事件
    if (TERMINAL_EVENT_STATUS[eventType]) {
      draft.eventStatus = TERMINAL_EVENT_STATUS[eventType];
      draft.end = event.occurred_at;
      closeOpenWait(draft, event.occurred_at);
      continue;
    }
    if (eventType === 'task.waiting_approval' || eventType === 'task.waiting_input') {
      draft.eventStatus = 'waiting';
      draft.waits.push({
        kind: eventType === 'task.waiting_approval' ? 'approval' : 'input',
        start: event.occurred_at,
        end: null,
      });
      continue;
    }
    if (eventType === 'task.approval_resolved') {
      closeOpenWait(draft, event.occurred_at);
      if (draft.eventStatus === 'waiting') draft.eventStatus = 'running';
      continue;
    }
    if (eventType === 'task.started') {
      if (draft.start === null) draft.start = event.occurred_at;
      // resume（payload.resumed_from）也是 task.started —— 关闭挂起的等待区间。
      closeOpenWait(draft, event.occurred_at);
      draft.eventStatus = 'running';
      continue;
    }
    const mapped = LIFECYCLE_EVENT_STATUS[eventType];
    if (mapped) draft.eventStatus = mapped;
  }

  // 任务板快照提示：补 label/agent/状态，并为无事件任务提供时间回退。
  const hintById = new Map<string, SwimlaneTaskHint>();
  for (const hint of hints) hintById.set(hint.task_id, hint);
  for (const [taskId, hint] of hintById) {
    const draft = getDraft(taskId);
    if (!draft.agentId && hint.agent_id) draft.agentId = hint.agent_id;
    if (!draft.label && hint.goal) draft.label = hint.goal;
    const hintStatus = hint.status ? HINT_STATUS[hint.status] : undefined;
    if (hintStatus) draft.hintStatus = hintStatus;
    if (draft.start === null && typeof hint.runningSince === 'number' && hint.runningSince > 0) {
      draft.start = hint.runningSince;
    }
    if (
      draft.end === null &&
      hintStatus &&
      isTerminalStatus(hintStatus) &&
      draft.start !== null &&
      typeof hint.duration_ms === 'number' &&
      hint.duration_ms >= 0
    ) {
      draft.end = draft.start + hint.duration_ms;
    }
  }

  // 收口：终态任务的未闭合步骤/等待以任务 end 收口；状态兜底。
  const rows: SwimlaneRow[] = [];
  for (const draft of drafts.values()) {
    // 状态仲裁：事件终态 > hint 终态（事件流可能截断丢终态事件）> 事件状态 >
    // hint 状态 > 兜底。终态只能来自事件/快照的明确终态信号 —— 步骤全闭合
    // 不代表任务结束（运行中常处于两个工具步骤之间），兜底一律视为运行中。
    const eventStatus = draft.eventStatus;
    const { hintStatus } = draft;
    const status: SwimlaneRowStatus =
      eventStatus && isTerminalStatus(eventStatus)
        ? eventStatus
        : hintStatus && isTerminalStatus(hintStatus)
          ? hintStatus
          : (eventStatus ??
            hintStatus ??
            (draft.start !== null || draft.steps.length > 0 ? 'running' : 'queued'));
    let { end } = draft;
    if (end === null && isTerminalStatus(status)) {
      // 终态但缺终态时间戳（事件截断/hint 无 duration）：以已观测到的
      // 最晚步骤/等待端点收口，再退化到 start。
      let latest = draft.start ?? Number.NEGATIVE_INFINITY;
      for (const step of draft.steps) {
        if (step.end !== null) latest = Math.max(latest, step.end);
      }
      for (const wait of draft.waits) {
        if (wait.end !== null) latest = Math.max(latest, wait.end);
      }
      if (Number.isFinite(latest)) end = latest;
    }
    if (end !== null) {
      for (const step of draft.steps) {
        if (step.end === null) {
          step.end = end;
          if (step.status === 'running') step.status = status === 'failed' ? 'failed' : 'done';
        }
      }
      for (const wait of draft.waits) {
        if (wait.end === null) wait.end = end;
      }
    }
    rows.push({
      taskId: draft.taskId,
      agentId: draft.agentId,
      label: draft.label,
      status,
      start: draft.start,
      end,
      steps: draft.steps,
      waits: draft.waits,
    });
  }

  rows.sort((a, b) => {
    const as = a.start ?? Number.POSITIVE_INFINITY;
    const bs = b.start ?? Number.POSITIVE_INFINITY;
    if (as !== bs) return as - bs;
    return a.taskId.localeCompare(b.taskId);
  });

  let minStart = Number.POSITIVE_INFINITY;
  let maxEnd = Number.NEGATIVE_INFINITY;
  let hasRunning = false;
  // 聚合任务/步骤/等待全部区间端点（事件截断时步骤可能晚于任务 start）。
  const consider = (start: number, end: number | null): void => {
    minStart = Math.min(minStart, start);
    if (end === null) {
      hasRunning = true;
      maxEnd = Math.max(maxEnd, Math.max(now, start));
    } else {
      maxEnd = Math.max(maxEnd, Math.max(end, start));
    }
  };
  for (const row of rows) {
    if (row.start !== null) consider(row.start, row.end);
    for (const step of row.steps) consider(step.start, step.end);
    for (const wait of row.waits) consider(wait.start, wait.end);
  }

  let domainStart: number;
  let domainEnd: number;
  if (minStart === Number.POSITIVE_INFINITY) {
    domainStart = now - MIN_SWIMLANE_DOMAIN_MS;
    domainEnd = now;
  } else {
    domainStart = minStart;
    domainEnd = Math.max(maxEnd, minStart);
    if (domainEnd - domainStart < MIN_SWIMLANE_DOMAIN_MS) {
      domainEnd = domainStart + MIN_SWIMLANE_DOMAIN_MS;
    }
  }

  return { rows, domainStart, domainEnd, hasRunning };
}

/** 区间 → 轨道百分比（先裁剪到 domain 再算，clamp 0–100）。 */
export function swimlaneSpanPct(
  start: number,
  end: number,
  model: Pick<SwimlaneModel, 'domainStart' | 'domainEnd'>,
): SwimlanePct {
  const span = Math.max(1, model.domainEnd - model.domainStart);
  const clip = (ts: number): number => Math.min(model.domainEnd, Math.max(model.domainStart, ts));
  const clippedStart = clip(start);
  const clippedEnd = clip(Math.max(end, start));
  const left = ((clippedStart - model.domainStart) / span) * 100;
  const width = Math.max(0, ((clippedEnd - clippedStart) / span) * 100);
  return { left, width };
}

const TICK_STEPS_MS: readonly number[] = [
  1_000, 2_000, 5_000, 10_000, 15_000, 30_000, 60_000, 120_000, 300_000, 600_000, 900_000,
  1_800_000, 3_600_000, 7_200_000, 86_400_000,
];

/**
 * 时间轴刻度：从固定步长表选第一个使刻度数 ≤ maxTicks 的步长，
 * 刻度自 domainStart 起按步长偏移生成（0、step、2*step…），标签为相对偏移
 * （如 0s / 15s / 1m00s）—— 第一个刻度恒为 0%（"0s"）。
 */
export function computeSwimlaneTicks(
  domainStart: number,
  domainEnd: number,
  maxTicks = 5,
): SwimlaneTick[] {
  const span = Math.max(1, domainEnd - domainStart);
  const budget = Math.max(1, maxTicks - 1);
  let step = TICK_STEPS_MS[TICK_STEPS_MS.length - 1];
  for (const candidate of TICK_STEPS_MS) {
    if (span / candidate <= budget) {
      step = candidate;
      break;
    }
  }
  const ticks: SwimlaneTick[] = [];
  for (let i = 0; i <= maxTicks; i += 1) {
    const offset = i * step;
    if (offset > span + 1e-6) break;
    ticks.push({
      ts: domainStart + offset,
      pct: (offset / span) * 100,
      label: formatElapsed(offset),
    });
  }
  return ticks;
}
